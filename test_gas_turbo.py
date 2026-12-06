# -*- coding: utf-8 -*-
"""GASターボ・エンジン（Step 1: 純JS正本コア切り出し＋構造化フォールバックログ＆集計）のテスト"""

import shutil
from pathlib import Path

import pytest

import gas_ws_direct as D

HERE = Path(__file__).resolve().parent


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
    ('sheet.getRange("A1").createTextFinder("x");', "UNSUPPORTED_METHOD", "Range.createTextFinder"),
    ('try { sheet.getRange("A1").createTextFinder("x"); } catch (e) {}', "UNSUPPORTED_METHOD", "Range.createTextFinder"),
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
    assert runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("A1").createTextFinder("x");'}) is None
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

    r_unsup = runner._try_script(st, tgt, {"shelf": "script", "code": 'sheet.getRange("A1").createTextFinder("x");'}, dry_run=True)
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
def test_turbo_step4_date_read_write_roundtrip():
    """Step 4: Asia/Tokyo の日付シリアル値読み取りと new Date(y,m,d) 書き込みが往復一致すること"""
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
def test_turbo_step4_date_edge_cases():
    """Step 4 日付境界テスト: 1899/12/30 基準・うるう年・時刻(12:00 / 23:59:59)・TZ 不一致フォールバック"""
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
    assert 'id="turboProgressBar"' in html and 'id="btnTurboCancel"' in html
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
    # 1. 行挿入直後に既存数式セルの getFormula() を呼んだ場合は自動シフトズレを防ぐため FORMULA_RECALC で安全フォールバックすること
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
    assert out_f["kind"] == "fallback" and out_f["code"] == "FORMULA_RECALC"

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












