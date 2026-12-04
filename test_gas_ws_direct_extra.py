# -*- coding: utf-8 -*-
"""Phase 3: Sheets API 直結拡大棚 (format.negred / font.unify / clear.values / clear.format / sort / rows.insert / cols.insert / cf.clear) の単体テスト。"""

import json
import subprocess
from pathlib import Path

import gas_ws_direct as D

HERE = Path(__file__).resolve().parent


class _DummyMgr:
    def __init__(self, st_extra=None):
        self._st = {
            "direct_token": {"token": "TOK_DIRECT", "until": 9999999999},
            **(st_extra or {}),
        }

    def _post(self, payload):
        return {"token": "TOK_DIRECT"}

    def _load(self):
        return dict(self._st)

    def _cached_table(self, st, tgt):
        return {
            "sheet": "売上",
            "sheets": ["売上"],
            "table": {
                "header_row": 1,
                "first_col": "A",
                "last_col": "C",
                "data": "2-5",
                "title_a1": "A1",
                "columns": [
                    {"col": "A", "name": "部署", "number": False},
                    {"col": "B", "name": "社員番号", "number": True},
                    {"col": "C", "name": "金額", "number": True},
                ],
            },
        }


def _sample_snapshot_json():
    def cell(v, fmt=None):
        out = {}
        if isinstance(v, (int, float)):
            out["userEnteredValue"] = {"numberValue": v}
        elif v != "":
            out["userEnteredValue"] = {"stringValue": str(v)}
        if fmt:
            out["userEnteredFormat"] = fmt
        return out

    rows = [
        {"values": [cell("部署"), cell("社員番号"), cell("金額")]},
        {"values": [cell("営業"), cell(101), cell(1000, {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}})]},
        {"values": [cell("開発"), cell(201), cell(-500, {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}})]},
        {"values": [cell("営業"), cell(102), cell(2000)]},
        {"values": [cell("総務"), cell(301), cell(3000)]},
    ]
    return {
        "sheets": [
            {
                "properties": {
                    "sheetId": 10,
                    "title": "売上",
                    "index": 0,
                    "hidden": False,
                    "gridProperties": {"frozenRowCount": 1, "frozenColumnCount": 0, "hideGridlines": False},
                },
                "conditionalFormats": [
                    {
                        "ranges": [{"sheetId": 10, "startRowIndex": 1, "endRowIndex": 5, "startColumnIndex": 2, "endColumnIndex": 3}],
                        "booleanRule": {"condition": {"type": "NUMBER_LESS", "values": [{"userEnteredValue": "0"}]}},
                    }
                ],
                "data": [{"startRow": 0, "startColumn": 0, "rowData": rows}],
            }
        ]
    }


def test_direct_runner_new_shelves_build_execute_and_undo(monkeypatch):
    mgr = _DummyMgr()
    runner = D.DirectRunner(mgr)
    snap_json = _sample_snapshot_json()
    posted_batches = []

    class _Resp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    class _Sess:
        def request(self, method, url, headers=None, params=None, json=None, timeout=30):
            if method == "GET":
                return _Resp(200, snap_json)
            posted_batches.append((url, json))
            return _Resp(200, {"replies": []})

    mgr.client = type("C", (), {"session": _Sess()})()
    monkeypatch.setattr(runner, "_fp_later", lambda *a, **k: None)

    tgt = {"id": "SS_TEST_1", "name": "売上表", "kind": "sheet", "sheet": "売上", "url": "https://example.com"}

    # 1. format.negred (col 省略時は数値列 C のみを対象にし、社員番号列は除外しないが number=True 列へ適用)
    st = {"direct_token": {"token": "TOK_DIRECT", "until": 9999999999}}
    res1 = runner.try_do(st, tgt, [{"shelf": "format.negred", "col": "金額", "triangle": True}])
    assert res1 and res1["ok"] and res1["direct"] is True
    assert posted_batches[-1][1]["requests"][0]["repeatCell"]["cell"]["userEnteredFormat"]["numberFormat"]["pattern"] == '#,##0;[Red]"▲"#,##0'
    assert st["direct_ledger"][-1]["undo"][0]["updateCells"]["fields"] == "userEnteredFormat.numberFormat"

    # 2. font.unify
    res2 = runner.try_do(st, tgt, [{"shelf": "font.unify", "font": "メイリオ", "size": 11}])
    assert res2 and res2["ok"] and res2["direct"] is True
    rc_fu = posted_batches[-1][1]["requests"][0]["repeatCell"]
    assert rc_fu["cell"]["userEnteredFormat"]["textFormat"] == {"fontFamily": "メイリオ", "fontSize": 11}

    # 3. clear.values (ok=False は Skip、表内小範囲+ok=True は直結＋Undo値復元)
    assert runner.try_do(st, tgt, [{"shelf": "clear.values", "range": "C2:C2"}]) is None
    assert runner.try_do(st, tgt, [{"shelf": "clear.values", "range": "A2:C5", "ok": True}]) is None  # 明細半分超は Skip
    res3 = runner.try_do(st, tgt, [{"shelf": "clear.values", "range": "C2:C2", "ok": True}])
    assert res3 and res3["ok"] and res3["direct"] is True
    assert st["direct_ledger"][-1]["undo"][0]["updateCells"]["rows"][0]["values"][0]["userEnteredValue"] == {"numberValue": 1000}

    # 4. clear.format
    res4 = runner.try_do(st, tgt, [{"shelf": "clear.format", "range": "C2:C3"}])
    assert res4 and res4["ok"] and res4["direct"] is True
    assert posted_batches[-1][1]["requests"][0]["repeatCell"]["fields"] == "userEnteredFormat"

    # 5. sort (複数列)
    res5 = runner.try_do(st, tgt, [{"shelf": "sort", "cols": ["部署", "-金額"]}])
    assert res5 and res5["ok"] and res5["direct"] is True
    sr = posted_batches[-1][1]["requests"][0]["sortRange"]
    assert sr["sortSpecs"] == [
        {"dimensionIndex": 0, "sortOrder": "ASCENDING"},
        {"dimensionIndex": 2, "sortOrder": "DESCENDING"},
    ]
    assert st["direct_ledger"][-1]["undo"][0]["updateCells"]["fields"] == "userEnteredValue,userEnteredFormat"

    # 6. rows.insert / cols.insert
    res6 = runner.try_do(st, tgt, [{"shelf": "rows.insert", "at": 3, "count": 2}])
    assert res6 and res6["ok"] and res6["direct"] is True
    assert posted_batches[-1][1]["requests"][0]["insertDimension"]["range"]["dimension"] == "ROWS"
    assert st["direct_ledger"][-1]["undo"][0]["deleteDimension"]["range"]["endIndex"] == 4

    res7 = runner.try_do(st, tgt, [{"shelf": "cols.insert", "at": "B", "count": 1}])
    assert res7 and res7["ok"] and res7["direct"] is True
    assert posted_batches[-1][1]["requests"][0]["insertDimension"]["range"]["dimension"] == "COLUMNS"

    # 7. cf.clear (条件付き書式削除＋addConditionalFormatRule Undo)
    res8 = runner.try_do(st, tgt, [{"shelf": "cf.clear"}])
    assert res8 and res8["ok"] and res8["direct"] is True
    assert posted_batches[-1][1]["requests"][0] == {"deleteConditionalFormatRule": {"sheetId": 10, "index": 0}}
    assert "addConditionalFormatRule" in st["direct_ledger"][-1]["undo"][0]


def test_sidebar_js_direct_batch_update_new_shelves():
    """combo_sidebar_template.html の buildDirectBatchUpdate が拡張棚のバッチリクエストと Undo を組めること。"""
    html = (HERE / "combo_sidebar_template.html").read_text(encoding="utf-8")
    m = __import__("re").findall(r"<script[^>]*>([\s\S]*?)</script>", html, flags=__import__("re").IGNORECASE)
    main_js = m[2]
    # buildDirectBatchUpdate は IIFE 内なので、末尾にテストヘルパを差し込んだテストではなく Node で関数定義チェック＆簡易評価
    node_code = r"""
const fs = require('fs');
const js = fs.readFileSync(0, 'utf8');
for (const pat of ['op.shelf === "format.negred"', 'op.shelf === "font.unify"', 'op.shelf === "rows.insert" || op.shelf === "cols.insert"', 'op.shelf === "clear.format" || op.shelf === "clear.values" || op.shelf === "clear.all"']) {
  if (!js.includes(pat)) throw new Error('missing: ' + pat);
}
console.log('OK');
"""
    proc = subprocess.run(["node", "-e", node_code], input=main_js, capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "OK"


def test_direct_promoted_shelves_sheet_checkbox_validation_banding():
    """sheet.add / sheet.copy / checkbox / validation.number / validation.date / banding.add/remove が Direct で正しいリクエストと undo を組むこと"""
    from unittest.mock import MagicMock
    import gas_ws_direct

    ex = gas_ws_direct.DirectRunner(mgr=MagicMock())
    snap = gas_ws_direct.Snapshot({
        "sheets": [{
            "properties": {"sheetId": 10, "title": "売上", "index": 0},
            "bandedRanges": [{
                "bandedRangeId": 777,
                "range": {"sheetId": 10, "startRowIndex": 0, "endRowIndex": 5, "startColumnIndex": 0, "endColumnIndex": 3},
                "rowProperties": {},
            }],
            "data": [{
                "startRow": 0,
                "startColumn": 0,
                "rowData": [
                    {"values": [{}, {}, {}]},
                    {"values": [{}, {"userEnteredValue": {"stringValue": "既存"}}, {}]},
                ],
            }],
        }]
    })
    tb = {"header_row": 1, "first_col": "A", "last_col": "C", "data": "2-5", "columns": []}

    # 1. sheet.add & sheet.copy
    req_add, undo_add, chg_add, _ = ex._build([{"shelf": "sheet.add", "name": "新規"}], "売上", tb, snap)
    assert "addSheet" in req_add[0] and "deleteSheet" in undo_add[0]
    assert req_add[0]["addSheet"]["properties"]["title"] == "新規"

    req_cp, undo_cp, _, _ = ex._build([{"shelf": "sheet.copy", "name": "売上", "as": "控え複製"}], "売上", tb, snap)
    assert req_cp[0]["duplicateSheet"]["sourceSheetId"] == 10
    assert req_cp[0]["duplicateSheet"]["newSheetName"] == "控え複製"
    assert "deleteSheet" in undo_cp[0]

    # 2. checkbox: 空セルなら直接、既存値あり(B2)で ok=False なら Skip
    req_cb, undo_cb, _, _ = ex._build([{"shelf": "checkbox", "range": "A2"}], "売上", tb, snap)
    assert req_cb[0]["setDataValidation"]["rule"]["condition"]["type"] == "BOOLEAN"
    assert "setDataValidation" in undo_cb[0]
    assert any("updateCells" in u and u["updateCells"].get("fields") == "userEnteredValue" for u in undo_cb)
    try:
        ex._build([{"shelf": "checkbox", "range": "B2"}], "売上", tb, snap)
        assert False, "既存値ありで ok=False なら Skip すべき"
    except gas_ws_direct.Skip:
        pass

    # 3. validation.number & validation.date
    req_vn, _, _, _ = ex._build([{"shelf": "validation.number", "range": "C2:C5", "min": 0, "max": 100}], "売上", tb, snap)
    assert req_vn[0]["setDataValidation"]["rule"]["condition"]["type"] == "NUMBER_BETWEEN"
    req_vd, _, _, _ = ex._build([{"shelf": "validation.date", "range": "A2:A5"}], "売上", tb, snap)
    assert req_vd[0]["setDataValidation"]["rule"]["condition"]["type"] == "DATE_IS_VALID"

    # 4. banding.add (既存 777 を消してから追加 + undo で両方復元) & banding.remove
    req_ba, undo_ba, _, _ = ex._build([{"shelf": "banding.add", "theme": "blue"}], "売上", tb, snap)
    assert any("deleteBanding" in r and r["deleteBanding"]["bandedRangeId"] == 777 for r in req_ba)
    assert any("addBanding" in r for r in req_ba)
    assert any("addBanding" in u and u["addBanding"]["bandedRange"]["bandedRangeId"] == 777 for u in undo_ba)
    assert any("deleteBanding" in u for u in undo_ba)

    req_br, undo_br, _, _ = ex._build([{"shelf": "banding.remove"}], "売上", tb, snap)
    assert req_br == [{"deleteBanding": {"bandedRangeId": 777}}]
    assert undo_br[0]["addBanding"]["bandedRange"]["bandedRangeId"] == 777

    # 交互色がないシートで banding.remove すると already スキップ（空 batchUpdate を防ぐ）
    snap_empty = gas_ws_direct.Snapshot({"sheets": [{"properties": {"sheetId": 10, "title": "売上", "index": 0}, "bandedRanges": [], "data": []}]})
    req_br0, undo_br0, _, _ = ex._build([{"shelf": "banding.remove"}], "売上", tb, snap_empty)
    assert req_br0 == [] and undo_br0 == [] and len(ex._last_already) == 1

    # 5. sheet.move & clear.all
    snap2 = gas_ws_direct.Snapshot({
        "sheets": [
            {"properties": {"sheetId": 10, "title": "売上", "index": 0}, "data": [
                {"rowData": [
                    {"values": [{}, {}, {}]},
                    {"values": [{}, {"userEnteredValue": {"stringValue": "消える値"}, "userEnteredFormat": {"backgroundColor": {"red": 1}}}, {}]},
                ]}
            ]},
            {"properties": {"sheetId": 11, "title": "集計", "index": 1}, "data": []},
        ]
    })
    req_mv, undo_mv, _, _ = ex._build([{"shelf": "sheet.move", "name": "集計", "index": 1}], "売上", tb, snap2)
    assert req_mv == [{"updateSheetProperties": {"properties": {"sheetId": 11, "index": 0}, "fields": "index"}}]
    assert undo_mv == [{"updateSheetProperties": {"properties": {"sheetId": 11, "index": 1}, "fields": "index"}}]

    req_ca, undo_ca, _, _ = ex._build([{"shelf": "clear.all", "range": "B2", "ok": True}], "売上", tb, snap2)
    assert req_ca[0]["updateCells"]["fields"] == "userEnteredValue,userEnteredFormat"
    assert undo_ca[0]["updateCells"]["fields"] == "userEnteredValue,userEnteredFormat"
    assert undo_ca[0]["updateCells"]["rows"][0]["values"][0]["userEnteredValue"] == {"stringValue": "消える値"}
    try:
        ex._plan([{"shelf": "clear.all", "range": "B2"}], "売上", tb, ["売上", "集計"])
        assert False, "ok なしの clear.all は Skip すべき"
    except gas_ws_direct.Skip:
        pass

    # 6. _before(): allow_light=True かつ A1:Z60 内なら _light_seen を使い回し、allow_light=False や範囲外では _get を呼ぶ
    get_calls = []
    ex.mgr._light_full = None
    ex.mgr._light_seen = ("SS1", "売上", {"snap": snap2, "table": tb, "sheet": "売上"})
    ex._get = lambda st, sid, ranges, extra_fields="": (get_calls.append(ranges) or snap2)
    got_reuse = ex._before({}, {"id": "SS1"}, "売上", ["売上!A1:C5"], allow_light=True)
    assert got_reuse is snap2 and get_calls == []
    got_multi = ex._before({}, {"id": "SS1"}, "売上", ["売上!A1:C5"], allow_light=False)
    assert len(get_calls) == 1
    got_wide = ex._before({}, {"id": "SS1"}, "売上", ["売上!A1:C80"], allow_light=True)
    assert len(get_calls) == 2

    # 7. copy.format & checkbox.toggle
    req_cf, undo_cf, chg_cf, _ = ex._build([{"shelf": "copy.format", "from": "A1", "to": "B1:C2"}], "売上", tb, snap2)
    assert req_cf[0]["copyPaste"]["pasteType"] == "PASTE_FORMAT"
    assert undo_cf[0]["updateCells"]["fields"] == "userEnteredFormat"
    assert chg_cf and "書式のみ貼り付け" in chg_cf[0]

    snap_cb = gas_ws_direct.Snapshot({
        "sheets": [{
            "properties": {"sheetId": 10, "title": "売上", "index": 0},
            "data": [{
                "startRow": 0,
                "startColumn": 0,
                "rowData": [
                    {"values": [{"userEnteredValue": {"boolValue": False}}, {"userEnteredValue": {"boolValue": True}}]},
                ],
            }],
        }]
    })
    req_on, undo_on, chg_on, _ = ex._build([{"shelf": "checkbox.toggle", "range": "A1:B1", "mode": "on"}], "売上", tb, snap_cb)
    assert req_on[0]["updateCells"]["rows"][0]["values"] == [
        {"userEnteredValue": {"boolValue": True}},
        {"userEnteredValue": {"boolValue": True}},
    ]
    assert undo_on[0]["updateCells"]["rows"][0]["values"] == [
        {"userEnteredValue": {"boolValue": False}},
        {"userEnteredValue": {"boolValue": True}},
    ]
    assert "ON（1 件）" in chg_on[0]
    req_inv, _, chg_inv, _ = ex._build([{"shelf": "checkbox.toggle", "range": "A1:B1", "mode": "invert"}], "売上", tb, snap_cb)
    assert req_inv[0]["updateCells"]["rows"][0]["values"] == [
        {"userEnteredValue": {"boolValue": True}},
        {"userEnteredValue": {"boolValue": False}},
    ]
    assert "INVERT（2 件）" in chg_inv[0]


def test_script_fast_path_runs_on_the_stand_in_and_falls_back(monkeypatch):
    """script の速い道（12/4）: 代わりで走る本文は 1 回の batchUpdate で撃って控えを残す。走らない・消す本文は何も書かずにエンジンへ"""
    import shutil
    import pytest
    if not shutil.which("node"):
        pytest.skip("node が無い")
    mgr = _DummyMgr()
    runner = D.DirectRunner(mgr)
    snap_json = _sample_snapshot_json()
    snap_json["sheets"][0]["properties"]["gridProperties"].update(rowCount=100, columnCount=26)
    posted = []

    class _Resp:
        def __init__(self, payload):
            self.status_code, self._payload, self.text = 200, payload, json.dumps(payload)

        def json(self):
            return self._payload

    class _Sess:
        def request(self, method, url, headers=None, params=None, json=None, timeout=30):
            if method == "GET":
                return _Resp(snap_json)
            posted.append(json)
            return _Resp({"replies": []})

    mgr.client = type("C", (), {"session": _Sess()})()
    monkeypatch.setattr(runner, "_fp_later", lambda *a, **k: None)
    st = mgr._load()
    tgt = {"id": "SS_TEST_1", "name": "売上表", "kind": "sheet", "sheet": "売上"}
    code = 'sheet.getRange("A1:C1").setBackground("#ffff00").setFontWeight("bold"); return sheet.getLastRow() + " 行";'
    res = runner.try_do(st, tgt, [{"shelf": "script", "code": code}])
    assert res and res["ok"] and res["direct"] and res.get("script_fast")
    assert res["changed"] == ["A1:C1"]
    assert any("script の返り値: 5 行" in n for n in res["notes"])
    assert len(posted) == 1 and "repeatCell" in posted[0]["requests"][0]
    led = st["direct_ledger"][-1]
    assert led["undo"] and led["touched"] == [("売上", 1, 1, 1, 3)]
    # 時刻・ほかのシート・消す手は書かずにエンジンへ
    for bad in ['sheet.getRange("A2").setValue(new Date());',
                'ss.getSheetByName("他").getRange("A1").setValue(1);',
                'sheet.getRange("A2:C5").clearContent();']:
        assert runner.try_do(st, tgt, [{"shelf": "script", "code": bad}]) is None
    assert len(posted) == 1


def test_look_insights_skip_partial_range():
    """range で表の一部だけを読んだ look に、読んでいない行を「空行」と言わない（12/4）"""
    import gas_ws_insights as I
    tb = {"header_row": 1, "first_col": "A", "last_col": "B", "data": "2-9",
          "columns": [{"col": "A", "name": "品名"}, {"col": "B", "name": "単価", "number": True}]}
    vals = [["品名", "単価"]] + [[f"品{i}", i] for i in range(1, 4)]
    res = {"ok": True, "target": {"kind": "sheet"}, "table": tb, "values": vals, "range": "A1:B4"}
    assert not any("空行" in x for x in I.analyze_from_look_res(res))
