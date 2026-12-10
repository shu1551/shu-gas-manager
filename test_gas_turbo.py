# -*- coding: utf-8 -*-
"""GASターボ・エンジン（Step 1: 純JS正本コア切り出し＋構造化フォールバックログ＆集計）のテスト"""

import shutil
from pathlib import Path

import pytest

import gas_ws_direct as D

HERE = Path(__file__).resolve().parent


def _pin_node_tz_tokyo(monkeypatch):
    """日付の試験は node の実行環境を JST に決める（CI の Linux は UTC。常駐ワーカーは TZ が変われば起こし直す）。"""
    monkeypatch.setenv("TZ", "Asia/Tokyo")


def _sample_sheet(title="データ"):
    return {
        "properties": {
            "title": "テストブック",
            "locale": "ja_JP",
            "timeZone": "Asia/Tokyo",
            "defaultFormat": {
                "backgroundColorStyle": {"rgbColor": {"red": 1, "green": 1, "blue": 1}},
                "textFormat": {
                    "foregroundColorStyle": {"rgbColor": {"red": 0, "green": 0, "blue": 0}},
                    "fontFamily": "arial,sans,sans-serif",
                    "fontSize": 10,
                },
                "wrapStrategy": "OVERFLOW_CELL",
            },
        },
        "sheets": [{
            "properties": {
                "sheetId": 101,
                "title": title,
                "index": 0,
                "gridProperties": {"rowCount": 20, "columnCount": 10, "frozenRowCount": 1},
            },
            "data": [{
                "startRow": 0,
                "startColumn": 0,
                "rowData": [
                    {"values": [
                        {"userEnteredValue": {"stringValue": "項目"}, "effectiveValue": {"stringValue": "項目"}, "formattedValue": "項目"},
                        {"userEnteredValue": {"stringValue": "金額"}, "effectiveValue": {"stringValue": "金額"}, "formattedValue": "金額"},
                    ]},
                    {"values": [
                        {"userEnteredValue": {"stringValue": "A"}, "effectiveValue": {"stringValue": "A"}, "formattedValue": "A"},
                        {"userEnteredValue": {"numberValue": 100}, "effectiveValue": {"numberValue": 100}, "formattedValue": "100"},
                    ]},
                    {"values": [
                        {"userEnteredValue": {"stringValue": "合計"}, "effectiveValue": {"stringValue": "合計"}, "formattedValue": "合計"},
                        {"userEnteredValue": {"formulaValue": "=SUM(B2:B2)"}, "effectiveValue": {"numberValue": 100}, "formattedValue": "100"},
                    ]},
                ],
                "rowMetadata": [{"pixelSize": 21}] * 20,
                "columnMetadata": [{"pixelSize": 100}] * 10,
            }],
        }],
    }


def _sample_multi_sheet():
    base = _sample_sheet("データ")
    base["sheets"].append({
        "properties": {
            "sheetId": 202,
            "title": "集計",
            "index": 1,
            "gridProperties": {"rowCount": 20, "columnCount": 10, "frozenRowCount": 1},
        },
        "data": [{
            "startRow": 0,
            "startColumn": 0,
            "rowData": [
                {"values": [
                    {"userEnteredValue": {"stringValue": "合計先"}, "effectiveValue": {"stringValue": "合計先"}, "formattedValue": "合計先"},
                    {"userEnteredValue": {"numberValue": 0}, "effectiveValue": {"numberValue": 0}, "formattedValue": "0"},
                ]},
            ],
            "rowMetadata": [{"pixelSize": 21}] * 20,
            "columnMetadata": [{"pixelSize": 100}] * 10,
        }],
    })
    return base


def test_turbo_core_single_source_parity():
    """正本 gas_turbo_core.js が Node.js とブラウザ用テンプレートの双方に一致して供給されていること"""
    assert D.TURBO_CORE_JS.is_file()
    assert D.TURBO_RUNNER_JS.is_file()
    core_txt = D.TURBO_CORE_JS.read_text(encoding="utf-8")
    sidebar_txt = (HERE / "combo_sidebar_template.html").read_text(encoding="utf-8")
    assert core_txt in sidebar_txt, "combo_sidebar_template.html に正本 gas_turbo_core.js がそのまま埋め込まれていません"

    runner_path, fields = D._script_core()
    assert runner_path == D.TURBO_RUNNER_JS
    assert "userEnteredValue" in fields and "effectiveFormat" in fields


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_runner_basic_values_and_undo():
    """gas_turbo_runner.js 経由で値・背景色を書き換え、batchUpdate と Undo が生成されること"""
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("B2").setValue(250).setBackground("#ffff00");\n'
            '  return sh.getRange("B2").getValue();\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": _sample_sheet(),
    }
    out = D.run_script_core(job)
    assert out["kind"] == "done"
    assert out["retText"] == "250"
    assert len(out["requests"]) == 2
    assert len(out["undo"]) == 2
    assert out["valuesWritten"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
@pytest.mark.parametrize("body,exp_code,exp_detail_sub", [
    ('sheet.getRange("A1").protect();', "UNSUPPORTED_METHOD", "Range.protect"),
    ('try { sheet.getRange("A1").protect(); } catch (e) {}', "UNSUPPORTED_METHOD", "Range.protect"),
    ('GmailApp.sendEmail("a@example.com", "s", "b");', "EXTERNAL_GLOBAL", "GmailApp.sendEmail"),
    ('ss.getSheetByName("別シート");', "OTHER_SHEET", "別シート"),
    ('var d = new Date();', "DATE_UNSUPPORTED", "new Date"),
    ('sheet.getRange("B3").setFormula("=GOOGLEFINANCE(\\"GOOG\\")"); return sheet.getRange("B3").getValue();', "FORMULA_RECALC", "fn:GOOGLEFINANCE"),
    ('throw new Error("boom");', "RUNTIME_ERROR", "boom"),
])
def test_turbo_structured_fallback_codes(body, exp_code, exp_detail_sub):
    """未対応命令・外部サービス・例外が構造化コード付きで安全にフォールバックすること"""
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  var ss = SpreadsheetApp.getActive();\n'
            '  var sheet = ss.getActiveSheet();\n'
            f'  {body}\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": _sample_sheet(),
    }
    out = D.run_script_core(job)
    assert out["kind"] == "fallback"
    assert out["code"] == exp_code
    assert exp_detail_sub in out["detail"]
    assert "requests" not in out


def test_turbo_fallback_logging_and_stats(tmp_path, monkeypatch):
    """ログ記録・集計（summarize_turbo_stats）と MCP コマンド ws-turbo-stats が正しく動作すること"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    D.log_turbo_event("ok", code="APPLIED", detail="reqs=2", reason="", elapsed_ms=1180, sheet="売上", log_path=log_file)
    D.log_turbo_event("ok", code="NOOP", detail="reqs=0", reason="", elapsed_ms=420, sheet="売上", log_path=log_file)
    D.log_turbo_event("fallback", code="UNSUPPORTED_METHOD", detail="Range.setBorder", reason="Range.setBorder", elapsed_ms=130, sheet="売上", log_path=log_file)
    D.log_turbo_event("fallback", code="UNSUPPORTED_METHOD", detail="Range.setBorder", reason="Range.setBorder", elapsed_ms=125, sheet="請求", log_path=log_file)
    D.log_turbo_event("fallback", code="OTHER_SHEET", detail="ほかのシート", reason="ほかのシート", elapsed_ms=110, sheet="集計", log_path=log_file)

    text = D.summarize_turbo_stats(limit=10, log_path=log_file)
    assert "総試行: 5 件 ／ ターボ成功: 2 件 ／ フォールバック: 3 件（ヒット率: 40.0%）" in text
    assert "平均所要時間: 800 ms" in text
    assert "[UNSUPPORTED_METHOD] Range.setBorder: 2 回" in text
    assert "[OTHER_SHEET] ほかのシート: 1 回" in text

    import gas_mcp_server as srv
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)
    via_mcp = srv.gas("ws-turbo-stats 5")
    assert "GASターボ・エンジン 実行・フォールバック集計" in via_mcp
    assert "Range.setBorder: 2 回" in via_mcp


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_try_script_logs_guards_and_core_fallbacks(tmp_path, monkeypatch):
    """_try_script の各フォールバック経路および NOOP 成功経路が構造化ログへ記録されること"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    monkeypatch.setattr(runner, "_call", lambda st, method, url, params=None: _sample_sheet())
    st = {}
    tgt = {"id": "SS1", "name": "テストブック", "kind": "sheet", "sheet": "データ"}

    # 1. GUARD_DENY
    assert runner._try_script(st, tgt, {"shelf": "script", "code": 'GmailApp.sendEmail("x","y","z");'}) is None
    # 2. GUARD_DELETE（ok=False で clearContent）
    assert runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("A1").clearContent();'}) is None
    # 3. MULTI_SHEET_LIMIT（上限超過）
    many = [f"S{i}" for i in range(D.TURBO_MAX_PREFETCH_SHEETS + 2)]
    assert runner._try_script(st, tgt, {"shelf": "script", "sheets": many, "code": 'return 1;'}) is None
    # 4. コアからの UNSUPPORTED_METHOD
    assert runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("A1").protect();'}) is None
    # 5. NOOP 成功
    res = runner._try_script(st, tgt, {"shelf": "script", "code": 'return sheet.getRange("B2").getValue();'})
    assert res and res["ok"] is True and res["script_fast"] is True

    rows = [ln.split("\t") for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(rows) == 5
    codes = [(r[1], r[2]) for r in rows]
    assert codes == [
        ("fallback", "GUARD_DENY"),
        ("fallback", "GUARD_DELETE"),
        ("fallback", "MULTI_SHEET_LIMIT"),
        ("fallback", "UNSUPPORTED_METHOD"),
        ("ok", "NOOP"),
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_multi_sheet_transfer_and_get_sheets(tmp_path, monkeypatch):
    """同一ブック内の複数シート参照・転記・シート名付き getRange・存在しないシート名 null が 1 往復先読みで動くこと"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ", "sheets": ["データ", "集計"]}

    runner = D.DirectRunner(DummyMgr())
    calls = []

    def fake_call(st, method, url, params=None, json=None):
        calls.append((method, url, params, json))
        if method == "GET":
            return _sample_multi_sheet()
        return {"replies": [], "updatedSpreadsheet": _sample_multi_sheet()}

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS1", "name": "テストブック", "kind": "sheet", "sheet": "データ"}

    code = (
        'var v = sheet.getRange("B2").getValue();\n'
        'var dst = ss.getSheetByName("集計");\n'
        'dst.getRange("B1").setValue(v * 3);\n'
        'var miss = ss.getSheetByName("存在しないシート");\n'
        'var cnt = ss.getSheets().length;\n'
        'var viaRange = ss.getRange("集計!B1").getValue();\n'
        'return cnt + ":" + (miss === null) + ":" + viaRange;\n'
    )
    res = runner._try_script(st, tgt, {"shelf": "script", "code": code})
    assert res and res["ok"] is True and res["script_fast"] is True
    assert any("2:true:300" in n for n in res["notes"])
    # GET が 1 往復で両シートをまとめて取得していること
    get_calls = [c for c in calls if c[0] == "GET"]
    assert len(get_calls) == 1
    ranges_sent = [v for k, v in (get_calls[0][2] or []) if k == "ranges"]
    assert ranges_sent == ["'データ'", "'集計'"]
    # POST の batchUpdate がシート ID 202（集計）へ書いていること
    post_calls = [c for c in calls if c[0] == "POST"]
    assert len(post_calls) == 1
    assert post_calls[0][3]["requests"][0]["updateCells"]["range"]["sheetId"] == 202


def test_turbo_chunk_batch_requests_and_post_split(monkeypatch):
    """2MB 上限（max_bytes）を超えた batchUpdate が複数リクエスト・巨大 updateCells とも安全に分割されること"""
    # 1. 通常サイズは 1 チャンクのまま
    small = [{"repeatCell": {"range": {"sheetId": 1, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 1}, "cell": {}, "fields": "note"}}]
    assert len(D.chunk_batch_requests(small, max_bytes=10_000)) == 1

    # 2. 単一の巨大 updateCells を行単位に安全分割し、全行が欠落なく連続すること
    big_rows = [{"values": [{"userEnteredValue": {"stringValue": "x" * 120}}]} for _ in range(25)]
    big_req = [{
        "updateCells": {
            "range": {"sheetId": 101, "startRowIndex": 5, "endRowIndex": 30, "startColumnIndex": 0, "endColumnIndex": 1},
            "rows": big_rows,
            "fields": "userEnteredValue",
        }
    }]
    chunks = D.chunk_batch_requests(big_req, max_bytes=900)
    assert len(chunks) > 2
    cursor = 5
    rebuilt_rows = []
    for ch in chunks:
        assert D._json_utf8_bytes({"requests": ch}) <= 900
        for rq in ch:
            uc = rq["updateCells"]
            assert uc["range"]["startRowIndex"] == cursor
            assert uc["range"]["endRowIndex"] == cursor + len(uc["rows"])
            cursor = uc["range"]["endRowIndex"]
            rebuilt_rows.extend(uc["rows"])
    assert cursor == 30
    assert len(rebuilt_rows) == 25

    # 3. _post_batch_with_after が最終チャンクだけ includeSpreadsheetInResponse を付けること
    monkeypatch.setattr(D, "TURBO_BATCH_MAX_BYTES", 900)
    posted = []

    class DummyMgr:
        pass

    dr = D.DirectRunner(DummyMgr())
    monkeypatch.setattr(dr, "_call", lambda st, method, url, params=None, json=None: (posted.append((params, json)) or {"updatedSpreadsheet": _sample_sheet()}))
    snap = dr._post_batch_with_after({}, "SS1", big_req, ["'データ'!A1:B5"])
    assert snap is not None
    assert len(posted) == len(chunks)
    for params, body in posted[:-1]:
        assert params is None
        assert "includeSpreadsheetInResponse" not in body
    assert posted[-1][1]["includeSpreadsheetInResponse"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_clear_guard_policy(tmp_path, monkeypatch):
    """clearFormat/clearNote は即ターボ、clearContent/clear は ok=True 時のみターボ、deleteRow は常に遮断されること"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    monkeypatch.setattr(runner, "_call", lambda st, method, url, params=None, json=None: _sample_sheet() if method == "GET" else {"updatedSpreadsheet": _sample_sheet()})
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS1", "name": "テストブック", "kind": "sheet", "sheet": "データ"}

    # ok=False でも clearFormat / clearNote はターボ実行できる
    runner.ok = False
    r_fmt = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("A1:B2").clearFormat();'})
    assert r_fmt and r_fmt["ok"] is True and r_fmt["script_fast"] is True
    r_note = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("A1").clearNote();'})
    assert r_note and r_note["ok"] is True and r_note["script_fast"] is True

    # ok=False の clearContent は GUARD_DELETE で止まる
    assert runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("B2").clearContent();'}) is None

    # ok=True なら clearContent / clear もターボで通り、Undo が台帳に残る
    runner.ok = True
    r_clr = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("B2").clearContent();'})
    assert r_clr and r_clr["ok"] is True and r_clr["script_fast"] is True
    assert len(st["direct_ledger"][-1]["undo"]) >= 1

    # ok=False の deleteRow は遮断、ok=True の deleteRow は完全 Undo 付きでターボ許可
    runner.ok = False
    assert runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.deleteRow(2);'}) is None
    runner.ok = True
    r_del = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.deleteRow(2);'})
    assert r_del and r_del["ok"] is True and r_del["script_fast"] is True
    assert len(st["direct_ledger"][-1]["undo"]) >= 2

    # ok=True でも deleteSheet は常に遮断される
    assert runner._try_script(st, tgt, {"shelf": "script", "code": 'ss.deleteSheet(sheet);'}) is None


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_dry_run_preview_zero_post_and_cache(tmp_path, monkeypatch):
    """dry_run=True は POST 0 回で前後差分プレビューを返し、連続実行時はキャッシュで GET も省略すること"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)
    D._invalidate_dryrun_cache("SS_DRY")

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    calls = []

    def fake_call(st, method, url, params=None, json=None):
        calls.append((method, url))
        return _sample_sheet()

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS_DRY", "name": "テストブック", "kind": "sheet", "sheet": "データ"}

    # ok=False でも dry_run=True なら clearContent を含む変更も安全に仮想実行して差分を確認できる
    code = (
        'sheet.getRange("B2").setValue(999).setBackground("#ffff00");\n'
        'sheet.getRange("A2").clearContent();\n'
        'return "preview_ok";\n'
    )
    res1 = runner._try_script(st, tgt, {"shelf": "script", "code": code}, dry_run=True)
    assert res1 and res1["ok"] is True and res1["dry_run"] is True
    assert [c[0] for c in calls] == ["GET"]  # POST は 0 回
    pv = res1["preview"]
    assert pv["totalCells"] == 2
    assert pv["valueCells"] == 2
    assert pv["overwriteCells"] == 2
    assert pv["clearedCells"] == 1
    assert pv["formatCells"] == 1
    assert any("B2: 100 → 999" in d for d in res1["diff_cells"])
    assert any("A2: A → (空)" in d for d in res1["diff_cells"])

    # 2 回目の連続 dry_run はキャッシュが効いて GET すら 0 回になること
    calls.clear()
    res2 = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("B2").setValue(500);'}, dry_run=True)
    assert res2 and res2["ok"] is True and res2["dry_run"] is True
    assert calls == []

    # format_do がドライラン専用の見やすい出力を返すこと
    import gas_workspace as gw
    wm = gw.WorkspaceManager(client=object(), state_path=tmp_path / ".ws_state.json")
    txt = wm.format_do(res1)
    assert "【ドライラン" in txt
    assert "B2: 100 → 999" in txt
    assert "dry_run を外して実行" in txt


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_dry_run_never_falls_back_to_live_write(tmp_path, monkeypatch):
    """dry_run=True のときは未対応命令や外部命令でも None（本物 GAS 実行）へ流さず安全に止めること"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)
    D._invalidate_dryrun_cache("SS_DRY2")

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    monkeypatch.setattr(runner, "_call", lambda st, method, url, params=None, json=None: _sample_sheet())
    st = {}
    tgt = {"id": "SS_DRY2", "name": "テストブック", "kind": "sheet", "sheet": "データ"}

    r_unsup = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("A1").protect();'}, dry_run=True)
    assert r_unsup is not None and r_unsup["ok"] is False and r_unsup["dry_run"] is True and r_unsup["blocked"] is True
    r_deny = runner._try_script(st, tgt, {"shelf": "script", "code": 'GmailApp.sendEmail("a","b","c");'}, dry_run=True)
    assert r_deny is not None and r_deny["ok"] is False and r_deny["dry_run"] is True and r_deny["blocked"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_safety_lock_blocks_mass_overwrite_until_ok(tmp_path, monkeypatch):
    """未承認（ok=False）の大量上書きは POST 前に自動停止し、ok=True で反映＋キャッシュ破棄されること"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)
    monkeypatch.setattr(D, "TURBO_SAFE_OVERWRITE_LIMIT", 2)
    D._invalidate_dryrun_cache("SS_LOCK")

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    posts = []

    def fake_call(st, method, url, params=None, json=None):
        if method == "POST":
            posts.append(json)
            return {"updatedSpreadsheet": _sample_sheet()}
        return _sample_sheet()

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS_LOCK", "name": "テストブック", "kind": "sheet", "sheet": "データ"}
    code = 'sheet.getRange("A2:B2").setValues([["X", 777]]);'

    # まず dry_run でキャッシュを温める
    r_dry = runner._try_script(st, tgt, {"shelf": "script", "code": code}, dry_run=True)
    assert r_dry["ok"] is True and ("SS_LOCK", ("データ",), "") in D._TURBO_DRYRUN_CACHE

    # ok=False の本番実行は 2 セル上書きで安全ロック発動（POST 0 回）
    runner.ok = False
    r_blk = runner._try_script(st, tgt, {"shelf": "script", "code": code}, dry_run=False)
    assert r_blk and r_blk["ok"] is False and r_blk["blocked"] is True and r_blk["safety_lock"] is True
    assert len(posts) == 0
    assert any("A2: A → X" in d for d in r_blk["diff_cells"])

    import gas_workspace as gw
    wm = gw.WorkspaceManager(client=object(), state_path=tmp_path / ".ws_state.json")
    blk_txt = wm.format_do(r_blk)
    assert "止めました:" in blk_txt and "変更予定（抜粋）:" in blk_txt

    # ok=True で再実行すると本番反映され、ドライランキャッシュも自動破棄されること
    runner.ok = True
    r_ok = runner._try_script(st, tgt, {"shelf": "script", "code": code}, dry_run=False)
    assert r_ok and r_ok["ok"] is True and r_ok["script_fast"] is True
    assert len(posts) == 1
    assert ("SS_LOCK", ("データ",), "") not in D._TURBO_DRYRUN_CACHE

    # 統計出力にドライランと安全ロック件数が出ること
    stats = D.summarize_turbo_stats(limit=10, log_path=log_file)
    assert "ドライラン 1 件 ／ 安全ロック停止 1 件" in stats


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_step4_borders_and_undo():
    """Step 4: Range.setBorder が updateBorders と変更前 Undo を正しく生成すること"""
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("A1:B2").setBorder(true, true, true, true, true, true, "#336699", SpreadsheetApp.BorderStyle.SOLID_MEDIUM);\n'
            '  return "border_ok";\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": _sample_sheet(),
    }
    out = D.run_script_core(job)
    assert out["kind"] == "done"
    assert out["retText"] == "border_ok"
    assert "updateBorders" in out["requests"][0]
    ub = out["requests"][0]["updateBorders"]
    assert ub["top"]["style"] == "SOLID_MEDIUM"
    assert ub["innerHorizontal"]["style"] == "SOLID_MEDIUM"
    assert len(out["undo"]) == 1
    assert out["preview"]["formatCells"] == 4


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_step4_merge_and_break_apart():
    """Step 4: merge / mergeAcross / breakApart が動作し、左上以外に値がある結合は安全にフォールバックすること"""
    # 空セル範囲 C1:D2 の結合と解除
    job_ok = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  var rg = sh.getRange("C1:D2");\n'
            '  rg.merge();\n'
            '  var merged = rg.isPartOfMerge();\n'
            '  rg.breakApart();\n'
            '  var after = rg.isPartOfMerge();\n'
            '  return merged + ":" + after;\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": _sample_sheet(),
    }
    out = D.run_script_core(job_ok)
    assert out["kind"] == "done"
    assert out["retText"] == "true:false"
    assert "mergeCells" in out["requests"][0]
    assert "unmergeCells" in out["requests"][1]
    assert len(out["undo"]) == 2

    # A1:B1（B1 にも値「金額」あり）の結合はデータ消失を避けるため安全にフォールバック
    job_fb = {
        "src": 'function __ws_script__() { SpreadsheetApp.getActiveSheet().getRange("A1:B1").merge(); }\n',
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": _sample_sheet(),
    }
    out_fb = D.run_script_core(job_fb)
    assert out_fb["kind"] == "fallback"
    assert "値のあるセルの結合" in out_fb["reason"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_step4_freeze_and_hide_show():
    """Step 4: 行・列の固定（setFrozenRows/Columns）と表示切替（hideRows/showRows/hideColumns）＋Undo"""
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.setFrozenRows(2);\n'
            '  sh.setFrozenColumns(1);\n'
            '  sh.hideRows(2, 2);\n'
            '  var h2 = sh.isRowHiddenByUser(2);\n'
            '  sh.showRows(2, 1);\n'
            '  var h2b = sh.isRowHiddenByUser(2);\n'
            '  var h3 = sh.isRowHiddenByUser(3);\n'
            '  sh.hideColumns(2);\n'
            '  var hc2 = sh.isColumnHiddenByUser(2);\n'
            '  return [sh.getFrozenRows(), sh.getFrozenColumns(), h2, h2b, h3, hc2].join(",");\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": _sample_sheet(),
    }
    out = D.run_script_core(job)
    assert out["kind"] == "done"
    assert out["retText"] == "2,1,true,false,true,true"
    assert len(out["requests"]) == 5
    assert len(out["undo"]) == 5
    assert out["requests"][0]["updateSheetProperties"]["properties"]["gridProperties"]["frozenRowCount"] == 2
    assert out["requests"][1]["updateSheetProperties"]["properties"]["gridProperties"]["frozenColumnCount"] == 1
    assert out["requests"][2]["updateDimensionProperties"]["properties"]["hiddenByUser"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_step4_date_read_write_roundtrip(monkeypatch):
    """Step 4: Asia/Tokyo の日付シリアル値読み取りと new Date(y,m,d) 書き込みが往復一致すること"""
    _pin_node_tz_tokyo(monkeypatch)
    pre = _sample_sheet()
    # 2026-12-06 の Sheets シリアル値 = 46362
    pre["sheets"][0]["data"][0]["rowData"].append({
        "values": [
            {
                "userEnteredValue": {"numberValue": 46362},
                "effectiveValue": {"numberValue": 46362},
                "formattedValue": "2026/12/06",
                "userEnteredFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy/MM/dd"}},
                "effectiveFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy/MM/dd"}},
            }
        ]
    })
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  var d = sh.getRange("A4").getValue();\n'
            '  var d2 = new Date(2026, 11, 6);\n'
            '  sh.getRange("B4").setValue(d2);\n'
            '  return (d instanceof Date) + ":" + (d.getTime() === d2.getTime());\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre,
    }
    out = D.run_script_core(job)
    assert out["kind"] == "done"
    assert out["retText"] == "true:true"
    written = out["requests"][0]["updateCells"]["rows"][0]["values"][0]
    assert written["userEnteredValue"]["numberValue"] == 46362
    # 書式なしセル B4 への Date 書き込みは本物 GAS と同じロケール既定 DATE 書式が自動付与されること
    assert written["userEnteredFormat"]["numberFormat"] == {"type": "DATE"}


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_worker_restarts_when_tz_changes(monkeypatch):
    """常駐ワーカーは TZ が変わったら起こし直す（前の TZ のまま日付を読まない・2026-12-10）。"""
    monkeypatch.delenv("GAS_TURBO_NO_WORKER", raising=False)
    pre = _sample_sheet()
    pre["sheets"][0]["data"][0]["rowData"].append({"values": [{
        "userEnteredValue": {"numberValue": 46362}, "effectiveValue": {"numberValue": 46362},
        "formattedValue": "2026/12/06",
        "userEnteredFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy/MM/dd"}},
        "effectiveFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy/MM/dd"}},
    }]})
    job = {
        "src": 'function __ws_script__() { return String(SpreadsheetApp.getActiveSheet().getRange("A4").getValue().getDate()); }\n',
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre,
    }
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    out = D.run_script_core(job)
    assert out["kind"] == "done" and out["retText"] == "6", out
    monkeypatch.setenv("TZ", "UTC")  # シートは Asia/Tokyo。起こし直さなければ前の JST の node が done を返してしまう
    assert D.run_script_core(job)["kind"] == "fallback"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_step4_date_edge_cases(monkeypatch):
    """Step 4 日付境界テスト: 1899/12/30 基準・うるう年・時刻(12:00 / 23:59:59)・TZ 不一致フォールバック"""
    _pin_node_tz_tokyo(monkeypatch)
    pre = _sample_sheet()
    # 1900-03-01=61, 2000-02-29=36585, 2024-02-29=45351, 2026-12-06 12:00:00=46362.5, 2026-12-06 23:59:59=46362 + 86399/86400
    s_235959 = 46362 + 86399 / 86400
    date_cells = [
        (61, "yyyy/MM/dd"),
        (36585, "yyyy/MM/dd"),
        (45351, "yyyy/MM/dd"),
        (46362.5, "yyyy/MM/dd HH:mm:ss"),
        (s_235959, "yyyy/MM/dd HH:mm:ss"),
    ]
    pre["sheets"][0]["data"][0]["rowData"].append({
        "values": [
            {
                "userEnteredValue": {"numberValue": num},
                "effectiveValue": {"numberValue": num},
                "formattedValue": "",
                "userEnteredFormat": {"numberFormat": {"type": "DATE_TIME" if "HH" in pat else "DATE", "pattern": pat}},
                "effectiveFormat": {"numberFormat": {"type": "DATE_TIME" if "HH" in pat else "DATE", "pattern": pat}},
            }
            for num, pat in date_cells
        ]
    })
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  var vals = sh.getRange("A4:E4").getValues()[0];\n'
            '  var fmt = function (d) {\n'
            '    return [d.getFullYear(), d.getMonth() + 1, d.getDate(), d.getHours(), d.getMinutes(), d.getSeconds()].join("-");\n'
            '  };\n'
            '  // 既存日付書式セルへ時刻つき Date を書き戻す往復チェック\n'
            '  sh.getRange("D4").setValue(new Date(2026, 11, 6, 12, 0, 0));\n'
            '  sh.getRange("E4").setValue(new Date(2026, 11, 6, 23, 59, 59));\n'
            '  return vals.map(fmt).join(" | ");\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre,
    }
    out = D.run_script_core(job)
    assert out["kind"] == "done"
    assert out["retText"] == "1900-3-1-0-0-0 | 2000-2-29-0-0-0 | 2024-2-29-0-0-0 | 2026-12-6-12-0-0 | 2026-12-6-23-59-59"
    # 書き戻しシリアル値の一致（23:59:59 が翌日繰り上がりしないこと）
    w_noon = out["requests"][0]["updateCells"]["rows"][0]["values"][0]["userEnteredValue"]["numberValue"]
    w_end = out["requests"][1]["updateCells"]["rows"][0]["values"][0]["userEnteredValue"]["numberValue"]
    assert abs(w_noon - 46362.5) < 1e-9
    assert abs(w_end - s_235959) < 1e-9

    # シート TZ が UTC や夏時間あり America/New_York（実行環境 JST と不一致）の場合は 9時間ズレを防ぎ安全にフォールバックすること
    for tz in ("UTC", "America/New_York"):
        pre_tz = _sample_sheet()
        pre_tz["properties"]["timeZone"] = tz
        pre_tz["sheets"][0]["data"][0]["rowData"].append({
            "values": [{
                "userEnteredValue": {"numberValue": 46362},
                "effectiveValue": {"numberValue": 46362},
                "userEnteredFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy/MM/dd"}},
                "effectiveFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy/MM/dd"}},
            }]
        })
        out_tz = D.run_script_core({
            "src": 'function __ws_script__() { return SpreadsheetApp.getActiveSheet().getRange("A4").getValue(); }\n',
            "name": "__ws_script__",
            "ssId": "SS1",
            "sheetName": "データ",
            "selection": "",
            "pre": pre_tz,
        })
        assert out_tz["kind"] == "fallback" and out_tz["code"] == "DATE_UNSUPPORTED"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_stage3_formula_recalc_and_fallback():
    """第3段階: 値書換直後の定番数式（SUM/AVERAGE/IF/SUMIF/COUNTIF/VLOOKUP/INDEX+MATCH/IFERROR/別シート参照）の手元再計算と未対応・循環の安全フォールバック"""
    pre = _sample_multi_sheet()
    # データシート: B2=100, B3=SUM(B2:B2)。値を書き換えた直後に複数の定番数式を書いて即読み取り
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  var ss = SpreadsheetApp.getActive();\n'
            '  var sh = ss.getActiveSheet();\n'
            '  var dst = ss.getSheetByName("集計");\n'
            '  sh.getRange("B2").setValue(250);\n'
            '  var sumNow = sh.getRange("B3").getValue();\n'
            '  sh.getRange("C2").setFormula("=IF(B2>=200, \\"高額\\", \\"通常\\")");\n'
            '  sh.getRange("C3").setFormula("=SUMIF(A2:A2, \\"A\\", B2:B2)");\n'
            '  sh.getRange("D2").setFormula("=VLOOKUP(\\"A\\", A2:B2, 2, FALSE)");\n'
            '  sh.getRange("D3").setFormula("=IFERROR(B2/0, -1)");\n'
            '  sh.getRange("E2").setFormula("=ROUND(AVERAGE(B2, 100) / 3, 1)");\n'
            '  dst.getRange("B1").setFormula("=データ!B3 * 2");\n'
            '  return [sumNow, sh.getRange("C2").getValue(), sh.getRange("C3").getValue(),\n'
            '          sh.getRange("D2").getValue(), sh.getRange("D3").getValue(),\n'
            '          sh.getRange("E2").getValue(), dst.getRange("B1").getValue()].join("|");\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre,
        "allSheetNames": ["データ", "集計"],
    }
    out = D.run_script_core(job)
    assert out["kind"] == "done"
    assert out["retText"] == "250|高額|250|250|-1|58.3|500"

    # 循環参照（A5=B5, B5=A5）は安全に FORMULA_RECALC でフォールバックすること
    job_circ = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("A5").setFormula("=B5+1");\n'
            '  sh.getRange("B5").setFormula("=A5+1");\n'
            '  return sh.getRange("A5").getValue();\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": _sample_sheet(),
    }
    out_circ = D.run_script_core(job_circ)
    assert out_circ["kind"] == "fallback" and out_circ["code"] == "FORMULA_RECALC"
    assert "circular" in out_circ["detail"]

    # 未対応関数（IMPORTRANGE / QUERY）は安全に FORMULA_RECALC でフォールバックすること
    for fn_expr, exp_fn in [('=IMPORTRANGE("id","A1")', "IMPORTRANGE"), ('=QUERY(A1:B3,"select *")', "QUERY")]:
        out_u = D.run_script_core({
            "src": f'function __ws_script__() {{ var sh = SpreadsheetApp.getActiveSheet(); sh.getRange("C1").setFormula(\'{fn_expr}\'); return sh.getRange("C1").getValue(); }}\n',
            "name": "__ws_script__",
            "ssId": "SS1",
            "sheetName": "データ",
            "selection": "",
            "pre": _sample_sheet(),
        })
        assert out_u["kind"] == "fallback" and out_u["code"] == "FORMULA_RECALC"
        assert exp_fn in out_u["detail"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_large_sheet_partial_range_python(tmp_path, monkeypatch):
    """残①: Python 側の 3万セル超え部分読み範囲推定と部分 GET 実行が機能すること"""
    assert D.infer_large_sheet_partial_range('sheet.getRange("A1:D10").setBackground("#eee");', 1500, 25) == "A1:D10"
    assert D.infer_large_sheet_partial_range('sheet.getRange(2, 1, 5, 3).getValues();', 1500, 25) == "A2:C6"
    assert D.infer_large_sheet_partial_range('sheet.getDataRange().getValues();', 1500, 25) == ""

    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "大表", "sheet_dims": {"大表": {"rows": 1500, "cols": 25}}}

    runner = D.DirectRunner(DummyMgr())
    gets = []
    pre_part = _sample_sheet("大表")
    pre_part["sheets"][0]["properties"]["gridProperties"] = {"rowCount": 1500, "columnCount": 25, "frozenRowCount": 1}

    def fake_call(st, method, url, params=None, json=None):
        if method == "GET":
            gets.append(params)
            return pre_part
        return {"updatedSpreadsheet": pre_part}

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS_BIG", "name": "巨大ブック", "kind": "sheet", "sheet": "大表"}
    res = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("A1:B2").setBackground("#ffff00");'})
    assert res and res["ok"] is True and res["script_fast"] is True
    assert gets and ("ranges", "'大表'!A1:B2") in gets[0]
    assert any("部分読み（A1:B2）" in n for n in res["notes"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_struct_insert_delete_sort_filter_and_undo():
    """残②: 行/列の挿入削除・並べ替え・フィルタと完全逆順 Undo が正確に生成されること"""
    # 1. 行挿入と行削除＋完全逆順 Undo 順序確認（insertDimension が Undo の 1 番目に来ること）
    pre = _sample_sheet()
    pre["sheets"][0]["data"][0]["rowData"] = [
        {"values": [{"userEnteredValue": {"stringValue": "品目"}, "effectiveValue": {"stringValue": "品目"}},
                    {"userEnteredValue": {"stringValue": "点数"}, "effectiveValue": {"stringValue": "点数"}}]},
        {"values": [{"userEnteredValue": {"stringValue": "B"}, "effectiveValue": {"stringValue": "B"}},
                    {"userEnteredValue": {"numberValue": 10}, "effectiveValue": {"numberValue": 10}}]},
        {"values": [{"userEnteredValue": {"stringValue": "A"}, "effectiveValue": {"stringValue": "A"}},
                    {"userEnteredValue": {"numberValue": 30}, "effectiveValue": {"numberValue": 30}}]},
        {"values": [{"userEnteredValue": {"stringValue": "C"}, "effectiveValue": {"stringValue": "C"}},
                    {"userEnteredValue": {"numberValue": 20}, "effectiveValue": {"numberValue": 20}}]},
    ]
    out_ins = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.insertRowsBefore(2, 2);\n'
            '  sh.getRange("A2").setValue("新規");\n'
            '  return sh.getMaxRows() + ":" + sh.getRange("A4").getValue();\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre,
    })
    assert out_ins["kind"] == "done" and out_ins["retText"] == "22:B"
    assert "insertDimension" in out_ins["requests"][0]
    assert "deleteDimension" in out_ins["undo"][-1]

    out_del = D.run_script_core({
        "src": 'function __ws_script__() { var sh = SpreadsheetApp.getActiveSheet(); sh.deleteRow(2); return sh.getRange("A2").getValue(); }\n',
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre,
    })
    assert out_del["kind"] == "done" and out_del["retText"] == "A"
    assert "deleteDimension" in out_del["requests"][0]
    # Undo の先頭が insertDimension（枠復元）、後ろに属性・セル復元が並ぶこと
    assert "insertDimension" in out_del["undo"][0]
    assert any("updateCells" in rq for rq in out_del["undo"][1:])
    assert out_del["preview"]["clearedCells"] == 2

    # 2. Range.sort（降順）＋メモリ同期＋Undo
    out_sort = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("A2:B4").sort({ column: 2, ascending: false });\n'
            '  return sh.getRange("A2:A4").getValues().map(function(r){ return r[0]; }).join(",");\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre,
    })
    assert out_sort["kind"] == "done" and out_sort["retText"] == "A,C,B"
    assert out_sort["requests"][0]["sortRange"]["sortSpecs"][0]["sortOrder"] == "DESCENDING"
    assert "updateCells" in out_sort["undo"][0]

    # 3. createFilter -> getFilter -> remove ＋逆 Undo
    out_flt = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  var f = sh.getRange("A1:B4").createFilter();\n'
            '  var a1 = sh.getFilter().getRange().getA1Notation();\n'
            '  f.remove();\n'
            '  return a1 + ":" + (sh.getFilter() === null);\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre,
    })
    assert out_flt["kind"] == "done" and out_flt["retText"] == "A1:B4:true"
    assert "setBasicFilter" in out_flt["requests"][0]
    assert "clearBasicFilter" in out_flt["requests"][1]


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_dry_run_two_stage_commit_token(tmp_path, monkeypatch):
    """残⑤: dry_run=True で発行された commit_token を使い、再計算・再 GET なしで即反映＋使い捨てされること"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)
    D._invalidate_dryrun_cache("SS_CMT")

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    calls = []

    def fake_call(st, method, url, params=None, json=None):
        calls.append(method)
        return _sample_sheet() if method == "GET" else {"updatedSpreadsheet": _sample_sheet()}

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS_CMT", "name": "テストブック", "kind": "sheet", "sheet": "データ"}

    # Step A: ドライランで commit_token 取得
    r_dry = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("B2").setValue(888);'}, dry_run=True)
    assert r_dry["ok"] is True and r_dry["commit_token"]
    tk = r_dry["commit_token"]
    assert calls == ["GET"]

    # Step B: commit_token で再計算なし即確定（GET=0, Node呼び出し=0, POST=1）
    calls.clear()
    monkeypatch.setattr(D, "run_script_core", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("再計算されてはいけません")))
    r_cmt = runner._try_script(st, tgt, {"shelf": "script", "commit_token": tk, "code": ""})
    assert r_cmt and r_cmt["ok"] is True and r_cmt["committed"] is True
    assert calls == ["POST"]
    assert len(st["direct_ledger"][-1]["undo"]) == 1

    # Step C: 使い捨てのため同じトークンの再使用は拒否されること
    r_again = runner._try_script(st, tgt, {"shelf": "script", "commit_token": tk, "code": ""})
    assert r_again and r_again["ok"] is False and r_again["blocked"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_optional_hyperformula_hook_and_sidebar_dryrun_ui():
    """残⑥＆残③: 外部 HyperFormula 任意フックの委譲動作と操作窓テンプレートの試し見ボタン統合確認"""
    import subprocess
    js = r"""
const { createCore } = require('./gas_turbo_core.js');
const { createOptionalFormulaEval } = require('./gas_turbo_runner.js');
const mockHF = {
  buildFromSheets: (sheets, cfg) => ({
    getSheetId: (name) => (name in sheets ? 0 : undefined),
    getCellValue: () => (cfg.useArrayArithmetic === false ? 42.5 : -1),
    destroy: () => {}
  })
};
const extEval = createOptionalFormulaEval(mockHF);
const core = createCore();
const pre = {
  properties: { title: 'T', locale: 'ja_JP', timeZone: 'Asia/Tokyo', defaultFormat: {} },
  sheets: [{
    properties: { sheetId: 1, title: 'S', index: 0, gridProperties: { rowCount: 10, columnCount: 5, frozenRowCount: 0 } },
    data: [{ startRow: 0, startColumn: 0, rowData: [], rowMetadata: [], columnMetadata: [] }]
  }]
};
const out = core.run({
  src: 'function f(){ var sh=SpreadsheetApp.getActiveSheet(); sh.getRange("A1").setFormula("=STDEV(B1:B5)"); return sh.getRange("A1").getValue(); }',
  name: 'f', ssId: 'X', sheetName: 'S', pre
}, { http: () => { throw new Error('no'); }, evalFormula: extEval });
console.log(JSON.stringify({ kind: out.kind, retText: out.retText }));
"""
    p = subprocess.run(["node", "-e", js], cwd=str(HERE), capture_output=True, text=True, check=True)
    res = __import__("json").loads(p.stdout)
    assert res == {"kind": "done", "retText": "42.5"}

    # 操作窓テンプレートに「試し見」ボタン（ID重複なし）・2MB分割・Undo上限・安全ロック・4大強化が入っていること
    html = (HERE / "combo_sidebar_template.html").read_text(encoding="utf-8")
    assert 'id="btnQuickPreview"' in html
    assert html.count('id="btnQuickDryRun"') == 1
    assert "chunkBrowserBatchRequests" in html
    assert "pushDirectUndoCapped" in html
    assert 'id="turboProgressBar"' not in html and 'id="btnTurboCancel"' not in html
    assert 'id="turboUndoCount"' in html and 'id="turboUndoSummary"' in html
    assert "cancelActiveTurboRun" in html and "updateTurboUndoUi" in html
    assert "Googleアカウントの複数ログイン" in html
    assert "【ドライラン（試し見・本番へは書いていません）】" in html


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_huge_touch_avoids_inline_response_and_undo_ok_skips_get(tmp_path, monkeypatch):
    """実機鍛錬で発見した穴②の再発防止: 1万セル超の書き込みで巨大 inline 応答を要求せず、undo(ok=True) で不要 GET を省くこと"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "大表"}

    runner = D.DirectRunner(DummyMgr())
    pre_big = _sample_sheet("大表")
    pre_big["sheets"][0]["properties"]["gridProperties"] = {"rowCount": 1200, "columnCount": 15, "frozenRowCount": 0}
    post_bodies = []
    undo_calls = []

    def fake_call(st, method, url, params=None, json=None):
        if method == "POST":
            post_bodies.append(json)
            return {"replies": []}
        return pre_big

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS_HUGE", "name": "大表ブック", "kind": "sheet", "sheet": "大表"}

    # 1,000行 × 15列 = 15,000 セルへ一括背景色（repeatCell 1発だが touched > 10,000）
    res = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange(1, 1, 1000, 15).setBackground("#f3f6fa");'})
    assert res and res["ok"] is True and res["script_fast"] is True
    # 1万セル超では includeSpreadsheetInResponse を付けない（巨大応答ハング防止）
    assert len(post_bodies) == 1
    assert "includeSpreadsheetInResponse" not in post_bodies[0]
    led_item = st["direct_ledger"][-1]
    # 指紋対象 touched は先頭 60 行へ軽量キャップされていること
    assert led_item["touched"][0][3] <= 60

    # undo(ok=True) は不要な GET を一切呼ばず即 POST すること
    monkeypatch.setattr(runner, "_call", lambda st, m, u, params=None, json=None: (undo_calls.append(m) or {"replies": []}))
    u_ok = runner.undo(st, led_item, ok=True)
    assert u_ok["ok"] is True
    assert undo_calls == ["POST"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_100knock_regressions(tmp_path, monkeypatch):
    """実機100本ノック＆第4波で発見した5件の仕様差・不具合の恒久回帰テスト"""
    # 1. setFrozenRows / hideRows 等が本物 GAS 準拠で undefined(void) を返すこと
    out_void = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  var r1 = sh.setFrozenRows(1);\n'
            '  var r2 = sh.setFrozenColumns(1);\n'
            '  var r3 = sh.hideRows(2);\n'
            '  var r4 = sh.showRows(2);\n'
            '  return [r1 === undefined, r2 === undefined, r3 === undefined, r4 === undefined].join(",");\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(),
    })
    assert out_void["kind"] == "done" and out_void["retText"] == "true,true,true,true"

    # 2. 業務コード文字列（P01 / SKU-001 / ORD-2026-01 / EMP_99）は過剰フォールバックせず文字列として書き込めること
    out_code = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("A2:D2").setValues([["P01", "SKU-001", "ORD-2026-01", "EMP_99"]]);\n'
            '  return sh.getRange("A2:D2").getValues()[0].join("|");\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(),
    })
    assert out_code["kind"] == "done" and out_code["retText"] == "P01|SKU-001|ORD-2026-01|EMP_99"

    # 3. setBackground("transparent") は backgroundColorStyle:{} を書き、getBackground() は "#ffffff" を返すこと
    out_tr = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("A1").setBackground("#ff0000");\n'
            '  sh.getRange("A1").setBackground("transparent");\n'
            '  return sh.getRange("A1").getBackground();\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(),
    })
    assert out_tr["kind"] == "done" and out_tr["retText"] == "#ffffff"
    assert out_tr["requests"][1]["repeatCell"]["cell"]["userEnteredFormat"]["backgroundColorStyle"] == {}

    # 4. 数値セルへの setNumberFormat("@") は userEnteredValue を stringValue へ変換し、Undo で numberValue を復元すること
    out_txt = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("B2").setNumberFormat("@");\n'
            '  return typeof sh.getRange("B2").getValue() + ":" + sh.getRange("B2").getValue();\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(),
    })
    assert out_txt["kind"] == "done" and out_txt["retText"] == "string:100"
    assert out_txt["requests"][0]["updateCells"]["rows"][0]["values"][0]["userEnteredValue"] == {"stringValue": "100"}
    assert out_txt["undo"][0]["repeatCell"]["cell"]["userEnteredValue"] == {"numberValue": 100}

    # 5. 存在しないシート名を getSheetByName した際、キャッシュ空でも HTTP 400 を自己回復して null を返すこと
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    pre_s = _sample_sheet("データ")
    calls = []

    def fake_call(st, method, url, params=None, json=None):
        calls.append((method, params))
        if method == "GET":
            rngs = [v for k, v in (params or []) if k == "ranges"]
            if any("無いシート" in r for r in rngs):
                raise RuntimeError('HTTP 400: Unable to parse range: \'無いシート\'')
            if any(k == "fields" and v == "sheets(properties(title))" for k, v in (params or [])):
                return {"sheets": [{"properties": {"title": "データ"}}]}
            return pre_s
        return {"updatedSpreadsheet": pre_s}

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS_MISS", "name": "ブック", "kind": "sheet", "sheet": "データ"}
    res = runner._try_script(st, tgt, {"shelf": "script", "code": 'var x = ss.getSheetByName("無いシート"); return x === null;'})
    assert res and res["ok"] is True and res["script_fast"] is True
    assert any("true" in n for n in res["notes"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_insert_dim_format_inheritance_regression():
    """番外編で発見した行・列挿入時のメモリ内書式継承（insertRowAfter/Before, insertColumnAfter/Before）の恒久回帰テスト"""
    pre = _sample_sheet()
    pre["sheets"][0]["data"][0]["rowData"] = [
        {"values": [
            {"userEnteredValue": {"stringValue": "H1"}, "userEnteredFormat": {"backgroundColorStyle": {"rgbColor": {"red": 1, "green": 0.8, "blue": 0.8}}, "textFormat": {"bold": True}}},
            {"userEnteredValue": {"stringValue": "H2"}, "userEnteredFormat": {"backgroundColorStyle": {"rgbColor": {"red": 0.8, "green": 1, "blue": 0.8}}, "textFormat": {"bold": True}}},
        ]},
        {"values": [
            {"userEnteredValue": {"stringValue": "R2"}, "userEnteredFormat": {"backgroundColorStyle": {"rgbColor": {"red": 1, "green": 0.9, "blue": 0.6}}, "textFormat": {"bold": True}}},
            {"userEnteredValue": {"stringValue": "B2"}},
        ]},
        {"values": [
            {"userEnteredValue": {"stringValue": "R3"}, "userEnteredFormat": {"backgroundColorStyle": {"rgbColor": {"red": 0.8, "green": 0.9, "blue": 1}}}},
            {"userEnteredValue": {"stringValue": "B3"}},
        ]},
    ]
    out = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.insertRowAfter(2);\n'
            '  var a3 = sh.getRange("A3").getBackground() + ":" + sh.getRange("A3").getFontWeight();\n'
            '  sh.insertRowBefore(1);\n'
            '  var a1 = sh.getRange("A1").getBackground() + ":" + sh.getRange("A1").getFontWeight();\n'
            '  sh.insertColumnAfter(2);\n'
            '  var c2 = sh.getRange("C2").getBackground() + ":" + sh.getRange("C2").getFontWeight();\n'
            '  return [a3, a1, c2].join("|");\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre,
    })
    assert out["kind"] == "done"
    assert out["retText"] == "#ffe699:bold|#ffcccc:bold|#ccffcc:bold"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_boss_and_fuzz_regressions():
    """魔境テスト＆ランダム・ファジングで発見した 2 件の恒久回帰テスト（行挿入後getFormulaの安全FB／clearFormatのnumberFormat保持）"""
    # 1. 行挿入直後に既存数式セルの getFormula() を呼んだ場合は自動シフト後の正確な数式を返し、
    #    参照先が消える行削除（#REF! 発生）の場合は FORMULA_RECALC で安全フォールバックすること
    out_f = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.insertRowBefore(2);\n'
            '  return sh.getRange("B4").getFormula();\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(),
    })
    assert out_f["kind"] == "done" and out_f["retText"] == "=SUM(B3:B3)"
    out_f_del = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.deleteRow(2);\n'
            '  return sh.getRange("B2").getFormula();\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(),
    })
    assert out_f_del["kind"] == "fallback" and out_f_del["code"] == "FORMULA_RECALC"

    # 2. clearFormat() は背景色・太字などを消しつつ numberFormat を保持すること（本物 GAS 準拠）
    out_cf = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("B2").setNumberFormat("0.00").setBackground("#ffff00").setFontWeight("bold");\n'
            '  sh.getRange("B2").clearFormat();\n'
            '  return sh.getRange("B2").getBackground() + "|" + sh.getRange("B2").getFontWeight() + "|" + sh.getRange("B2").getNumberFormat();\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(),
    })
    assert out_cf["kind"] == "done"
    assert out_cf["retText"] == "#ffffff|normal|0.00"
    last_uc = out_cf["requests"][-1]["updateCells"]["rows"][0]["values"][0]
    assert last_uc == {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "0.00"}}}


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_partial_batch_write_auto_rollback_and_offline_rescue(tmp_path, monkeypatch):
    """カオス耐性: 分割送信の 2 発目で通信断した際、二重実行せず自動ロールバックし、ロールバックも失敗時は台帳 D 番号を残すこと"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    pre_s = _sample_sheet("データ")
    orig_chunk = D.chunk_batch_requests

    # ケース1: 2発目通信断 → 3発目の自動ロールバック POST が成功して rolled_back=True
    state1 = {"posts": 0}
    monkeypatch.setattr(D, "chunk_batch_requests", lambda r, *a, **kw: ([r[:1], r[1:]] if len(r) >= 2 and state1["posts"] == 0 else orig_chunk(r, *a, **kw)))

    def fake_call_rb_ok(st, method, url, params=None, json=None):
        if method == "POST":
            state1["posts"] += 1
            if state1["posts"] == 2:
                raise ConnectionError("drop chunk 2")
            return {"replies": []}
        return pre_s

    monkeypatch.setattr(runner, "_call", fake_call_rb_ok)
    st1 = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS_CHAOS", "name": "カオスブック", "kind": "sheet", "sheet": "データ"}
    code = 'sheet.getRange("A2").setBackground("#ff0000"); sheet.getRange("B2").setBackground("#00ff00");'
    res1 = runner._try_script(st1, tgt, {"shelf": "script", "code": code})
    assert res1 and res1["ok"] is False and res1["partial_write"] is True and res1["rolled_back"] is True
    assert state1["posts"] == 3  # 1発目成功 + 2発目失敗 + 3発目自動ロールバック

    # ケース2: 2発目通信断＋自動ロールバックも通信断 → rolled_back=False & backup="D1" が台帳に保存されること
    state2 = {"posts": 0}
    monkeypatch.setattr(D, "chunk_batch_requests", lambda r, *a, **kw: ([r[:1], r[1:]] if len(r) >= 2 and state2["posts"] == 0 else orig_chunk(r, *a, **kw)))

    def fake_call_offline(st, method, url, params=None, json=None):
        if method == "POST":
            state2["posts"] += 1
            if state2["posts"] >= 2:
                raise ConnectionError("offline")
            return {"replies": []}
        return pre_s

    monkeypatch.setattr(runner, "_call", fake_call_offline)
    st2 = {"direct_token": {"token": "tok"}}
    res2 = runner._try_script(st2, tgt, {"shelf": "script", "code": code})
    assert res2 and res2["ok"] is False and res2["partial_write"] is True and res2["rolled_back"] is False
    assert str(res2["backup"]).startswith("D") and len(st2["direct_ledger"]) == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_node_host_globals_shadowed():
    """Node.js 固有グローバル（process/global/Buffer/require 等）がサンドボックス内で遮蔽されること"""
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  return [typeof process, typeof global, typeof Buffer, typeof require, typeof module].join(",");\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": _sample_sheet(),
    }
    out = D.run_script_core(job)
    assert out["kind"] == "done"
    assert out["retText"] == "undefined,undefined,undefined,undefined,undefined"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_date_string_unsupported_timezone_fallback():
    """未対応タイムゾーンのシートでは new Date(文字列) が安全にフォールバックすること"""
    pre = _sample_sheet()
    pre["properties"]["timeZone"] = "America/New_York"
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  var d = new Date("2026/12/06");\n'
            '  sh.getRange("B2").setValue(d);\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre,
    }
    out = D.run_script_core(job)
    assert out["kind"] == "fallback"
    assert out["code"] == "DATE_UNSUPPORTED"


def test_turbo_stats_includes_median(tmp_path):
    """summarize_turbo_stats が平均に加えて中央値（median）を出力すること"""
    log_file = tmp_path / "stats_med.tsv"
    D.log_turbo_event("ok", code="APPLIED", detail="reqs=1", elapsed_ms=300, sheet="A", log_path=log_file)
    D.log_turbo_event("ok", code="APPLIED", detail="reqs=1", elapsed_ms=500, sheet="A", log_path=log_file)
    D.log_turbo_event("ok", code="APPLIED", detail="reqs=1", elapsed_ms=10000, sheet="A", log_path=log_file)
    text = D.summarize_turbo_stats(limit=5, log_path=log_file)
    assert "中央値 500 ms" in text


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase1_1_partial_batch_undo_only_sent_chunks_no_unapplied_delete(tmp_path, monkeypatch):
    """分割送信の2発目（未送信の行挿入を含む）で失敗した際、送信済み1発目のUndoのみを実行し未送信のdeleteDimensionを撃たないこと"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    pre_s = _sample_sheet("データ")
    orig_chunk = D.chunk_batch_requests

    # 1発目: B2=999 に更新、2発目: 1行目に行挿入（ここで通信失敗）
    posted_batches = []
    state = {"posts": 0}
    monkeypatch.setattr(
        D, "chunk_batch_requests",
        lambda r, *a, **kw: ([r[:1], r[1:]] if len(r) >= 2 and state["posts"] == 0 else orig_chunk(r, *a, **kw)),
    )

    def fake_call(st, method, url, params=None, json=None):
        if method == "POST":
            state["posts"] += 1
            posted_batches.append(json["requests"])
            if state["posts"] == 2:
                raise ConnectionError("chunk 2 failed before insertDimension")
            return {"replies": []}
        return pre_s

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS_SAFE_RB", "name": "安全ロールバック検証", "kind": "sheet", "sheet": "データ"}
    code = 'sheet.getRange("B2").setValue(999); sheet.insertRowBefore(1);'
    res = runner._try_script(st, tgt, {"shelf": "script", "code": code})
    assert res and res["ok"] is False and res["partial_write"] is True and res["rolled_back"] is True
    assert state["posts"] == 3
    rb_reqs = posted_batches[2]
    assert len(rb_reqs) == 1
    assert "deleteDimension" not in rb_reqs[0], "未送信の insertDimension に対する deleteDimension が誤発火しています"
    assert "repeatCell" in rb_reqs[0]

    # 単一 updateCells が行分割されて前半チャンクだけ送信成功した場合の部分スライス検証
    big_out = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  var pad = "X".repeat(200);\n'
            '  sh.getRange("B1:B3").setValues([[pad + "1"], [pad + "2"], [pad + "3"]]);\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(),
    })
    split_reqs = D._split_update_cells_req(big_out["requests"][0], max_bytes=300)
    assert len(split_reqs) >= 2
    sub_undo = D.build_partial_undo_requests(big_out, [[split_reqs[0]]])
    assert len(sub_undo) == 1
    u_gr = sub_undo[0]["updateCells"]["range"]
    assert u_gr["startRowIndex"] == split_reqs[0]["updateCells"]["range"]["startRowIndex"]
    assert u_gr["endRowIndex"] == split_reqs[0]["updateCells"]["range"]["endRowIndex"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase1_2_browser_chunk_second_failure_never_double_executes():
    """ブラウザ側（05a_mymacro_runner.js）の分割送信で2チャンク目がHTTP失敗した際、本物GASへ二重実行せず送信済み分のみロールバックすること"""
    import json as _json
    import re as _re
    import subprocess as _sp

    html = (HERE / "combo_sidebar_template.html").read_text(encoding="utf-8")
    scripts = _re.findall(r"<script>([\s\S]*?)</script>", html)
    node_driver = r"""
const vm = require('vm');
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const mkEl = () => ({ value:'', textContent:'', innerHTML:'', checked:false, disabled:false, style:{}, dataset:{},
  classList:{add(){},remove(){},toggle(){},contains(){return false;}}, addEventListener(){}, querySelector(){return null;},
  querySelectorAll(){return [];}, appendChild(){}, focus(){}, select(){}, scrollTop:0, scrollHeight:0, getAttribute(){return '';}, setAttribute(){} });
const elsMap = {};
const posted = [];
let postCount = 0;
class FakeWorker {
  constructor() { this.onmessage = null; this.onerror = null; }
  postMessage(job) {
    const core = sandbox.__comboDirectTest.comboMacroRunnerCore();
    const out = core.run(job, { http: () => ({ status: 200, json: input.pre }) });
    setImmediate(() => { if (this.onmessage) this.onmessage({ data: out }); });
  }
  terminate() {}
}
const fakeFetch = (url, opts) => {
  if (opts && opts.method === 'POST') {
    postCount++;
    const body = JSON.parse(opts.body);
    posted.push(body.requests);
    if (postCount === 2) {
      return Promise.resolve({ ok: false, status: 500, text: () => Promise.resolve('server error') });
    }
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ replies: [] }) });
  }
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(input.pre) });
};
const sandbox = {
  console, setTimeout, clearTimeout, setImmediate, performance: { now: () => 10 },
  Worker: FakeWorker, Blob: function(a){ this.a = a; }, URL: { createObjectURL: () => 'blob:mock' },
  fetch: fakeFetch, TextEncoder,
  document: { getElementById: (id) => (elsMap[id] || (elsMap[id] = mkEl())), querySelector: () => mkEl(), querySelectorAll: () => [], createElement: () => mkEl(), createDocumentFragment: () => ({ appendChild(){} }), addEventListener(){} },
  window: { addEventListener(){} }, localStorage: { getItem(){ return null; }, setItem(){} }
};
sandbox.globalThis = sandbox;
for (const sc of input.scripts) vm.runInNewContext(sc, sandbox);
// BROWSER_MAX_BATCH_BYTES 相当で 2 チャンクに分かれるよう長めの文字列と insertRowBefore を組む
const dt = sandbox.__comboDirectTest;
const pad = 'X'.repeat(950000);
const macroSrc = `function bigMacro() {
  var sh = SpreadsheetApp.getActiveSheet();
  sh.getRange("A2").setValue(${JSON.stringify(pad)});
  sh.getRange("B2").setValue(${JSON.stringify(pad)});
  sh.insertRowBefore(1);
}`;
dt.state.oauthToken = 'tok';
dt.state.target = { id: 'SS_BR', kind: 'sheet', name: 'ブック', sheet: 'データ' };
dt.state.quick.myStamp = 'S1';
dt.state.quick.codeCache = { stamp: 'S1', map: { bigMacro: macroSrc }, src: macroSrc };
dt.els.chkBackup.checked = false;
let fallbackCount = 0;
const handled = dt.tryRunMyMacroInBrowser({ src: 'my', name: 'bigMacro' }, 'データ', () => { fallbackCount++; });
setTimeout(() => {
  console.log(JSON.stringify({ handled, fallbackCount, postCount, postedKinds: posted.map(ch => ch.map(r => Object.keys(r)[0])) }));
}, 120);
"""
    p = _sp.run(
        [shutil.which("node"), "-e", node_driver],
        input=_json.dumps({"scripts": scripts, "pre": _sample_sheet("データ")}, ensure_ascii=False).encode("utf-8"),
        capture_output=True, timeout=15,
    )
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")
    res = _json.loads(p.stdout.decode("utf-8"))
    assert res["handled"] is True
    assert res["fallbackCount"] == 0, "2チャンク目失敗時に本物GASへフォールバック（二重実行）してはいけません"
    assert res["postCount"] == 3  # チャンク1成功 + チャンク2失敗(HTTP 500) + 自動ロールバックPOST
    rb_kinds = res["postedKinds"][2]
    assert "deleteDimension" not in rb_kinds, "未送信チャンクの deleteDimension がロールバックで発火しています"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase1_3_formula_wildcard_empty_vs_zero_and_existing_error_iferror():
    """数式エンジン: ワイルドカードの安全フォールバック、空セルと0の厳密区別、既存エラーセルのIFERROR捕捉"""
    # 1) COUNTIF / VLOOKUP のワイルドカードは誤答(0)を返さず FORMULA_RECALC へフォールバックすること
    pre_wc = _sample_sheet()
    pre_wc["sheets"][0]["data"][0]["rowData"].append({"values": [
        {"userEnteredValue": {"formulaValue": '=COUNTIF(A2:A3, "A*")'}, "effectiveValue": {"numberValue": 1}, "formattedValue": "1"},
    ]})
    out_wc = D.run_script_core({
        "src": 'function __ws_script__() { var sh = SpreadsheetApp.getActiveSheet(); sh.getRange("B2").setValue(200); return sh.getRange("A4").getValue(); }',
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre_wc,
    })
    assert out_wc["kind"] == "fallback" and out_wc["code"] == "FORMULA_RECALC"

    # 2) 空セル範囲に対する COUNTIF(range, 0) は 0、COUNTIF(range, "") は空セル数、VLOOKUP(0, ...) は空セルに誤一致しないこと
    pre_ez = _sample_sheet()
    pre_ez["sheets"][0]["data"][0]["rowData"].append({"values": [
        {"userEnteredValue": {"formulaValue": "=COUNTIF(E1:E5, 0)"}, "effectiveValue": {"numberValue": 0}, "formattedValue": "0"},
        {"userEnteredValue": {"formulaValue": '=COUNTIF(E1:E5, "")'}, "effectiveValue": {"numberValue": 5}, "formattedValue": "5"},
        {"userEnteredValue": {"formulaValue": "=VLOOKUP(0, E1:F5, 2, FALSE)"}, "effectiveValue": {"errorValue": {"type": "N_A"}}, "formattedValue": "#N/A"},
    ]})
    out_ez = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("B2").setValue(200);\n'
            '  return [sh.getRange("A4").getValue(), sh.getRange("B4").getValue(), sh.getRange("C4").getValue()].join("|");\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre_ez,
    })
    assert out_ez["kind"] == "done"
    assert out_ez["retText"] == "0|5|#N/A"

    # 3) 既存エラーセル（#N/A）を参照する IFERROR が正しく代替値（42）を返すこと
    pre_err = _sample_sheet()
    pre_err["sheets"][0]["data"][0]["rowData"].append({"values": [
        {"userEnteredValue": {"stringValue": "bad"}, "effectiveValue": {"errorValue": {"type": "N_A"}}, "formattedValue": "#N/A"},
        {"userEnteredValue": {"formulaValue": "=IFERROR(A4, 42)"}, "effectiveValue": {"numberValue": 42}, "formattedValue": "42"},
    ]})
    out_err = D.run_script_core({
        "src": 'function __ws_script__() { var sh = SpreadsheetApp.getActiveSheet(); sh.getRange("B2").setValue(200); return sh.getRange("B4").getValue(); }',
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre_err,
    })
    assert out_err["kind"] == "done"
    assert out_err["retText"] == "42"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase1_4_sort_preserves_cell_flags_across_row_moves():
    """Range.sort() 実行後に S.flags が移動先の行へ追従し、getDisplayValue() が狂わないこと"""
    pre = _sample_sheet()
    pre["sheets"][0]["data"][0]["rowData"][2]["values"][1] = {
        "userEnteredValue": {"numberValue": 50},
        "effectiveValue": {"numberValue": 50},
        "formattedValue": "50",
    }
    out = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("B2").setValue("NEW_TEXT");\n'
            '  sh.getRange("A2:B3").sort({column: 1, ascending: false});\n'
            '  return sh.getRange("B2").getDisplayValue() + "|" + sh.getRange("B3").getDisplayValue();\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre,
    })
    assert out["kind"] == "done"
    assert out["retText"] == "50|NEW_TEXT"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase1_5_script_guards_bracket_bypass_and_string_comment_no_false_positive(tmp_path, monkeypatch):
    """削除・禁止語ガード: 角括弧・動的結合バイパスを阻止し、文字列リテラル・コメントでは誤爆しないこと"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    # 静的検査のテスト
    assert D._check_script_delete_guard('sheet.getRange("A2")["clear"]();', ok=False) is not None
    assert D._check_script_delete_guard('sheet["deleteRow"](2);', ok=False) is not None
    assert D._check_script_delete_guard('sheet["deleteRow"](2);', ok=True) is None
    assert D._check_script_deny_guard('sheet.getRange("A2").setValue("Session ID"); // DriveApp.getFiles()') is None
    assert D._check_script_delete_guard('sheet.getRange("A2").setValue("foo.clear()"); // sheet.deleteRow(1)', ok=False) is None

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    pre_s = _sample_sheet("データ")
    monkeypatch.setattr(runner, "_call", lambda st, method, url, params=None, json=None: {"replies": []} if method == "POST" else pre_s)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS_GRD", "name": "ガード検証", "kind": "sheet", "sheet": "データ"}

    # 動的文字列結合による角括弧 clear も実行時コアガードで遮断して None（本物GAS送り）になること
    runner.ok = False
    res_dyn = runner._try_script(st, tgt, {"shelf": "script", "code": 'var m = "cl" + "ear"; sheet.getRange("A2")[m]();'})
    assert res_dyn is None

    # ドライランで動的 clear を通したあと ok=False で commit_token 確定すると承認要求で止まること
    res_dry = runner._try_script(st, tgt, {"shelf": "script", "code": 'var m = "cl" + "ear"; sheet.getRange("A2")[m]();'}, dry_run=True)
    assert res_dry and res_dry["ok"] is True and res_dry["commit_token"]
    res_commit_ng = runner._try_script(st, tgt, {"shelf": "script", "commit_token": res_dry["commit_token"]})
    assert res_commit_ng and res_commit_ng["ok"] is False and res_commit_ng.get("safety_lock") is True

    # コメントや文字列リテラル内に Session / .clear() を含む無害なコードは誤爆せずターボ成功すること
    res_safe = runner._try_script(
        st, tgt,
        {"shelf": "script", "code": 'sheet.getRange("A2").setValue("Session / foo.clear()"); // UrlFetchApp.fetch("http://example.com")'},
    )
    assert res_safe and res_safe["ok"] is True and res_safe["script_fast"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase1_6_freeze_across_merged_cells_detected_before_post():
    """setFrozenRows / setFrozenColumns が結合セルを跨ぐ場合は事前検知して安全フォールバックすること"""
    pre = _sample_sheet()
    pre["sheets"][0]["merges"] = [{"startRowIndex": 0, "endRowIndex": 2, "startColumnIndex": 0, "endColumnIndex": 2}]
    # 1行だけ固定（A1:B2 結合の途中を跨ぐ）→ フォールバック
    out_ng_r = D.run_script_core({
        "src": 'function __ws_script__() { SpreadsheetApp.getActiveSheet().setFrozenRows(1); }',
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre,
    })
    assert out_ng_r["kind"] == "fallback" and "結合を跨ぐ" in out_ng_r["reason"]

    # 1列だけ固定（A1:B2 結合の途中を跨ぐ）→ フォールバック
    out_ng_c = D.run_script_core({
        "src": 'function __ws_script__() { SpreadsheetApp.getActiveSheet().setFrozenColumns(1); }',
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre,
    })
    assert out_ng_c["kind"] == "fallback" and "結合を跨ぐ" in out_ng_c["reason"]

    # 結合全体を包む 2 行固定および 0 行（固定解除）は成功すること
    out_ok = D.run_script_core({
        "src": 'function __ws_script__() { var sh = SpreadsheetApp.getActiveSheet(); sh.setFrozenRows(2); sh.setFrozenRows(0); }',
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre,
    })
    assert out_ok["kind"] == "done" and len(out_ok["requests"]) == 2


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase1_7_commit_token_detects_newly_introduced_formula_errors(tmp_path, monkeypatch):
    """commit_token 確定パスでも書き込み後に新しく発生した数式エラー（#DIV/0! 等）を検知して notes に返すこと"""
    import copy
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    pre_s = _sample_sheet("データ")
    after_s = copy.deepcopy(pre_s)
    after_s["sheets"][0]["data"][0]["rowData"][1]["values"][1] = {
        "userEnteredValue": {"formulaValue": "=1/0"},
        "effectiveValue": {"errorValue": {"type": "DIVIDE_BY_ZERO"}},
        "formattedValue": "#DIV/0!",
    }

    def fake_call(st, method, url, params=None, json=None):
        if method == "POST":
            return {"replies": [], "updatedSpreadsheet": after_s}
        return pre_s

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS_CMT_ERR", "name": "確定エラー検知検証", "kind": "sheet", "sheet": "データ"}

    dry = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("B2").setFormula("=1/0");'}, dry_run=True)
    assert dry and dry["ok"] is True and dry["commit_token"]
    committed = runner._try_script(st, tgt, {"shelf": "script", "commit_token": dry["commit_token"]})
    assert committed and committed["ok"] is True and committed["committed"] is True
    assert any("新しいエラー:" in n and "B2" in n for n in committed["notes"]), f"notes={committed['notes']}"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase2_1_spill_array_formula_lastrow_and_write_protection():
    """スピル配列数式の展開先セル（effectiveValueのみ存在）を非空として扱い、appendRow破壊や直書きを防ぐこと"""
    pre_spill = _sample_sheet()
    pre_spill["sheets"][0]["data"][0]["rowData"] = [
        {"values": [{"userEnteredValue": {"stringValue": "連番"}, "effectiveValue": {"stringValue": "連番"}, "formattedValue": "連番"}]},
        {"values": [{"userEnteredValue": {"formulaValue": "=SEQUENCE(4,1)"}, "effectiveValue": {"numberValue": 1}, "formattedValue": "1"}]},
        {"values": [{"effectiveValue": {"numberValue": 2}, "formattedValue": "2"}]},
        {"values": [{"effectiveValue": {"numberValue": 3}, "formattedValue": "3"}]},
        {"values": [{"effectiveValue": {"numberValue": 4}, "formattedValue": "4"}]},
    ]
    out_ok = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  var lr = sh.getLastRow();\n'
            '  var blank = sh.getRange("A3").isBlank();\n'
            '  sh.appendRow(["追記行"]);\n'
            '  return lr + "|" + blank;\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre_spill,
    })
    assert out_ok["kind"] == "done"
    assert out_ok["retText"] == "5|false"
    assert out_ok["changed"] == ["A6"]

    # スピル展開先セル（A3）への直接 setValue は安全フォールバックすること
    out_ng = D.run_script_core({
        "src": 'function __ws_script__() { SpreadsheetApp.getActiveSheet().getRange("A3").setValue("壊す"); }',
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre_spill,
    })
    assert out_ng["kind"] == "fallback" and out_ng["code"] == "FORMULA_RECALC"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase2_2_merged_range_setvalue_writes_only_topleft():
    """結合範囲への setValue / setFormula が左上セルのみに書き込み、裏セルを汚染しないこと"""
    out = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("D1:F1").merge().setValue("請求書");\n'
            '  return JSON.stringify(sh.getRange("D1:F1").getValues());\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(),
    })
    assert out["kind"] == "done"
    assert out["retText"] == '[["請求書","",""]]'
    uc = out["requests"][1]["updateCells"]["range"]
    assert (uc["startColumnIndex"], uc["endColumnIndex"]) == (3, 4)

    # 結合の非左上セルへの直接値書き込みは安全フォールバックすること
    out_ng = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("D1:F1").merge();\n'
            '  sh.getRange("D1:F1").setValues([["表", "裏", ""]]);\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(),
    })
    assert out_ng["kind"] == "fallback"


def test_phase2_3_direct_try_do_partial_write_never_falls_back_to_double_exec(monkeypatch):
    """通常の DirectRunner.try_do でも1段階目POST成功後の2段階目失敗時に None（二重実行）を返さずロールバック停止すること"""
    class DummyMgr:
        _look_memo = None
        _diag_pref = None
        _light_full = None
        _light_seen = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ", "table": None}

    runner = D.DirectRunner(DummyMgr())
    pre_s = _sample_sheet("データ")
    posts = []

    def fake_call(st, method, url, params=None, json=None):
        if method == "GET":
            return pre_s
        posts.append((url, json))
        if "/values:batchUpdate" in url:
            raise ConnectionError("network drop on values:batchUpdate")
        return {"replies": []}

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS_TRYDO", "name": "通常棚テスト", "kind": "sheet", "sheet": "データ"}
    # 書式変更（req の batchUpdate: 成功）＋ 値書き込み（vals の values:batchUpdate: 失敗）を同時実行
    ops = [
        {"shelf": "format", "range": "A1", "bg": "#ffff00"},
        {"shelf": "write", "cells": {"B2": 555}},
    ]
    res = runner.try_do(st, tgt, ops)
    assert res is not None, "1発目POST成功後に None を返して本物GASで二重実行してはいけません"
    assert res["ok"] is False and res.get("partial_write") is True and res.get("rolled_back") is True


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase2_4_cross_sheet_struct_touched_and_shrunk_sheet_range_clip(tmp_path, monkeypatch):
    """別シートへの構造変更が touched に記録され、行削除後の縮小シートで範囲外 responseRanges にならないこと"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ", "sheets": ["データ", "集計"]}

    runner = D.DirectRunner(DummyMgr())
    runner.ok = True
    monkeypatch.setattr(runner, "_call", lambda st, m, u, params=None, json=None: {"replies": [], "updatedSpreadsheet": _sample_multi_sheet()} if m == "POST" else _sample_multi_sheet())
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS1", "name": "テストブック", "kind": "sheet", "sheet": "データ"}

    # 1) 別シート「集計」への行挿入が台帳の touched / ranges に記録されること
    res1 = runner._try_script(st, tgt, {"shelf": "script", "code": 'ss.getSheetByName("集計").insertRowBefore(1);'})
    assert res1 and res1["ok"] is True
    led1 = st["direct_ledger"][-1]
    assert ("集計", 0, 0, 0, 0) in led1["touched"]
    assert "'集計'!A1:Z60" in led1["ranges"]

    # 2) A20 を触った後に 16〜20 行目を削除して 15 行シートに縮んでも responseRanges に A20 が残らないこと
    seen_resp_ranges = []

    def fake_call_shrink(st, m, u, params=None, json=None):
        if m == "POST":
            r_rngs = (json or {}).get("responseRanges") or []
            seen_resp_ranges.extend(r_rngs)
            for rg in r_rngs:
                if "20" in rg:
                    raise D.DirectError(f"HTTP 400: Range ({rg}) exceeds grid limits. Max rows: 15")
            return {"replies": [], "updatedSpreadsheet": _sample_sheet("データ")}
        return _sample_sheet("データ")

    monkeypatch.setattr(runner, "_call", fake_call_shrink)
    res2 = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("A20").setValue("tmp"); sheet.deleteRows(16, 5);'})
    assert res2 and res2["ok"] is True
    assert all("20" not in rg for rg in seen_resp_ranges)


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase2_5_formula_referencing_date_cells_uses_serial_numbers(monkeypatch):
    """数式内で日付書式セルを参照した際、Dateオブジェクトではなくシリアル値で演算され #VALUE! にならないこと"""
    _pin_node_tz_tokyo(monkeypatch)
    pre_dt = _sample_sheet()
    pre_dt["sheets"][0]["data"][0]["rowData"] = [
        {"values": [
            {"userEnteredValue": {"numberValue": 46360}, "effectiveValue": {"numberValue": 46360}, "formattedValue": "2026/12/04", "userEnteredFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy/mm/dd"}}, "effectiveFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy/mm/dd"}}},
            {"userEnteredValue": {"numberValue": 46365}, "effectiveValue": {"numberValue": 46365}, "formattedValue": "2026/12/09", "userEnteredFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy/mm/dd"}}, "effectiveFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy/mm/dd"}}},
        ]},
        {"values": [
            {"userEnteredValue": {"formulaValue": "=B1-A1"}, "effectiveValue": {"numberValue": 5}, "formattedValue": "5"},
            {"userEnteredValue": {"formulaValue": "=COUNT(A1:B1)"}, "effectiveValue": {"numberValue": 2}, "formattedValue": "2"},
            {"userEnteredValue": {"numberValue": 0}, "effectiveValue": {"numberValue": 0}, "formattedValue": "0"},
        ]},
    ]
    out = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("C2").setValue(1);\n'
            '  var d = sh.getRange("A1").getValue();\n'
            '  return [sh.getRange("A2").getValue(), sh.getRange("B2").getValue(), d.getFullYear()].join("|");\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre_dt,
    })
    assert out["kind"] == "done"
    assert out["retText"] == "5|2|2026"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase2_6_formula_decimal_round_left_assoc_pow_and_omitted_arg():
    """数式エンジン: 10進丸め（ROUNDUP/ROUND）・べき乗の左結合（2^3^2=64）・省略引数（VLOOKUP末尾カンマ）"""
    pre = _sample_sheet()
    pre["sheets"][0]["data"][0]["rowData"].append({"values": [
        {"userEnteredValue": {"formulaValue": "=ROUNDUP(0.14, 2)"}, "effectiveValue": {"numberValue": 0.14}, "formattedValue": "0.14"},
        {"userEnteredValue": {"formulaValue": "=ROUND(1.005, 2)"}, "effectiveValue": {"numberValue": 1.01}, "formattedValue": "1.01"},
        {"userEnteredValue": {"formulaValue": "=ROUND(12500, -3)"}, "effectiveValue": {"numberValue": 13000}, "formattedValue": "13000"},
        {"userEnteredValue": {"formulaValue": "=2^3^2"}, "effectiveValue": {"numberValue": 64}, "formattedValue": "64"},
        {"userEnteredValue": {"formulaValue": '=VLOOKUP("A", A2:B3, 2, )'}, "effectiveValue": {"numberValue": 100}, "formattedValue": "100"},
    ]})
    out = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("F1").setValue(1);\n'
            '  return [sh.getRange("A4").getValue(), sh.getRange("B4").getValue(), sh.getRange("C4").getValue(), sh.getRange("D4").getValue(), sh.getRange("E4").getValue()].join("|");\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre,
    })
    assert out["kind"] == "done"
    assert out["retText"] == "0.14|1.01|13000|64|100"


def test_phase2_7_multiple_template_literals_do_not_bypass_static_guards():
    """複数の ${...} テンプレートリテラルで挟んでも禁止語・削除ガードがバイパスされないこと"""
    code_attack = 'var a = `${1}`; DriveApp.getFiles(); sheet.deleteSheet(sheet); var b = `end`;'
    assert D._check_script_deny_guard(code_attack) == "DriveApp"
    assert D._check_script_delete_guard(code_attack, ok=False) == ".deleteSheet("

    # テンプレート補間式内部の攻撃も検知すること
    assert D._check_script_deny_guard('var s = `val=${UrlFetchApp.fetch("https://example.com")}`;') == "UrlFetchApp"
    assert D._check_script_delete_guard('var s = `val=${sheet["clear"]()}`;', ok=False) == ".clear("

    # ネストしたオブジェクト補間と無害なテンプレート文字列では誤爆しないこと
    code_benign = 'var o = `${({k: "Session"}).k}`; var msg = `DriveApp / foo.clear()`;'
    assert D._check_script_deny_guard(code_benign) is None
    assert D._check_script_delete_guard(code_benign, ok=False) is None


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase2_8_browser_sheet_dims_separation_and_undo_target_guard():
    """ブラウザ側: sheetDimsMap の rows/maxRows 分離と、別ブック targetId の Undo 誤発火防止"""
    import json as _json
    import re as _re
    import subprocess as _sp

    html = (HERE / "combo_sidebar_template.html").read_text(encoding="utf-8")
    scripts = _re.findall(r"<script>([\s\S]*?)</script>", html)
    node_driver = r"""
const vm = require('vm');
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const mkEl = () => ({ value:'', textContent:'', innerHTML:'', checked:false, disabled:false, style:{}, dataset:{},
  classList:{add(){},remove(){},toggle(){},contains(){return false;}}, addEventListener(){}, querySelector(){return null;},
  querySelectorAll(){return [];}, appendChild(){}, focus(){}, select(){}, scrollTop:0, scrollHeight:0, getAttribute(){return '';}, setAttribute(){} });
const elsMap = {};
let postCalls = 0;
const sandbox = {
  console, setTimeout, clearTimeout, performance: { now: () => 10 },
  Worker: function(){}, Blob: function(){}, URL: { createObjectURL: () => 'blob:x' },
  fetch: () => { postCalls++; return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) }); },
  TextEncoder,
  document: { getElementById: (id) => (elsMap[id] || (elsMap[id] = mkEl())), querySelector: () => mkEl(), querySelectorAll: () => [], createElement: () => mkEl(), createDocumentFragment: () => ({ appendChild(){} }), addEventListener(){} },
  window: { addEventListener(){} }, localStorage: { getItem(){ return null; }, setItem(){} }
};
sandbox.globalThis = sandbox;
for (const sc of input.scripts) vm.runInNewContext(sc, sandbox);
const dt = sandbox.__comboDirectTest;
dt.state.oauthToken = 'tok';
dt.state.target = { id: 'BOOK_A', kind: 'sheet', name: 'A', sheet: 'S1' };
const m1 = 'function useDataRange(){ return SpreadsheetApp.getActiveSheet().getDataRange().getValues().length; }';
const m2 = 'function writeAfterLast(){ SpreadsheetApp.getActiveSheet().getRange("A1501").setValue("末尾追記"); }';
dt.state.quick.myStamp = 'S1';
dt.state.quick.codeCache = { stamp: 'S1', map: { useDataRange: m1, writeAfterLast: m2 }, src: m1 + '\n' + m2 };
dt.els.chkBackup.checked = false;

// 1) maxRows=1000, maxCols=35 だが実データ rows=0 の空シートで getDataRange マクロが「大きいシート」で弾かれないこと
dt.applyServerState({ target: dt.state.target, sheets: ['S1'], sheetInfos: [{ name: 'S1', sheetId: 0, rows: 0, cols: 0, maxRows: 1000, maxCols: 35 }] }, true, 'S1');
let workerPosted1 = null;
sandbox.Worker = class { postMessage(j){ workerPosted1 = j; } terminate(){} };
const okEmpty = dt.tryRunMyMacroInBrowser({ src: 'my', name: 'useDataRange' }, 'S1', () => {});
dt.state.busy = false;

// 2) rows=1500, cols=25 (37,500 > 30,000), maxRows=2000 の大表で A1501 への書き込みが lastRow(1500) に切り詰められないこと
dt.applyServerState({ target: dt.state.target, sheets: ['S1'], sheetInfos: [{ name: 'S1', sheetId: 0, rows: 1500, cols: 25, maxRows: 2000, maxCols: 30 }] }, true, 'S1');
let workerPosted2 = null;
sandbox.Worker = class { postMessage(j){ workerPosted2 = j; } terminate(){} };
const okLarge = dt.tryRunMyMacroInBrowser({ src: 'my', name: 'writeAfterLast' }, 'S1', () => {});
dt.state.busy = false;

// 3) BOOK_A の Undo がスタックにある状態で target が BOOK_B になっていた場合、誤 POST せず破棄すること
dt.state.directUndoStack = [{ targetId: 'BOOK_A', sheet: 'S1', what: 'test', requests: [{ repeatCell: {} }] }];
dt.state.target = { id: 'BOOK_B', kind: 'sheet', name: 'B', sheet: 'S1' };
const postBeforeUndo = postCalls;
const undoHandled = dt.tryDirectUndo(() => {});
const postAfterUndo = postCalls;
console.log(JSON.stringify({
  okEmpty,
  emptyPartial: workerPosted1 ? workerPosted1.partialRange : 'NONE',
  okLarge,
  largePartial: workerPosted2 ? workerPosted2.partialRange : 'NONE',
  dimsStored: dt.state.sheetDimsMap['S1'],
  undoHandled,
  undoPosts: postAfterUndo - postBeforeUndo,
  undoRemaining: dt.state.directUndoStack.length
}));
process.exit(0);
"""
    p = _sp.run(
        [shutil.which("node"), "-e", node_driver],
        input=_json.dumps({"scripts": scripts}, ensure_ascii=False).encode("utf-8"),
        capture_output=True, timeout=15,
    )
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")
    res = _json.loads(p.stdout.decode("utf-8"))
    assert res["okEmpty"] is True and res["emptyPartial"] == ""
    assert res["okLarge"] is True and res["largePartial"].endswith("1501"), f"partialRange={res['largePartial']}"
    assert res["dimsStored"]["maxRows"] == 2000 and res["dimsStored"]["rows"] == 1500
    assert res["undoHandled"] is False and res["undoPosts"] == 0 and res["undoRemaining"] == 0


def test_phase3_1_dry_run_never_writes_on_non_script_or_new_or_local_ops(monkeypatch):
    """dry_run=True は既存シートへの単一 script 以外（format棚・new:・local_ops）で絶対に本番書き込みしないこと"""
    import gas_workspace as W

    mgr = W.WorkspaceManager()
    posts = []
    gas_posts = []
    saved = []
    pre_s = _sample_sheet("データ")
    st_init = {
        "target": {"id": "SS_DRY_SAFE", "name": "本番ブック", "kind": "sheet", "sheet": "データ"},
        "direct_token": {"token": "tok", "until": 9999999999},
        "table_cache": {"id": "SS_DRY_SAFE", "sheet": "データ", "sheets": ["データ"]},
        "backup": True,
    }
    monkeypatch.setattr(mgr, "_load", lambda: dict(st_init, target=dict(st_init["target"]), direct_token=dict(st_init["direct_token"])))
    monkeypatch.setattr(mgr, "_save", lambda s: saved.append(s))
    monkeypatch.setattr(mgr, "_switch_sheet", lambda t, s: None)
    monkeypatch.setattr(mgr, "_post", lambda body: gas_posts.append(body) or {"ok": True})
    monkeypatch.setattr(D.DirectRunner, "_call", lambda self, st, method, url, **kw: (posts.append(url) or {"replies": []}) if method == "POST" else pre_s)

    out_fmt = mgr.do(ops=[{"shelf": "format", "range": "A1", "bg": "#ffff00"}], dry_run=True)
    assert "止めました" in out_fmt and len(posts) == 0 and len(gas_posts) == 0

    out_new = mgr.do(ops=[{"shelf": "script", "code": 'sheet.getRange("A1").setValue(1);'}], target="new:テスト", dry_run=True)
    assert "止めました" in out_new and len(posts) == 0 and len(gas_posts) == 0

    out_loc = mgr.do(ops=[{"shelf": "backup", "on": False}], dry_run=True)
    assert "止めました" in out_loc and all(s.get("backup") is True for s in saved) and len(gas_posts) == 0


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase3_2_browser_preview_syncs_live_selection_and_rejects_steps_macro():
    """ブラウザ側「試し見」ボタン: 手順マクロは案内して止め、コード型マイマクロは chkSync ON 時にライブ選択同期すること"""
    import json as _json
    import re as _re
    import subprocess as _sp

    html = (HERE / "combo_sidebar_template.html").read_text(encoding="utf-8")
    scripts = _re.findall(r"<script>([\s\S]*?)</script>", html)
    node_driver = r"""
const vm = require('vm');
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const listeners = {};
const mkEl = (id) => ({ id, value:'', textContent:'', innerHTML:'', checked:false, disabled:false, style:{}, dataset:{},
  classList:{add(){},remove(){},toggle(){},contains(){return false;}},
  addEventListener(ev, fn){ (listeners[id] = listeners[id] || {})[ev] = fn; },
  querySelector(){return null;}, querySelectorAll(){return [];}, appendChild(){}, focus(){}, select(){}, scrollTop:0, scrollHeight:0, getAttribute(){return '';}, setAttribute(){} });
const elsMap = {};
let workerStarts = 0;
let lastJob = null;
const msgHandlers = [];
const winObj = {
  addEventListener(ev, fn){ if (ev === 'message') msgHandlers.push(fn); },
  removeEventListener(ev, fn){ const i = msgHandlers.indexOf(fn); if (i >= 0) msgHandlers.splice(i, 1); },
  top: { postMessage(msg){ if (msg && msg.type === 'GAS_COMBO_GET_SEL') { msgHandlers.slice().forEach(fn => fn({ data: { type: 'GAS_COMBO_GET_SEL_DONE', ok: true, range: 'C5:D6', sheet: 'S1' } })); } } }
};
const sandbox = {
  console, setTimeout, clearTimeout, performance: { now: () => 10 },
  Worker: class { postMessage(j){ workerStarts++; lastJob = j; } terminate(){} },
  Blob: function(){}, URL: { createObjectURL: () => 'blob:x' },
  fetch: () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) }),
  TextEncoder,
  document: { getElementById: (id) => (elsMap[id] || (elsMap[id] = mkEl(id))), querySelector: () => mkEl('q'), querySelectorAll: () => [], createElement: () => mkEl('c'), createDocumentFragment: () => ({ appendChild(){} }), addEventListener(){} },
  window: winObj, localStorage: { getItem(){ return null; }, setItem(){} }
};
sandbox.globalThis = sandbox;
for (const sc of input.scripts) vm.runInNewContext(sc, sandbox);
const dt = sandbox.__comboDirectTest;
dt.state.oauthToken = 'tok';
dt.state.target = { id: 'SS_PV', kind: 'sheet', name: 'B', sheet: 'S1' };
dt.state.curSheet = 'S1';
dt.state.selection = 'A1';
dt.state.quick.myStamp = 'ST1';
dt.state.quick.codeCache = { stamp: 'ST1', map: { mCode: 'function mCode(){}' }, src: 'function mCode(){}' };
dt.els.chkBackup.checked = false;
dt.els.chkSync.checked = true;

// 1) 手順型マイマクロで「試し見」→ Worker を起こさず案内を出すこと
dt.state.quick.items = [{ src: 'my', name: 'stepMacro', steps: ['見出しを黄色に'] }, { src: 'my', name: 'mCode' }];
dt.state.quick.sel = 0;
listeners.btnQuickPreview.click();
const noteSteps = dt.els.quickNote.textContent;
const startsAfterSteps = workerStarts;

// 2) コード型マイマクロで「試し見」→ ライブ選択同期(C5:D6)後に Worker へ渡されること
dt.state.quick.sel = 1;
listeners.btnQuickPreview.click();
console.log(JSON.stringify({ noteSteps, startsAfterSteps, startsAfterCode: workerStarts, jobSelection: lastJob ? lastJob.selection : '' }));
process.exit(0);
"""
    p = _sp.run(
        [shutil.which("node"), "-e", node_driver],
        input=_json.dumps({"scripts": scripts}, ensure_ascii=False).encode("utf-8"),
        capture_output=True, timeout=15,
    )
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")
    res = _json.loads(p.stdout.decode("utf-8"))
    assert "コード型" in res["noteSteps"] and res["startsAfterSteps"] == 0
    assert res["startsAfterCode"] == 1 and res["jobSelection"] == "C5:D6"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase3_3_hyperformula_export_loads_unloaded_preknown_sheets():
    """HyperFormula 委譲時、未ロードの先読み済み別シートも exportLoadedSheets に含まれて #REF! にならないこと"""
    import json as _json
    import subprocess as _sp

    pre_m = _sample_multi_sheet()
    pre_m["sheets"][0]["data"][0]["rowData"].append({"values": [
        {"userEnteredValue": {"formulaValue": '=SUMIFS(集計!B1:B1, 集計!A1:A1, "合計先")'}, "effectiveValue": {"numberValue": 0}, "formattedValue": "0"}
    ]})
    node_code = r"""
const { createCore } = require('./gas_turbo_core.js');
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
let seenSheets = [];
const out = createCore().run(input.job, {
  http: () => { throw new Error('no http'); },
  evalFormula: (req) => {
    seenSheets = Object.keys(req.sheets).sort();
    return req.sheets['集計'] ? { ok: true, value: 777 } : { ok: true, value: '#REF!' };
  }
});
console.log(JSON.stringify({ kind: out.kind, ret: out.retText, seenSheets }));
"""
    p = _sp.run(
        [shutil.which("node"), "-e", node_code],
        input=_json.dumps({
            "job": {
                "src": 'function __ws_script__() { var sh = SpreadsheetApp.getActiveSheet(); sh.getRange("B2").setValue(50); return sh.getRange("A4").getValue(); }',
                "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre_m,
            }
        }, ensure_ascii=False).encode("utf-8"),
        capture_output=True, timeout=15, cwd=HERE,
    )
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")
    res = _json.loads(p.stdout.decode("utf-8"))
    assert res["kind"] == "done" and res["ret"] == "777" and res["seenSheets"] == ["データ", "集計"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase3_4_japanese_gannen_date_string_falls_back_safely():
    """和暦の「元年」（令和元年5月1日 / 平成元年1月8日）は文字列誤書き込みせず本物GASへフォールバックすること"""
    for txt in ("令和元年5月1日", "平成元年1月8日"):
        out = D.run_script_core({
            "src": f'function __ws_script__() {{ SpreadsheetApp.getActiveSheet().getRange("A2").setValue("{txt}"); }}',
            "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(),
        })
        assert out["kind"] == "fallback", f"{txt} が文字列として素通りしました"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase3_5_dry_run_struct_only_display_and_multisheet_prefetch_skip(monkeypatch):
    """構造変更のみのドライラン表示に dimChanges と変更内容が出ること・複数シート時は単一先読みをスキップすること"""
    import gas_workspace as W

    out = D.run_script_core({
        "src": 'function __ws_script__() { var sh = SpreadsheetApp.getActiveSheet(); sh.insertRowsBefore(2, 3); sh.setColumnWidth(1, 180); }',
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": _sample_sheet(), "dryRun": True,
    })
    mgr = W.WorkspaceManager()
    txt = mgr.format_do({
        "ok": True, "dry_run": True, "dry_run_ms": 12.3,
        "target": {"name": "テスト", "sheet": "データ"},
        "preview": out["preview"], "changed": out["changed"], "diff_cells": [], "notes": [],
    })
    assert "構造/属性 4 件" in txt and "2行目に3行挿入" in txt and "A列の幅" in txt

    # 複数シート参照スクリプトでは _start_script_pre が単一シート先読みを発射しないこと
    prefetch_calls = []
    monkeypatch.setattr(mgr, "_load", lambda: {"target": {"id": "SS1", "kind": "sheet", "sheet": "データ"}})
    monkeypatch.setattr(D, "prefetch_script_pre", lambda *a, **kw: prefetch_calls.append((a, kw)) or {})
    mgr._start_script_pre([{"shelf": "script", "code": 'var dst = ss.getSheetByName("集計"); dst.getRange("A1").setValue(1);'}])
    assert len(prefetch_calls) == 0


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase3_6_sheet_getrange_cross_sheet_and_get_selection():
    """Sheet.getRange('集計!A1') と getSelection() がフォールバックせずに動作すること"""
    out = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var ss = SpreadsheetApp.getActive();\n'
            '  var sh = ss.getActiveSheet();\n'
            '  var cross = sh.getRange("集計!A1").getValue();\n'
            '  var s1 = ss.getSelection().getActiveRange().getA1Notation();\n'
            '  var s2 = SpreadsheetApp.getSelection().getCurrentCell().getA1Notation();\n'
            '  var s3 = sh.getSelection().getActiveSheet().getName();\n'
            '  return [cross, s1, s2, s3].join("|");\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "B2:C3", "pre": _sample_multi_sheet(),
    })
    assert out["kind"] == "done"
    assert out["retText"] == "合計先|B2:C3|B2|データ"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase4_1_worker_structured_clone_and_comment_guard():
    """Worker.postMessage 相当の structuredClone が通り、コメント内 async 等で誤フォールバックしないこと"""
    import subprocess
    js = r"""
const { comboMacroRunnerCore } = require("./gas_turbo_core.js");
const core = comboMacroRunnerCore();
const out = core.run({
  src: '// async Function() eval()\nfunction m() { var s = "async await"; var sh = SpreadsheetApp.getActiveSheet(); sh.getRange("A1").setFontColor("#ff0000"); return "赤に変更しました"; }',
  name: "m", ssId: "S1", sheetName: "Sheet1",
  pre: { properties: { title: "T" }, sheets: [{ properties: { sheetId: 0, title: "Sheet1", gridProperties: { rowCount: 10, columnCount: 5 } }, data: [{ startRow: 0, startColumn: 0, rowData: [{ values: [{ userEnteredValue: { stringValue: "タイトル" } }] }] }] }] }
});
if (out.kind !== "done") throw new Error("expected done: " + out.reason);
if (Object.keys(out.requests).includes("push")) throw new Error("requests has own push");
structuredClone(out);
console.log("OK:" + out.retText);
"""
    p = subprocess.run(["node", "-e", js], cwd=str(HERE), capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0, p.stderr
    assert "OK:赤に変更しました" in p.stdout


def test_phase4_2_regex_literal_strip_and_guards():
    """正規表現リテラル内の //・'・/* でコメント/文字列除去や削除・禁止ガードが破られないこと"""
    c1 = r'var re = /https:\/\//; sheet.deleteSheet(sheet);'
    assert D._check_script_delete_guard(c1) is not None
    c2 = """var re = /'/; sheet.deleteSheet(sheet); var q = "'";"""
    assert D._check_script_delete_guard(c2) is not None
    c3 = r'var re = /a\/\*b/; sheet.getRange("A1").setValue("Session");'
    no_comm, bare = D._strip_script_comments_and_strings(c3)
    assert 'sheet.getRange("A1").setValue("Session")' in no_comm
    assert 'sheet.getRange("").setValue("")' in bare


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase4_3_shift_errors_and_fp_detection(tmp_path, monkeypatch):
    """行挿入・行削除でシフトした先の新規数式エラー検知と指紋による手修正検知が働くこと"""
    monkeypatch.setattr(D, "TURBO_LOG_FILE", tmp_path / ".ws_turbo_fallbacks.tsv")

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ", "sheets": ["データ"]}

    def mk_pre():
        return _sample_sheet("データ")

    post_ins = mk_pre()
    post_ins["sheets"][0]["properties"]["gridProperties"]["rowCount"] = 21
    post_ins["sheets"][0]["data"][0]["rowData"].insert(0, {"values": []})
    post_ins["sheets"][0]["data"][0]["rowData"][2]["values"][1] = {
        "userEnteredValue": {"formulaValue": "=1/0"},
        "effectiveValue": {"errorValue": {"type": "DIVIDE_BY_ZERO", "message": "div0"}},
        "formattedValue": "#DIV/0!",
    }
    runner = D.DirectRunner(DummyMgr())
    runner._call = lambda st, method, url, params=None, json=None: mk_pre() if method == "GET" else {"replies": [], "updatedSpreadsheet": post_ins}
    st = {"direct_token": {"token": "tok"}}
    res = runner._try_script(st, {"id": "SS1", "kind": "sheet", "sheet": "データ"}, {
        "shelf": "script", "code": 'sheet.getRange("B2").setFormula("=1/0");\nsheet.insertRowBefore(1);',
    })
    assert res and res["ok"] is True
    assert any("新しいエラー" in n and "B3" in n for n in res["notes"])

    fp_before = st["direct_ledger"][-1]["fp"]
    post_edited = mk_pre()
    post_edited["sheets"][0]["properties"]["gridProperties"]["rowCount"] = 21
    post_edited["sheets"][0]["data"][0]["rowData"].insert(0, {"values": []})
    post_edited["sheets"][0]["data"][0]["rowData"][2]["values"][1] = {"userEnteredValue": {"numberValue": 999}}
    assert runner._fp(D.Snapshot(post_edited), st["direct_ledger"][-1]["touched"]) != fp_before


def test_phase4_4_try_do_partial_write_ledger_backup(monkeypatch):
    """try_do の書き込み途中失敗＋ロールバック失敗時に direct_ledger へ D番号が記録されること"""
    class DummyMgr:
        _light_seen = None
        _light_full = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ"}

    runner = D.DirectRunner(DummyMgr())
    calls = {"n": 0}

    def fake_call(st, method, url, params=None, json=None):
        if method == "GET":
            return _sample_sheet("データ")
        calls["n"] += 1
        if calls["n"] == 1:
            return {"updatedCells": 1}
        raise ConnectionError("net down")

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {"direct_token": {"token": "tok"}}
    tgt = {"id": "SS1", "kind": "sheet", "sheet": "データ"}
    res = runner.try_do(st, tgt, [
        {"shelf": "format", "range": "A1", "bg": "#ffff00"},
        {"shelf": "write", "cells": {"B2": 999}},
    ])
    assert res and res["ok"] is False and res["partial_write"] is True and res["rolled_back"] is False
    assert str(res.get("backup", "")).startswith("D")
    assert len(st.get("direct_ledger") or []) == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase4_5_formulas_and_hf_error_fallback():
    """COUNT/SUMIF/MOD/INDEX/COUNTIF の互換修正と HyperFormula の #NAME? フォールバック"""
    import subprocess
    pre = _sample_sheet("データ")
    pre["sheets"][0]["data"][0]["rowData"] = [
        {"values": [
            {"userEnteredValue": {"numberValue": 1}, "effectiveValue": {"numberValue": 1}, "formattedValue": "1"},
            {"userEnteredValue": {"formulaValue": "=1/0"}, "effectiveValue": {"errorValue": {"type": "DIVIDE_BY_ZERO"}}, "formattedValue": "#DIV/0!"},
            {"userEnteredValue": {"numberValue": 2}, "effectiveValue": {"numberValue": 2}, "formattedValue": "2"},
            {"userEnteredValue": {"numberValue": 10}, "effectiveValue": {"numberValue": 10}, "formattedValue": "10"},
            {"userEnteredValue": {"numberValue": 20}, "effectiveValue": {"numberValue": 20}, "formattedValue": "20"},
            {"userEnteredValue": {"numberValue": 30}, "effectiveValue": {"numberValue": 30}, "formattedValue": "30"},
        ]},
        {"values": [
            {"userEnteredValue": {"numberValue": 0.5}, "effectiveValue": {"numberValue": 0.5}, "formattedValue": "0.5"},
            {"userEnteredValue": {"numberValue": 10}, "effectiveValue": {"numberValue": 10}, "formattedValue": "10"},
            {"userEnteredValue": {"numberValue": 20}, "effectiveValue": {"numberValue": 20}, "formattedValue": "20"},
        ]},
    ]
    out = D.run_script_core({
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  var r1 = sh.getRange("A3").setFormula("=COUNT(A1:C1)").getValue();\n'
            '  var r2 = sh.getRange("B3").setFormula("=SUMIF(D1:F1, \\">0\\", A1:C1)").getValue();\n'
            '  var r3 = sh.getRange("C3").setFormula("=MOD(0.3, 0.1)").getValue();\n'
            '  var r4 = sh.getRange("D3").setFormula("=INDEX(A2:C2, 2)").getValue();\n'
            '  var r5 = sh.getRange("E3").setFormula("=COUNTIF(A2:C2, \\">.5\\")").getValue();\n'
            '  var r6 = sh.getRange("F3").setFormula("=COUNTIF(A2:C2, \\"010\\")").getValue();\n'
            '  return [r1, r2, r3, r4, r5, r6].join("|");\n'
            '}\n'
        ),
        "name": "__ws_script__", "ssId": "S1", "sheetName": "データ", "pre": pre,
    })
    assert out["kind"] == "done"
    assert out["retText"] == "2|#DIV/0!|0|10|2|1"

    out_idx0 = D.run_script_core({
        "src": 'function __ws_script__() { var sh = SpreadsheetApp.getActiveSheet(); return sh.getRange("A3").setFormula("=INDEX(A1:C2, 0, 2)").getValue(); }',
        "name": "__ws_script__", "ssId": "S1", "sheetName": "データ", "pre": pre,
    })
    assert out_idx0["kind"] == "fallback"

    # HyperFormula が #NAME? を返す場合は ok:false でフォールバックすること
    hf_js = r"""
const fs = require("fs");
const src = fs.readFileSync("gas_turbo_runner.js", "utf8");
const m = src.match(/function createOptionalFormulaEval[\s\S]*?\n\}/);
const fn = new Function(m[0] + "; return createOptionalFormulaEval;")();
const ev = fn({
  buildFromSheets: () => ({
    getSheetId: () => 0,
    getCellValue: () => ({ type: "NAME", value: "#NAME?" }),
    destroy: () => {}
  })
});
const r = ev({ sheets: { S1: [["=QUERY()"]] }, sheet: "S1", row: 0, col: 0 });
if (r.ok !== false) throw new Error("expected ok:false, got " + JSON.stringify(r));
console.log("HF_OK");
"""
    p = subprocess.run(["node", "-e", hf_js], cwd=str(HERE), capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0 and "HF_OK" in p.stdout, p.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_phase4_6_text_format_runs_and_cell_parity():
    """textFormatRuns の sort/delete ガード、insertRowBefore書式、書式後@変換、空白付TRUE、結合部分消去、partial _bounds"""
    pre_runs = _sample_sheet("データ")
    pre_runs["sheets"][0]["data"][0]["rowData"].pop()  # 数式行を除く
    pre_runs["sheets"][0]["data"][0]["rowData"][1]["values"][0]["textFormatRuns"] = [{"startIndex": 0, "format": {"bold": True}}]

    for body in ('sh.getRange("A1:B2").sort({column: 1, ascending: true});', 'sh.deleteRow(2);', 'sh.deleteColumn(1);'):
        out_r = D.run_script_core({
            "src": f'function __ws_script__() {{ var sh = SpreadsheetApp.getActiveSheet(); {body} }}',
            "name": "__ws_script__", "ssId": "S1", "sheetName": "データ", "guardDelete": False, "pre": pre_runs,
        })
        assert out_r["kind"] == "fallback"

    # setNumberFormat("0.00") 直後の setNumberFormat("@") は古い formattedValue を使わずフォールバックすること
    out_nf = D.run_script_core({
        "src": 'function __ws_script__() { var sh = SpreadsheetApp.getActiveSheet(); var r = sh.getRange("B2"); r.setNumberFormat("0.00"); r.setNumberFormat("@"); return r.getValue(); }',
        "name": "__ws_script__", "ssId": "S1", "sheetName": "データ", "pre": _sample_sheet("データ"),
    })
    assert out_nf["kind"] == "fallback"

    # " TRUE " が boolValue: true になること
    out_bool = D.run_script_core({
        "src": 'function __ws_script__() { var sh = SpreadsheetApp.getActiveSheet(); sh.getRange("A2").setValue(" TRUE "); }',
        "name": "__ws_script__", "ssId": "S1", "sheetName": "データ", "pre": _sample_sheet("データ"),
    })
    assert out_bool["kind"] == "done"
    assert out_bool["requests"][0]["updateCells"]["rows"][0]["values"][0]["userEnteredValue"] == {"boolValue": True}

    # 結合範囲 D1:F1 の非左上 E1 への clearContent() がフォールバックすること
    pre_mg = _sample_sheet("データ")
    pre_mg["sheets"][0]["merges"] = [{"sheetId": 101, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 3, "endColumnIndex": 6}]
    out_mg = D.run_script_core({
        "src": 'function __ws_script__() { var sh = SpreadsheetApp.getActiveSheet(); sh.getRange("E1").clearContent(); }',
        "name": "__ws_script__", "ssId": "S1", "sheetName": "データ", "guardDelete": False, "pre": pre_mg,
    })
    assert out_mg["kind"] == "fallback"

    # _prime_before で partial_range の _bounds が正しく保存されること
    import threading
    import gas_workspace as W
    mgr = W.WorkspaceManager()
    saved = {}
    st_fake = {"target": {"id": "SS_LG", "kind": "sheet", "sheet": "大表"}}
    mgr._load = lambda: dict(st_fake)
    mgr._save = lambda s: saved.update(s)
    th = threading.Thread(target=lambda: None)
    th.start()
    th.join()
    mgr._script_pre = {
        "sid": "SS_LG", "sheet": "大表", "partial_range": "A200:B205", "th": th,
        "json": {"sheets": [{"properties": {"sheetId": 1, "title": "大表"}, "data": [{"startRow": 199, "startColumn": 0, "rowData": [{"values": [{"userEnteredValue": {"stringValue": "項目"}, "formattedValue": "項目"}]}]}]}]},
    }
    mgr._prime_before()
    assert saved["last_sheet_values"]["SS_LG:大表"]["_bounds"] == "200,1,205,2"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_text_finder_find_and_replace():
    """TextFinder（findAll/findNext/replaceAllWith/正規表現/大文字小文字/数式保護）がターボ上で動くこと"""
    pre = _sample_sheet()
    pre["sheets"][0]["data"][0]["rowData"].append({
        "values": [
            {"userEnteredValue": {"stringValue": "Alpha-01"}, "effectiveValue": {"stringValue": "Alpha-01"}, "formattedValue": "Alpha-01"},
            {"userEnteredValue": {"stringValue": "alpha-02"}, "effectiveValue": {"stringValue": "alpha-02"}, "formattedValue": "alpha-02"},
        ]
    })
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  var found = sh.getRange("A1:B4").createTextFinder("alpha").findAll();\n'
            '  var exact = sh.createTextFinder("Alpha-01").matchCase(true).matchEntireCell(true).findNext();\n'
            '  var n = sh.getRange("A4:B4").createTextFinder("alpha-\\\\d+").useRegularExpression(true).replaceAllWith("OK");\n'
            '  return found.length + "|" + (exact ? exact.getA1Notation() : "") + "|" + n + "|" + sh.getRange("A4").getValue();\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre,
    }
    out = D.run_script_core(job)
    assert out["kind"] == "done"
    assert out["retText"] == "2|A4|2|OK"
    assert len(out["requests"]) >= 2
    assert len(out["undo"]) >= 2

    # 数式セルに対する非 matchFormulaText 置換は安全にフォールバックすること
    job_fml = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  return sh.getRange("B3").createTextFinder("100").replaceAllWith("200");\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre,
    }
    out_fml = D.run_script_core(job_fml)
    assert out_fml["kind"] == "fallback"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_copy_to_values_format_and_normal():
    """Range.copyTo（値のみ・書式のみ・通常コピー・1x1展開）がターボ上で動き、数式通常コピーは安全にフォールバックすること"""
    pre = _sample_sheet()
    pre["sheets"][0]["data"][0]["rowData"][1]["values"][0]["userEnteredFormat"] = {
        "backgroundColorStyle": {"rgbColor": {"red": 1, "green": 1, "blue": 0}}
    }
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("A2:B2").copyTo(sh.getRange("D2"));\n'
            '  sh.getRange("B3").copyTo(sh.getRange("E3"), { contentsOnly: true });\n'
            '  return sh.getRange("D2").getValue() + "|" + sh.getRange("E2").getValue() + "|" + sh.getRange("E3").getValue() + "|" + sh.getRange("D2").getBackground();\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre,
    }
    out = D.run_script_core(job)
    assert out["kind"] == "done"
    assert out["retText"] == "A|100|100|#ffff00"

    # 数式セルの通常 copyTo（相対参照シフトが必要）は安全側でフォールバック
    job_fml = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("B3").copyTo(sh.getRange("D3"));\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre,
    }
    assert D.run_script_core(job_fml)["kind"] == "fallback"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_struct_ops_with_non_overlapping_merges_and_filter():
    """結合セル・フィルタと交差しない位置の行挿入/削除はターボ完走し、交差する位置は安全にフォールバックすること"""
    pre = _sample_sheet()
    # 1〜2行目に縦結合（A1:A2）、1〜3行目に基本フィルタを設定
    pre["sheets"][0]["merges"] = [
        {"sheetId": 101, "startRowIndex": 0, "endRowIndex": 2, "startColumnIndex": 0, "endColumnIndex": 1}
    ]
    pre["sheets"][0]["basicFilter"] = {
        "range": {"sheetId": 101, "startRowIndex": 0, "endRowIndex": 3, "startColumnIndex": 0, "endColumnIndex": 2}
    }
    # フィルタ・結合の下（4行目）への行挿入は完走すること
    job_ok = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.insertRowAfter(4);\n'
            '  return sh.getMaxRows();\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre,
    }
    out_ok = D.run_script_core(job_ok)
    assert out_ok["kind"] == "done"
    assert out_ok["retText"] == "21"

    # 結合を分断する位置（2行目への挿入）は安全側でフォールバックすること
    job_ng = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.insertRowBefore(2);\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre,
    }
    assert D.run_script_core(job_ng)["kind"] == "fallback"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_append_row_auto_expands_grid():
    """行・列が上限に達したシートで appendRow が appendDimension を自動発行して完走すること"""
    pre = _sample_sheet()
    pre["sheets"][0]["properties"]["gridProperties"]["rowCount"] = 3
    pre["sheets"][0]["properties"]["gridProperties"]["columnCount"] = 2
    job = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.appendRow(["新規", 999, "追加列"]);\n'
            '  return sh.getMaxRows() + "x" + sh.getMaxColumns() + ":" + sh.getRange("C4").getValue();\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre,
    }
    out = D.run_script_core(job)
    assert out["kind"] == "done"
    assert out["retText"] == "4x3:追加列"
    assert any("appendDimension" in r for r in out["requests"])
    assert any("deleteDimension" in u for u in out["undo"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_warm_worker_repeated_calls():
    """常駐 Node.js ワーカーが複数ジョブで再利用され、終了後も自動再起動して動作すること"""
    job = {
        "src": 'function __ws_script__() { return SpreadsheetApp.getActiveSheet().getRange("B2").getValue(); }',
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": _sample_sheet(),
    }
    out1 = D.run_script_core(job)
    pid1 = D._TURBO_WORKER["proc"].pid if D._TURBO_WORKER.get("proc") else None
    out2 = D.run_script_core(job)
    pid2 = D._TURBO_WORKER["proc"].pid if D._TURBO_WORKER.get("proc") else None
    assert out1["kind"] == "done" and out1["retText"] == "100"
    assert out2["kind"] == "done" and out2["retText"] == "100"
    assert pid1 is not None and pid1 == pid2
    D.close_turbo_worker()
    assert D._TURBO_WORKER.get("proc") is None
    out3 = D.run_script_core(job)
    assert out3["kind"] == "done" and out3["retText"] == "100"


def test_direct_shelves_dry_run_preview_and_freeze_merge_guard(tmp_path, monkeypatch):
    """DIRECT_SHELVES の dry_run が書込ゼロでプレビューを返し、freeze の結合跨ぎが事前 Skip されること"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {"sheet": "データ", "sheets": ["データ"]}

    runner = D.DirectRunner(DummyMgr())
    runner.dry_run = True
    pre = _sample_sheet()
    pre["sheets"][0]["merges"] = [
        {"sheetId": 101, "startRowIndex": 0, "endRowIndex": 2, "startColumnIndex": 0, "endColumnIndex": 1}
    ]
    calls = []

    def fake_call(st, method, url, params=None, json=None):
        calls.append(method)
        return pre

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {}
    tgt = {"id": "SS_DRY_DIR", "name": "テストブック", "kind": "sheet", "sheet": "データ"}

    # write 棚のドライランは POST せずに差分プレビューを返すこと
    res = runner.try_do(st, tgt, [{"shelf": "write", "cells": {"B2": 500}}])
    assert res is not None and res["ok"] is True and res["dry_run"] is True and res["direct"] is True
    assert "POST" not in calls
    assert res["preview"]["valueCells"] == 1
    assert any("B2: 100 → 500" in d for d in res["diff_cells"])

    # freeze 棚で結合を跨ぐ行固定（1行固定で A1:A2 を分断）は HTTP 400 を叩かず Skip（None）すること
    runner.dry_run = False
    calls.clear()
    res_frz = runner.try_do(st, tgt, [{"shelf": "freeze", "rows": 1}])
    assert res_frz is None
    assert "POST" not in calls


def test_docs_turbo_look_replace_append_dryrun_and_undo(tmp_path, monkeypatch):
    """Google Docs API v1 直接化（look / doc.replace / doc.append / dry_run / 指紋付き undo）が安全に動くこと"""
    log_file = tmp_path / ".ws_turbo_fallbacks.tsv"
    monkeypatch.setattr(D, "TURBO_LOG_FILE", log_file)

    class DummyMgr:
        _script_pre = None

        def _cached_table(self, st, tgt):
            return {}

    doc_state = {
        "documentId": "DOC_1",
        "title": "議事録テスト",
        "body": {
            "content": [
                {"startIndex": 0, "endIndex": 1, "sectionBreak": {}},
                {
                    "startIndex": 1,
                    "endIndex": 8,
                    "paragraph": {
                        "paragraphStyle": {"namedStyleType": "HEADING_1"},
                        "elements": [{"startIndex": 1, "endIndex": 8, "textRun": {"content": "定例会議メモ\n"}}],
                    },
                },
                {
                    "startIndex": 8,
                    "endIndex": 27,
                    "paragraph": {
                        "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                        "elements": [{"startIndex": 8, "endIndex": 27, "textRun": {"content": "担当は山田と山田（総務）です。\n"}}],
                    },
                },
            ]
        },
    }
    posts = []

    runner = D.DirectRunner(DummyMgr())

    def fake_call(st, method, url, params=None, json=None):
        if method == "GET":
            assert url == D.DOCS + "DOC_1"
            return doc_state
        posts.append((url, json))
        return {"replies": []}

    monkeypatch.setattr(runner, "_call", fake_call)
    st = {}
    tgt = {"id": "DOC_1", "name": "議事録テスト", "kind": "doc"}

    # 1. Docs API 直接 look（見出し・段落数・アウトラインが actLook_ 互換で返ること）
    lk = runner.look(st, tgt)
    assert lk and lk["ok"] is True and lk["direct"] is True
    assert lk["paragraphs"] == 2
    assert lk["headings"] == [{"no": 0, "level": 1, "text": "定例会議メモ"}]
    assert lk["outline"][0].startswith("0: P 定例会議メモ")

    # 2. doc.replace ドライラン（既置換の「山田（総務）」を飛ばして1か所のみ検出し、POST しないこと）
    runner.dry_run = True
    r_dry = runner.try_do(st, tgt, [{"shelf": "doc.replace", "find": "山田", "with": "山田（総務）"}])
    assert r_dry and r_dry["ok"] is True and r_dry["dry_run"] is True and r_dry["direct"] is True
    assert len(posts) == 0
    assert "1 か所" in r_dry["changed"][0]

    # 3. doc.replace 本番適用 → batchUpdate + direct_ledger(kind="doc") + 指紋付き undo
    runner.dry_run = False
    r_rep = runner.try_do(st, tgt, [{"shelf": "doc.replace", "find": "山田", "with": "山田（総務）"}])
    assert r_rep and r_rep["ok"] is True and r_rep["backup"] == "D1"
    assert len(posts) == 1 and posts[0][0] == D.DOCS + "DOC_1:batchUpdate"
    item = runner.latest(st, "DOC_1")
    assert item and item["kind"] == "doc" and len(item["undo"]) == 2

    # 4. 手直しなしなら undo 成功、手直しがあれば ok=False で安全停止
    u_ok = runner.undo(st, item, ok=False)
    assert u_ok["ok"] is True and item["undone"] is True
    assert len(posts) == 2

    # 5. doc.append（プレーン追記は直接実行、見出し付き Markdown は安全に None でエンジン送り）
    posts.clear()
    r_app = runner.try_do(st, tgt, [{"shelf": "doc.append", "markdown": "次回は12/10です。"}])
    assert r_app and r_app["ok"] is True and len(posts) == 1
    assert posts[0][1]["requests"][0]["insertText"]["text"] == "\n次回は12/10です。"

    posts.clear()
    r_md = runner.try_do(st, tgt, [{"shelf": "doc.append", "markdown": "## 新しい見出し\n- 項目1"}])
    assert r_md is None and len(posts) == 0


@pytest.mark.skipif(shutil.which("node") is None, reason="node が未導入")
def test_turbo_98_boost_formula_shift_same_val_merge_grid_expand_and_sort():
    """98.8%ブースト: 行挿入後の数式シフト・同値結合・getRange上限自動拡張・行内数式/横結合ソートが完走すること"""
    # 1. 行挿入後の数式シフト＆再評価（struct_shifted 解消）
    job_shift = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.insertRowBefore(2);\n'
            '  sh.getRange("B2").setValue(50);\n'
            '  return sh.getRange("B4").getFormula() + "|" + sh.getRange("B4").getValue();\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": _sample_sheet(),
    }
    out_sh = D.run_script_core(job_shift)
    assert out_sh["kind"] == "done"
    assert out_sh["retText"] == "=SUM(B3:B3)|100"

    # 2. 同値セルの結合（2段見出し等: データ消失ゼロで完走＋Undo に復元付き）
    pre_mv = _sample_sheet()
    pre_mv["sheets"][0]["data"][0]["rowData"][0]["values"] = [
        {"userEnteredValue": {"stringValue": "上期"}, "effectiveValue": {"stringValue": "上期"}, "formattedValue": "上期"},
        {"userEnteredValue": {"stringValue": "上期"}, "effectiveValue": {"stringValue": "上期"}, "formattedValue": "上期"},
    ]
    job_mv = {
        "src": 'function __ws_script__() { SpreadsheetApp.getActiveSheet().getRange("A1:B1").merge(); return "ok"; }',
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre_mv,
    }
    out_mv = D.run_script_core(job_mv)
    assert out_mv["kind"] == "done"
    assert len(out_mv["requests"]) == len(out_mv["undoByReq"]) == 2
    assert "updateCells" in out_mv["requests"][0] and "mergeCells" in out_mv["requests"][1]
    assert "unmergeCells" in out_mv["undo"][0] and "updateCells" in out_mv["undo"][1]

    # 3. getRange のグリッド上限自動拡張（appendDimension 自動前置）
    pre_gr = _sample_sheet()
    pre_gr["sheets"][0]["properties"]["gridProperties"]["rowCount"] = 10
    job_gr = {
        "src": 'function __ws_script__() { var sh=SpreadsheetApp.getActiveSheet(); sh.getRange("A15").setValue("拡張済"); return sh.getMaxRows() + ":" + sh.getRange("A15").getValue(); }',
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre_gr,
    }
    out_gr = D.run_script_core(job_gr)
    assert out_gr["kind"] == "done" and out_gr["retText"] == "15:拡張済"
    assert any("appendDimension" in r for r in out_gr["requests"])

    # 4. 行内相対数式＆横結合を含む範囲の並べ替え
    pre_sr = _sample_sheet()
    pre_sr["sheets"][0]["data"][0]["rowData"] = [
        {"values": [
            {"userEnteredValue": {"stringValue": "名"}, "effectiveValue": {"stringValue": "名"}},
            {"userEnteredValue": {"stringValue": "値"}, "effectiveValue": {"stringValue": "値"}},
            {"userEnteredValue": {"stringValue": "倍"}, "effectiveValue": {"stringValue": "倍"}},
        ]},
        {"values": [
            {"userEnteredValue": {"stringValue": "B"}, "effectiveValue": {"stringValue": "B"}},
            {"userEnteredValue": {"numberValue": 30}, "effectiveValue": {"numberValue": 30}},
            {"userEnteredValue": {"formulaValue": "=B2*2"}, "effectiveValue": {"numberValue": 60}},
        ]},
        {"values": [
            {"userEnteredValue": {"stringValue": "A"}, "effectiveValue": {"stringValue": "A"}},
            {"userEnteredValue": {"numberValue": 10}, "effectiveValue": {"numberValue": 10}},
            {"userEnteredValue": {"formulaValue": "=B3*2"}, "effectiveValue": {"numberValue": 20}},
        ]},
    ]
    pre_sr["sheets"][0]["merges"] = [
        {"sheetId": 101, "startRowIndex": 1, "endRowIndex": 2, "startColumnIndex": 3, "endColumnIndex": 5}
    ]
    job_sr = {
        "src": (
            'function __ws_script__() {\n'
            '  var sh = SpreadsheetApp.getActiveSheet();\n'
            '  sh.getRange("A2:E3").sort(2);\n'
            '  return sh.getRange("A2").getValue() + "|" + sh.getRange("C2").getFormula() + "|" + sh.getRange("C2").getValue();\n'
            '}\n'
        ),
        "name": "__ws_script__",
        "ssId": "SS1",
        "sheetName": "データ",
        "selection": "",
        "pre": pre_sr,
    }
    out_sr = D.run_script_core(job_sr)
    assert out_sr["kind"] == "done"
    assert out_sr["retText"] == "A|=B2*2|20"
    assert len(out_sr["requests"]) == len(out_sr["undoByReq"]) == 3
    assert "unmergeCells" in out_sr["requests"][0] and "sortRange" in out_sr["requests"][1] and "mergeCells" in out_sr["requests"][2]

    # 5. 自シート名明示の数式（データ!B2）があるシートでの行挿入はシフトずれ防止のため安全にフォールバックすること
    pre_self = _sample_sheet()
    pre_self["sheets"][0]["data"][0]["rowData"][2]["values"][1]["userEnteredValue"]["formulaValue"] = "=SUM(データ!B2:B2)"
    out_self = D.run_script_core({
        "src": 'function __ws_script__() { var sh=SpreadsheetApp.getActiveSheet(); sh.insertRowBefore(2); return sh.getRange("B4").getFormula(); }',
        "name": "__ws_script__", "ssId": "SS1", "sheetName": "データ", "selection": "", "pre": pre_self,
    })
    assert out_self["kind"] == "fallback" and out_self["code"] == "FORMULA_RECALC"



















