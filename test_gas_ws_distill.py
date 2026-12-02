#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_gas_ws_distill.py - オンライン蒸留モジュール（gas_ws_distill.py）の単体テスト
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gas_ws_distill


SAMPLE_TABLE = {
    "header_row": 3,
    "first_col": "A",
    "last_col": "G",
    "data": "4-9",
    "columns": [
        {"col": "A", "name": "日付", "number": False},
        {"col": "B", "name": "部門", "number": False},
        {"col": "C", "name": "担当者", "number": False},
        {"col": "G", "name": "売上金額", "number": True},
    ],
}


def test_distill_record_and_generalize_to_other_cell_and_column(tmp_path):
    """セル番地と列名を抽象化して記録し、別セル・別列へ汎化再利用できること"""
    cp = tmp_path / "distill.json"
    ops = [{"shelf": "validation.list", "range": "H2", "from": "C4:C9", "strict": True}]
    key = gas_ws_distill.record_success(
        "H2セルに担当者一覧のプルダウンを設置して",
        ops,
        table=SAMPLE_TABLE,
        cache_path=cp,
    )
    assert key == "{CELL_0}セルに{COL_0}一覧のプルダウンを設置して"

    # 別セル I2 × 別列 部門 (B4:B9) への汎化解決
    res = gas_ws_distill.try_resolve(
        "I2セルに部門一覧のプルダウンを設置して",
        table=SAMPLE_TABLE,
        cache_path=cp,
    )
    assert res is not None
    got_ops, got_key = res
    assert got_key == key
    assert got_ops == [{"shelf": "validation.list", "range": "I2", "from": "B4:B9", "strict": True}]


def test_distill_excludes_dangerous_and_ungrounded_items(tmp_path):
    """破壊的棚・ok=True・依頼文に無い固定データ配列は蒸留されないこと"""
    cp = tmp_path / "distill.json"
    assert gas_ws_distill.record_success(
        "C4:C9を消して", [{"shelf": "clear.values", "range": "C4:C9", "ok": True}], table=SAMPLE_TABLE, cache_path=cp
    ) is None
    assert gas_ws_distill.record_success(
        "スクリプトを実行", [{"shelf": "script", "code": "1+1"}], table=SAMPLE_TABLE, cache_path=cp
    ) is None
    # 依頼文に無い実データ配列（items: ["佐藤", "鈴木"]）は他列誤爆を防ぐため蒸留しない
    assert gas_ws_distill.record_success(
        "H2セルに担当者一覧のプルダウンを設置して",
        [{"shelf": "validation.list", "range": "H2", "items": ["佐藤", "鈴木"]}],
        table=SAMPLE_TABLE,
        cache_path=cp,
    ) is None
    assert not cp.exists()


def test_distill_mark_undone_disables_pattern(tmp_path):
    """ws_undo されたパターンは自動無効化されて以後再利用されないこと"""
    cp = tmp_path / "distill.json"
    ops = [{"shelf": "format", "range": "G4:G9", "bg": "薄黄"}]
    key = gas_ws_distill.record_success("売上金額を薄い黄で強調して", ops, table=SAMPLE_TABLE, cache_path=cp)
    assert key is not None
    assert gas_ws_distill.try_resolve("売上金額を薄い黄で強調して", table=SAMPLE_TABLE, cache_path=cp) is not None

    assert gas_ws_distill.mark_undone(key, cache_path=cp) is True
    assert gas_ws_distill.try_resolve("売上金額を薄い黄で強調して", table=SAMPLE_TABLE, cache_path=cp) is None


def test_seed_from_misses_loads_safe_patterns(tmp_path):
    """mcp_ai 行を含む TSV から安全なパターンのみ初期シードできること"""
    tsv = tmp_path / "misses.tsv"
    cp = tmp_path / "distill.json"
    rows = [
        "2026-12-01\tmcp\tテスト1\t外れ\t\t",
        "2026-12-01\tmcp_ai\tH2セルに担当者一覧のプルダウンを設置して\tAIで通った\t\t"
        + json.dumps([{"shelf": "validation.list", "range": "H2", "from": "C4:C9", "strict": True}], ensure_ascii=False),
        "2026-12-01\tmcp_ai\t全部消して\tAIで通った\t\t"
        + json.dumps([{"shelf": "clear.values", "range": "A1:G9"}], ensure_ascii=False),
    ]
    tsv.write_text("\n".join(rows) + "\n", encoding="utf-8")

    cnt = gas_ws_distill.seed_from_misses(misses_path=tsv, table=SAMPLE_TABLE, cache_path=cp)
    assert cnt == 1
    assert gas_ws_distill.try_resolve("J5セルに部門一覧のプルダウンを設置して", table=SAMPLE_TABLE, cache_path=cp) is not None


def test_agent_run_triggers_distill_record(tmp_path, monkeypatch):
    """Agent.run() で先撃ち未発火から 1 回の do 成功時に record_success が呼ばれること"""
    from unittest.mock import MagicMock
    import gas_ws_agent

    monkeypatch.setattr(gas_ws_agent, "RUNS_PATH", tmp_path / "runs.jsonl")
    monkeypatch.setattr(gas_ws_agent, "LAST_LOG", tmp_path / "last.jsonl")

    cp = tmp_path / "distill.json"
    orig_rec = gas_ws_distill.record_success
    recorded = []
    monkeypatch.setattr(
        gas_ws_distill,
        "record_success",
        lambda ask, ops, table=None, sheet="", cache_path=None: recorded.append(
            orig_rec(ask, ops, table=table, sheet=sheet, cache_path=cp)
        ),
    )

    calls = {"n": 0}
    def fake_do(**kw):
        calls["n"] += 1
        return "撃っていません。" if calls["n"] == 1 else "直した所: H2 プルダウン設定\n控え #D1"

    mgr = MagicMock()
    mgr.finder = MagicMock()
    mgr._load.return_value = {"target": {"id": "SS_1", "sheet": "受注"}, "table_cache": {"id": "SS_1", "table": SAMPLE_TABLE}}
    mgr.look.return_value = "表の中身: A1=日付"
    mgr.do.side_effect = fake_do

    fake_sess = MagicMock()
    fake_sess.ask.return_value = json.dumps({
        "plan": [],
        "actions": [{"type": "do", "sheet": "受注", "ops": [{"shelf": "validation.list", "range": "H2", "from": "C4:C9"}]}],
        "done": True,
        "report": "",
    }, ensure_ascii=False)
    monkeypatch.setattr(gas_ws_agent, "_Session", lambda *a, **kw: fake_sess)

    ag = gas_ws_agent.Agent(mgr, model="sonnet", grade=False, use_pool=False)
    ag.run("H2セルに担当者一覧のプルダウンを設置して", target="SS_1", sheet="受注")
    assert len(recorded) == 1 and recorded[0] is not None
    assert gas_ws_distill.try_resolve("I2セルに部門一覧のプルダウンを設置して", table=SAMPLE_TABLE, cache_path=cp) is not None


def test_distill_quote_color_number_placeholders(tmp_path):
    """{QUOTE_0}・{COLOR_0}・{NUM_0} の抽象化と別値への安全な復元ができること（型・bool安全）"""
    cp = tmp_path / "distill_qcn.json"
    # 1) {COLOR_0} + {NUM_0:str} + bool非干渉
    ops_cf = [{"shelf": "cf.add", "range": "G4:G9", "when": "gt", "value": "10000", "bg": "薄赤", "bold": True}]
    key_cf = gas_ws_distill.record_success(
        "売上金額で10000より大きいセルを薄い赤にして", ops_cf, table=SAMPLE_TABLE, cache_path=cp
    )
    assert key_cf is not None and "{COL_0}" in key_cf and "{NUM_0}" in key_cf and "{COLOR_0}" in key_cf
    res_cf = gas_ws_distill.try_resolve(
        "売上金額で50000より大きいセルを薄い青にして", table=SAMPLE_TABLE, cache_path=cp
    )
    assert res_cf is not None
    assert res_cf[0] == [{"shelf": "cf.add", "range": "G4:G9", "when": "gt", "value": "50000", "bg": "薄青", "bold": True}]

    # 2) {QUOTE_0} (「...」→ "...") + {NUM_0:int}
    ops_frz = [{"shelf": "freeze", "rows": 2}]
    key_frz = gas_ws_distill.record_success("上の2行をウィンドウ枠固定して", ops_frz, table=SAMPLE_TABLE, cache_path=cp)
    assert key_frz is not None and "{NUM_0}" in key_frz
    res_frz = gas_ws_distill.try_resolve("上の3行をウィンドウ枠固定して", table=SAMPLE_TABLE, cache_path=cp)
    assert res_frz is not None and res_frz[0] == [{"shelf": "freeze", "rows": 3}]

    ops_flt = [{"shelf": "filter.where", "col": "担当者", "when": "contains", "value": "佐藤"}]
    key_flt = gas_ws_distill.record_success("担当者に「佐藤」を含む行だけ絞って", ops_flt, table=SAMPLE_TABLE, cache_path=cp)
    assert key_flt is not None and "{QUOTE_0}" in key_flt
    res_flt = gas_ws_distill.try_resolve('部門に"営業部"を含む行だけ絞って', table=SAMPLE_TABLE, cache_path=cp)
    assert res_flt is not None and res_flt[0] == [{"shelf": "filter.where", "col": "部門", "when": "contains", "value": "営業部"}]
