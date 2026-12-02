#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_gas_ws_agent_speed.py - GASコンボ遅延短縮（先撃ち即完了・空回り防止・セッションプール・WorkspaceManager再利用）の検証
"""

import json
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gas_ws_agent
import gas_ws_combo


@pytest.fixture(autouse=True)
def isolate_agent_logs_and_pool(tmp_path, monkeypatch):
    """テスト中のログ出力先とセッションプールを隔離する"""
    monkeypatch.setattr(gas_ws_agent, "RUNS_PATH", tmp_path / "runs.jsonl")
    monkeypatch.setattr(gas_ws_agent, "LAST_LOG", tmp_path / "last.jsonl")
    gas_ws_agent.close_session_pool()
    yield
    gas_ws_agent.close_session_pool()


def _make_mock_mgr(do_side_effect=None, look_text="表の中身: A1=売上"):
    mgr = MagicMock()
    mgr.finder = MagicMock()
    mgr._load.return_value = {"target": {"id": "SS_TEST", "sheet": "受注"}}
    mgr.look.return_value = look_text
    if do_side_effect is not None:
        mgr.do.side_effect = do_side_effect
    else:
        mgr.do.return_value = "直した所: A1\n控え #D100"
    return mgr


# ----------------------------------------------------------------
# 1. 先撃ち即完了ショートカット
# ----------------------------------------------------------------

def test_prefire_fast_done_skips_look_and_ai(monkeypatch):
    """prefire で控えあり・⚠なし・次の手なしの場合、look() も AI セッションも呼ばずに即完了すること"""
    mgr = _make_mock_mgr(
        do_side_effect=lambda **kw: (
            "直した所: A1 文字色を赤にしました\n"
            "前→後: #000000 → #ff0000\n"
            "検算: OK\n"
            "次の手: なし＝これで仕上がり\n"
            "控え #D999"
        )
    )
    session_calls = []
    monkeypatch.setattr(
        gas_ws_agent,
        "_Session",
        lambda *a, **kw: session_calls.append((a, kw)) or MagicMock(),
    )

    ag = gas_ws_agent.Agent(mgr, model="sonnet", grade=True, use_pool=False)
    out = ag.run("タイトルを赤にして", target="SS_TEST", sheet="受注")

    assert mgr.do.call_count == 1
    assert mgr.look.call_count == 0
    assert len(session_calls) == 0
    assert "往復 0" in out
    assert "AI 0.0" in out
    assert "直した所: A1 文字色を赤にしました" in out
    assert "控え: #D999" in out


def test_prefire_with_warning_does_not_shortcut(monkeypatch):
    """prefire に ⚠ が含まれる場合はショートカットせず AI へ渡すこと"""
    mgr = _make_mock_mgr(
        do_side_effect=lambda **kw: (
            "直した所: A1\n"
            "⚠ 検算が合いません\n"
            "次の手: なし＝これで仕上がり\n"
            "控え #D998"
        )
    )
    fake_sess = MagicMock()
    fake_sess.ask.return_value = json.dumps({
        "plan": [{"item": "確認", "state": "済"}],
        "actions": [],
        "done": True,
        "report": "警告を確認して完了しました。",
    }, ensure_ascii=False)
    monkeypatch.setattr(gas_ws_agent, "_Session", lambda *a, **kw: fake_sess)

    ag = gas_ws_agent.Agent(mgr, model="sonnet", grade=False, use_pool=False)
    out = ag.run("直して", target="SS_TEST", sheet="受注")

    assert mgr.look.call_count == 1
    assert fake_sess.ask.call_count == 1
    assert "往復 1" in out


# ----------------------------------------------------------------
# 2. 曖昧・聞き返し時の空回りバグ修正
# ----------------------------------------------------------------

def test_clarification_reply_with_done_false_stops_in_one_turn(monkeypatch):
    """actions が空で done=false でも report があれば 1 ターンで終了すること（空回り防止）"""
    mgr = _make_mock_mgr(
        do_side_effect=lambda **kw: "撃っていません。\n表の中身（行番号・列記号・数式つき）:\n1: A=名前"
    )
    fake_sess = MagicMock()
    fake_sess.ask.return_value = json.dumps({
        "plan": "対象が曖昧なため確認します",
        "actions": [],
        "done": False,
        "report": "どの列を対象にするか教えてください。",
    }, ensure_ascii=False)
    monkeypatch.setattr(gas_ws_agent, "_Session", lambda *a, **kw: fake_sess)

    ag = gas_ws_agent.Agent(mgr, model="sonnet", max_turns=4, grade=False, use_pool=False)
    out = ag.run("タイトルを合お", target="SS_TEST", sheet="受注")

    assert fake_sess.ask.call_count == 1
    assert "往復 1" in out
    assert "どの列を対象にするか教えてください。" in out


# ----------------------------------------------------------------
# 3. 1ターン完了 & 失敗時自動差し戻しガード
# ----------------------------------------------------------------

def test_single_turn_actions_with_done_true_completes_in_one_turn(monkeypatch):
    """1手目で actions + done=true を返し成功したときは 1 ターンで完了すること"""
    call_idx = {"n": 0}

    def fake_do(**kw):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return "撃っていません。"
        return "直した所: B2:B5 を太字にしました\n控え #101"

    mgr = _make_mock_mgr(do_side_effect=fake_do)
    fake_sess = MagicMock()
    fake_sess.ask.return_value = json.dumps({
        "plan": [{"item": "太字", "state": "済"}],
        "actions": [{"type": "do", "sheet": "受注", "ops": [{"shelf": "format", "range": "B2:B5", "bold": True}]}],
        "done": True,
        "report": "B2:B5 を太字にしました。",
    }, ensure_ascii=False)
    monkeypatch.setattr(gas_ws_agent, "_Session", lambda *a, **kw: fake_sess)

    ag = gas_ws_agent.Agent(mgr, model="sonnet", grade=False, use_pool=False)
    out = ag.run("B2からB5を太字にして", target="SS_TEST", sheet="受注")

    assert fake_sess.ask.call_count == 1
    assert "往復 1" in out
    assert "控え: #101" in out


def test_done_true_with_failed_action_triggers_retry_turn(monkeypatch):
    """1手目で done=true でも do が失敗を返した場合は自動差し戻しして 2 ターン目で回復すること"""
    call_idx = {"n": 0}

    def fake_do(**kw):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return "撃っていません。"
        if call_idx["n"] == 2:
            return "失敗: 棚の引数が不足しています"
        return "直した所: B2 を修正\n控え #102"

    mgr = _make_mock_mgr(do_side_effect=fake_do)
    responses = [
        json.dumps({
            "plan": [{"item": "修正", "state": "済"}],
            "actions": [{"type": "do", "sheet": "受注", "ops": [{"shelf": "format"}]}],
            "done": True,
            "report": "完了しました",
        }, ensure_ascii=False),
        json.dumps({
            "plan": [{"item": "修正", "state": "済"}],
            "actions": [{"type": "do", "sheet": "受注", "ops": [{"shelf": "format", "range": "B2", "bold": True}]}],
            "done": True,
            "report": "引数を補って B2 を修正しました。",
        }, ensure_ascii=False),
    ]
    fake_sess = MagicMock()
    fake_sess.ask.side_effect = responses
    monkeypatch.setattr(gas_ws_agent, "_Session", lambda *a, **kw: fake_sess)

    ag = gas_ws_agent.Agent(mgr, model="sonnet", max_turns=3, grade=False, use_pool=False)
    out = ag.run("B2を直して", target="SS_TEST", sheet="受注")

    assert fake_sess.ask.call_count == 2
    assert "失敗または警告がありました" in fake_sess.ask.call_args_list[1].args[0]
    assert "往復 2" in out
    assert "控え: #102" in out


# ----------------------------------------------------------------
# 4. _SessionPool の再利用・安全性・非同期クローズ・close_all
# ----------------------------------------------------------------

def test_session_pool_acquire_reuse_dirty_reject_and_close():
    """未使用生存セッションの再利用・使用済み/停止セッションの除外・非同期クローズ・一括終了を確認する"""
    pool = gas_ws_agent._SessionPool()
    key = ("sonnet", gas_ws_agent.SYSTEM_PROMPT)

    # 1. 未使用かつ生存セッションは再利用される
    fresh = MagicMock()
    fresh.alive.return_value = True
    fresh.turns = 0
    fresh.last_used_at = time.monotonic()
    pool._ready[key] = fresh

    got = pool.acquire("sonnet", gas_ws_agent.SYSTEM_PROMPT)
    assert got is fresh
    assert key not in pool._ready

    # 2. turns > 0（会話履歴あり）のセッションは拒否され、非同期クローズされる
    dirty = MagicMock()
    dirty.alive.return_value = True
    dirty.turns = 1
    dirty.last_used_at = time.monotonic()
    closed_ev = threading.Event()
    dirty.close.side_effect = lambda: closed_ev.set()
    pool._ready[key] = dirty

    got2 = pool.acquire("sonnet", gas_ws_agent.SYSTEM_PROMPT)
    assert got2 is not dirty
    assert isinstance(got2, gas_ws_agent._Session)
    assert closed_ev.wait(timeout=2.0)

    # 3. close_async は呼び出しスレッドを待たせずに close を実行する
    slow_sess = MagicMock()
    slow_done = threading.Event()
    def _slow_close():
        time.sleep(0.08)
        slow_done.set()
    slow_sess.close.side_effect = _slow_close

    t0 = time.perf_counter()
    pool.close_async(slow_sess)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.05
    assert slow_done.wait(timeout=2.0)

    # 4. close_all() は待機中の全セッションを終了しプールを空にする
    idle_sess = MagicMock()
    pool._ready[key] = idle_sess
    pool.close_all()
    idle_sess.close.assert_called_once()
    assert pool._ready == {}


# ----------------------------------------------------------------
# 5. grade_model と ComboLocalWatcher の再利用・grade=False 既定
# ----------------------------------------------------------------

def test_grade_uses_haiku_by_default_and_watcher_reuses_manager(monkeypatch):
    """Agent._grade が既定で haiku を使い、ComboLocalWatcher が WorkspaceManager 再利用と grade=False 既定であること"""
    mgr = _make_mock_mgr()
    ag_default = gas_ws_agent.Agent(mgr)
    assert ag_default.grade_model == "haiku"

    # ComboLocalWatcher 側の確認
    fake_client = MagicMock()
    fake_client.resolve_script_id.return_value = "SID_1"
    watcher = gas_ws_combo.ComboLocalWatcher("SID_1", client=fake_client)

    created_mgrs = []

    class FakeWSMgr:
        def __init__(self, client=None):
            self.client = client
            self.timing = True
            created_mgrs.append(self)

    import gas_workspace
    monkeypatch.setattr(gas_workspace, "WorkspaceManager", FakeWSMgr)

    m1 = watcher._get_ws_manager()
    m2 = watcher._get_ws_manager()
    assert m1 is m2
    assert len(created_mgrs) == 1
    assert m1.timing is False

    captured_agents = []

    class FakeAgent:
        def __init__(self, mgr, model=None, max_turns=4, grade=True, budget_sec=None, on_event=None):
            captured_agents.append({"mgr": mgr, "model": model, "max_turns": max_turns, "grade": grade, "budget_sec": budget_sec})

        def run(self, request, target="", sheet="", selection=""):
            return "完了"

    monkeypatch.setattr(gas_ws_agent, "Agent", FakeAgent)
    monkeypatch.delenv("GAS_COMBO_AGENT_GRADE", raising=False)

    res1 = watcher.resolve_item({"reqId": "r1", "kind": "ops", "ssId": "SS_1", "ask": "調整して", "aiModel": "sonnet"})
    assert res1["ok"] if "ok" in res1 else res1["message"] == "完了"
    assert captured_agents[-1]["grade"] is False
    assert captured_agents[-1]["mgr"] is m1

    monkeypatch.setenv("GAS_COMBO_AGENT_GRADE", "1")
    watcher.resolve_item({"reqId": "r2", "kind": "ops", "ssId": "SS_1", "ask": "調整して", "aiModel": "sonnet"})
    assert captured_agents[-1]["grade"] is True



# ----------------------------------------------------------------
# 6. 第2弾高速化: 純粋 do 自動完了・見出しノイズ除去・validation直撃
# ----------------------------------------------------------------

def test_pure_do_done_false_auto_completes_in_one_turn(monkeypatch):
    """純粋 do が成功したのに AI が done=False かつ未完了調の report を返しても 1 ターンで完了確定すること"""
    call_idx = {"n": 0}

    def fake_do(**kw):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return "撃っていません。"
        return "対象: テスト\n直した所: 受注!H2 プルダウン入力規則を設定\n検算: OK\n控え #1160"

    mgr = _make_mock_mgr(do_side_effect=fake_do)
    fake_sess = MagicMock()
    fake_sess.ask.return_value = json.dumps({
        "plan": [{"item": "プルダウン設定", "state": "済"}],
        "actions": [{"type": "do", "sheet": "受注", "ops": [{"shelf": "validation.list", "range": "H2", "items": ["A", "B"]}]}],
        "done": False,
        "report": "H2にプルダウンを設定する手を撃つ。結果を確認してから報告する。",
    }, ensure_ascii=False)
    monkeypatch.setattr(gas_ws_agent, "_Session", lambda *a, **kw: fake_sess)

    ag = gas_ws_agent.Agent(mgr, model="sonnet", max_turns=3, grade=False, use_pool=False)
    out = ag.run("H2にプルダウンを設置して", target="SS_TEST", sheet="受注")

    assert fake_sess.ask.call_count == 1
    assert "往復 1" in out
    assert "直した所: 受注!H2 プルダウン入力規則を設定" in out
    assert "確認してから報告する" not in out
    assert "控え: #1160" in out


def test_do_with_open_plan_or_look_continues_to_turn2(monkeypatch):
    """plan に「未」が残る場合や look を含む場合は自動完了せず Turn 2 へ進むこと"""
    call_idx = {"n": 0}

    def fake_do(**kw):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return "撃っていません。"
        return "直した所: 受注!H2 入力規則を設定\n控え #1161"

    mgr = _make_mock_mgr(do_side_effect=fake_do)
    fake_sess = MagicMock()
    fake_sess.ask.side_effect = [
        json.dumps({
            "plan": [{"item": "設定", "state": "済"}, {"item": "別確認", "state": "未"}],
            "actions": [{"type": "do", "sheet": "受注", "ops": [{"shelf": "validation.list", "range": "H2", "items": ["A"]}]}],
            "done": False,
            "report": "",
        }, ensure_ascii=False),
        json.dumps({
            "plan": [{"item": "設定", "state": "済"}, {"item": "別確認", "state": "済"}],
            "actions": [],
            "done": True,
            "report": "すべて完了しました。",
        }, ensure_ascii=False),
    ]
    monkeypatch.setattr(gas_ws_agent, "_Session", lambda *a, **kw: fake_sess)

    ag = gas_ws_agent.Agent(mgr, model="sonnet", max_turns=3, grade=False, use_pool=False)
    out = ag.run("H2に設定して確認", target="SS_TEST", sheet="受注")

    assert fake_sess.ask.call_count == 2
    assert "往復 2" in out
    assert "すべて完了しました。" in out


def test_prefire_summary_strips_section_dividers():
    """_summarize_prefire_report が --- 残り... --- などの区切り見出しを除外すること"""
    raw = (
        "対象: テスト › シート1\n"
        "直した所: シート1!A1:G1 color\n"
        "--- 残り（ここだけ AI が見て決める） ---\n"
        "エラー・検算の食い違い: なし\n"
        "次の手: なし＝これで仕上がり\n"
        "控え #D205"
    )
    summary = gas_ws_agent._summarize_prefire_report(raw)
    assert "---" not in summary
    assert "直した所: シート1!A1:G1 color" in summary
    assert "エラー・検算の食い違い: なし" in summary


def test_direct_validation_list_and_clear_build_and_undo():
    """gas_ws_direct の validation.list (items/from) と validation.clear が正しいリクエストと undo を生成すること"""
    import gas_ws_direct

    ex = gas_ws_direct.DirectRunner(mgr=MagicMock())
    old_dv = {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": "旧"}]}, "showCustomUi": True, "strict": True}
    snap = gas_ws_direct.Snapshot({
        "sheets": [{
            "properties": {"sheetId": 101, "title": "受注", "index": 0},
            "data": [{
                "startRow": 0,
                "startColumn": 0,
                "rowData": [
                    {"values": [{} for _ in range(9)]},
                    {"values": [{}, {}, {}, {}, {}, {}, {}, {}, {"dataValidation": old_dv}]},
                ],
            }],
        }]
    })

    # 1. items 指定 (H2)
    op_list = {"shelf": "validation.list", "range": "H2", "items": ["佐藤", "鈴木"], "strict": True}
    ranges = ex._plan([op_list], "受注", None, ["受注"])
    assert "'受注'!H2" in ranges
    req, undo, changed, touched = ex._build([op_list], "受注", None, snap)
    assert req == [{
        "setDataValidation": {
            "range": {"sheetId": 101, "startRowIndex": 1, "endRowIndex": 2, "startColumnIndex": 7, "endColumnIndex": 8},
            "rule": {
                "condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": "佐藤"}, {"userEnteredValue": "鈴木"}]},
                "showCustomUi": True,
                "strict": True,
            },
        }
    }]
    assert undo == [{"setDataValidation": {"range": {"sheetId": 101, "startRowIndex": 1, "endRowIndex": 2, "startColumnIndex": 7, "endColumnIndex": 8}}}]
    assert any("プルダウン入力規則を設定" in c for c in changed)

    # 2. from 指定 + 既存ルールの上書きに対する undo 復元 (I2)
    op_from = {"shelf": "validation.list", "range": "I2", "from": "C4:C8", "strict": False}
    req2, undo2, _, _ = ex._build([op_from], "受注", None, snap)
    assert req2[0]["setDataValidation"]["rule"] == {
        "condition": {"type": "ONE_OF_RANGE", "values": [{"userEnteredValue": "='受注'!C4:C8"}]},
        "showCustomUi": True,
        "strict": False,
    }
    assert len(undo2) == 2
    assert "rule" not in undo2[0]["setDataValidation"]
    assert undo2[1]["setDataValidation"]["rule"] == old_dv

    # 3. validation.clear (I2)
    op_clear = {"shelf": "validation.clear", "range": "I2"}
    req3, undo3, changed3, _ = ex._build([op_clear], "受注", None, snap)
    assert req3 == [{"setDataValidation": {"range": {"sheetId": 101, "startRowIndex": 1, "endRowIndex": 2, "startColumnIndex": 8, "endColumnIndex": 9}}}]
    assert len(undo3) == 2 and undo3[1]["setDataValidation"]["rule"] == old_dv
    assert any("入力規則を解除" in c for c in changed3)


def test_action_report_replaces_mid_sentence_pending_phrase():
    """文中に未完了調フレーズが含まれる場合も道具の確定結果に差し替わること"""
    outs = [
        "▼ do {\"sheet\":\"受注\"}\n対象: テスト\n直した所: 受注!I2 プルダウン入力規則を設定\n控え #D210"
    ]
    raw_ai_report = (
        "I2セルに担当者のプルダウンを設定する操作を組みました。"
        "実行後に I2 の入力規則が付いたかを確認して報告します。"
        "担当者の一覧は固定値です。"
    )
    rep = gas_ws_agent._summarize_action_report(outs, raw_ai_report)
    assert rep == "直した所: 受注!I2 プルダウン入力規則を設定"


def test_choose_model_auto_routing_and_compressed_prompt():
    """auto モデル振り分けと build_ai_shelf_prompt の圧縮オプションが正しく動くこと"""
    import gas_ws_find

    # 単純・候補あり → haiku
    assert gas_ws_agent.choose_model("H2セルに担当者一覧のプルダウン", "候補の札:\n1. validation.list", turn=1) == "haiku"
    # 曖昧/複雑/2ターン目 → sonnet
    assert gas_ws_agent.choose_model("タイトルを合お", "当たる棚がありません", turn=1) == "sonnet"
    assert gas_ws_agent.choose_model("部門ごとに集計してグラフにして", "候補の札:", turn=1) == "sonnet"
    assert gas_ws_agent.choose_model("H2セルにプルダウン", "候補の札:", turn=2) == "sonnet"

    finder = gas_ws_find.default()
    full = gas_ws_find.build_ai_shelf_prompt(finder, "プルダウンを設定", kind="sheet")
    comp = gas_ws_find.build_ai_shelf_prompt(finder, "プルダウンを設定", kind="sheet", top_args=8, include_all=False, include_detail=False)
    assert "その他すべての利用可能な棚" in full
    assert "その他すべての利用可能な棚" not in comp
    assert "よく関連する棚の詳細" not in comp
    assert len(comp) < len(full) / 2


def test_parse_maps_reply_and_message_to_report():
    """_parse が reply / message キーを report へ吸収して 1 ターン完了にできること"""
    p1 = gas_ws_agent._parse('{"actions":[],"reply":"確認してください"}')
    assert p1["report"] == "確認してください"
    p2 = gas_ws_agent._parse('{"actions":[],"message":"合計は960,000円です"}')
    assert p2["report"] == "合計は960,000円です"


def test_approval_stopped_action_finishes_in_one_turn(monkeypatch):
    """承認なしで破壊操作が止められた場合、2ターン目に回らず1ターンで確認終了すること"""
    call_idx = {"n": 0}
    def fake_do(**kw):
        call_idx["n"] += 1
        return "撃っていません。" if call_idx["n"] == 1 else "止めました: 危険な操作（clear.values）には人の承認（ok=True）が必要です。"

    mgr = _make_mock_mgr(do_side_effect=fake_do)
    fake_sess = MagicMock()
    fake_sess.ask.return_value = json.dumps({
        "plan": [],
        "actions": [{"type": "do", "sheet": "受注", "ops": [{"shelf": "clear.values", "range": "C4:C9"}], "ok": True}],
        "done": True,
        "report": "",
    }, ensure_ascii=False)
    monkeypatch.setattr(gas_ws_agent, "_Session", lambda *a, **kw: fake_sess)

    ag = gas_ws_agent.Agent(mgr, model="haiku", max_turns=3, grade=False, use_pool=False)
    out = ag.run("C4:C9を空欄に変えて", target="SS_TEST", sheet="受注")
    assert fake_sess.ask.call_count == 1
    assert "往復 1" in out
    assert "人に判断してほしいこと" in out


def test_compact_prefire_formulas_and_pool_chain_prewarm(monkeypatch):
    """100文字超の長大な数式リテラルが先頭60文字+…へ短縮され、haikuプールがcap=2まで連鎖予熱すること"""
    long_f = "=SUMIFS(売上!D2:D500,売上!A2:A500,\">=2026-01-01\",売上!B2:B500,\"本社営業部第一課\",売上!C2:C500,\"確定済み\",売上!E2:E500,\"<>保留\",売上!F2:F500,\">0\")"
    assert len(long_f) > 100
    text = f"表:\nA1: 「合計」 | F2: 12000 {{{long_f}}} | G2: {{=SUM(A1:A5)}}"
    comp = gas_ws_agent._compact_prefire_formulas(text)
    assert long_f[:60] in comp
    assert "…}" in comp
    assert "{=SUM(A1:A5)}" in comp
    assert len(comp) < len(text)

    pool = gas_ws_agent._SessionPool()
    monkeypatch.setattr(gas_ws_agent._SessionPool, "_prewarm_enabled", staticmethod(lambda: True))
    started = []

    class FakeSess:
        def __init__(self, m, sp):
            self.turns = 0
            self.last_used_at = 0.0
            self._alive = True
        def start(self):
            started.append(1)
        def alive(self):
            return self._alive
        def close(self):
            self._alive = False

    monkeypatch.setattr(gas_ws_agent, "_Session", FakeSess)
    pool.prewarm("haiku", "SYS")
    import time as _t
    deadline = _t.monotonic() + 2.0
    key = ("haiku", "SYS")
    while _t.monotonic() < deadline and (pool._ready.get(key) is None or len(pool._extra_ready.get(key) or ()) < 1):
        _t.sleep(0.02)
    assert len(started) == 2
    assert pool._ready.get(key) is not None
    assert len(pool._extra_ready.get(key) or ()) == 1
