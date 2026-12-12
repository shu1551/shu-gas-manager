"""表を指すだけで、A4 の印刷クイック（紙の形のまま開く印刷画面）を付ける（gas print-page）。

シートの印刷機能に頼らず、HtmlService のダイアログに紙を描いて window.print() で刷る。
スプレッドシートの URL なら専用のスクリプトを新しく結び付ける（今あるコードには触らない）。
スクリプトのプロジェクトを指せば、そこへ 2 ファイル足す。
"""
import json
import re
from pathlib import Path

USAGE = (
    "使い方: print-page <スプレッドシートのURL | プロジェクト> [--sheet シート名] [--landscape] [--title 題]\n"
    "  シートの 1 行目を見出しにして、A4 に入る分ずつ改ページする印刷クイックを付けます。"
)
MARK = "// gas print-page が作ったファイル（撃ち直すと上書きされます）"
HTML_MARK = "<!-- gas print-page が作ったファイル（撃ち直すと上書きされます） -->"
GS_NAME = "印刷メニュー"
HTML_NAME = "印刷画面"
RECORD = Path(__file__).with_name(".print_pages.json")

_GS = """__MARK__
function 印刷画面_メニュー() {
  SpreadsheetApp.getUi().createMenu('印刷').addItem('印刷クイックを開く', '印刷画面_開く').addToUi();
}
__ONOPEN__
function 印刷画面_開く() {
  var html = HtmlService.createHtmlOutputFromFile('印刷画面').setWidth(1100).setHeight(700);
  SpreadsheetApp.getUi().showModalDialog(html, '印刷クイック');
}

function 印刷画面_データ() {
  var name = __SHEET__;
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sheet = name ? ss.getSheetByName(name) : ss.getActiveSheet();
  if (!sheet) throw new Error('シート「' + name + '」がありません');
  return { title: __TITLE__, rows: sheet.getDataRange().getDisplayValues() };
}
"""

_HTML = """<!DOCTYPE html>
__MARK__
<html>
<head>
<meta charset="utf-8">
<style>
  @page { size: A4 __ORIENT__; margin: 0; }
  body { margin: 0; background: #888; font-family: sans-serif; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  #bar { position: sticky; top: 0; padding: 8px 12px; background: #fff; border-bottom: 1px solid #ccc; }
  #bar button { font-size: 14px; padding: 6px 16px; border: 0; border-radius: 4px; background: #1a73e8; color: #fff; cursor: pointer; }
  .page { width: __W__mm; height: __H__mm; padding: 12mm; margin: 10px auto; background: #fff; box-sizing: border-box; overflow: hidden; }
  h1 { margin: 0 0 4mm; font-size: 14pt; }
  table { width: 100%; border-collapse: collapse; font-size: 10pt; }
  td { border: .3mm solid #000; padding: 1mm 2mm; height: 6mm; white-space: pre-wrap; overflow-wrap: break-word; }
  tr:first-child td { background: #d9d9d9; font-weight: bold; }
  @media print {
    body { background: #fff; }
    #bar { display: none; }
    .page { margin: 0; break-after: page; }
    .page:last-child { break-after: auto; }
  }
</style>
</head>
<body>
<div id="bar"><button onclick="window.print()">印刷・PDF</button> <span id="msg">読み込んでいます…</span></div>
<div id="pages"></div>
<script>
  function addRow(table, cells) {
    var tr = table.insertRow();
    cells.forEach(function (v) {
      var td = tr.insertCell();
      td.textContent = v;
      // 短い言葉は折らない。数字は右寄せ
      if (v.length <= 12 && v.indexOf('\\n') < 0) td.style.whiteSpace = 'nowrap';
      if (table.rows.length > 1 && /^[¥￥]?-?[0-9][0-9,.]*[%円]?$/.test(v)) td.style.textAlign = 'right';
    });
    return tr;
  }

  // 1 行ずつ置いて、紙からはみ出したら次の紙へ。見出しは毎ページに付ける
  function draw(data) {
    var head = data.rows[0];
    var body = data.rows.slice(1);
    var page, table, bottom;
    function newPage() {
      page = document.createElement('div');
      page.className = 'page';
      if (data.title) {
        var h = document.createElement('h1');
        h.textContent = data.title;
        page.appendChild(h);
      }
      table = document.createElement('table');
      page.appendChild(table);
      document.getElementById('pages').appendChild(page);
      addRow(table, head);
      var box = page.getBoundingClientRect();
      bottom = box.bottom - parseFloat(getComputedStyle(page).paddingBottom);
    }
    newPage();
    body.forEach(function (cells) {
      var tr = addRow(table, cells);
      if (tr.getBoundingClientRect().bottom > bottom && table.rows.length > 2) {
        tr.remove();
        newPage();
        addRow(table, cells);
      }
    });
    document.getElementById('msg').textContent = document.querySelectorAll('.page').length + ' ページ';
  }

  google.script.run
    .withSuccessHandler(draw)
    .withFailureHandler(function (e) { document.getElementById('msg').textContent = '読めませんでした: ' + e.message; })
    .印刷画面_データ();
</script>
</body>
</html>
"""

_ONOPEN = "\nfunction onOpen() {\n  印刷画面_メニュー();\n}\n"


def build_files(sheet="", landscape=False, title="", with_onopen=True):
    """足す 2 ファイル（GAS API の形）を作る"""
    gs = (_GS.replace("__MARK__", MARK)
          .replace("__ONOPEN__", _ONOPEN if with_onopen else "")
          .replace("__SHEET__", json.dumps(sheet, ensure_ascii=False))
          .replace("__TITLE__", json.dumps(title, ensure_ascii=False)))
    # 高さは 1mm 引く（ぴったりだと白紙の次のページが出やすい）
    width, height = (297, 209) if landscape else (210, 296)
    html = (_HTML.replace("__MARK__", HTML_MARK)
            .replace("__ORIENT__", "landscape" if landscape else "portrait")
            .replace("__W__", str(width))
            .replace("__H__", str(height)))
    return [
        {"name": GS_NAME, "type": "SERVER_JS", "source": gs},
        {"name": HTML_NAME, "type": "HTML", "source": html},
    ]


def parse_args(args):
    opts = {"target": "", "sheet": "", "landscape": False, "title": ""}
    rest = list(args)
    while rest:
        a = rest.pop(0)
        if a == "--landscape":
            opts["landscape"] = True
        elif a in ("--sheet", "--title"):
            if not rest:
                raise ValueError(f"{a} の後に値がありません。\n{USAGE}")
            opts[a[2:]] = rest.pop(0)
        elif a.startswith("--") or opts["target"]:
            raise ValueError(f"分からない指定です: {a}\n{USAGE}")
        else:
            opts["target"] = a
    return opts


def _load_record():
    try:
        return json.loads(RECORD.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _fix_scopes(files):
    """権限を書き並べているプロジェクトには、ダイアログに要る権限を足す。足したものを返す"""
    for f in files:
        if f.get("name") != "appsscript":
            continue
        manifest = json.loads(f.get("source") or "{}")
        scopes = manifest.get("oauthScopes")
        if not scopes:
            return []
        added = []
        if not any("auth/script.container.ui" in s for s in scopes):
            added.append("https://www.googleapis.com/auth/script.container.ui")
        if not any("auth/spreadsheets" in s for s in scopes):
            added.append("https://www.googleapis.com/auth/spreadsheets.currentonly")
        if added:
            manifest["oauthScopes"] = scopes + added
            f["source"] = json.dumps(manifest, ensure_ascii=False, indent=2)
        return added
    return []


def attach(client, target, sheet="", landscape=False, title=""):
    """target に印刷画面を付けて、結果の文を返す"""
    m = re.search(r"/spreadsheets/(?:u/\d+/)?d/([A-Za-z0-9_-]+)", target)
    record = _load_record()
    if m:
        ssid = m.group(1)
        sid = record.get(ssid)
        if not sid:
            sid = client.create_project("印刷クイック", parent_id=ssid)["scriptId"]
            record[ssid] = sid
            RECORD.write_text(json.dumps(record, indent=2), encoding="utf-8")
    else:
        sid = client.resolve_script_id(target)

    content = client.get_content(sid, use_cache=False)
    files = [dict(f) for f in content.get("files", [])]
    mine = {(GS_NAME, "SERVER_JS"): MARK, (HTML_NAME, "HTML"): HTML_MARK}
    for f in files:
        mark = mine.get((f.get("name"), f.get("type")))
        if mark and mark not in f.get("source", ""):
            raise ValueError(f"同じ名前の別のファイル「{f['name']}」があるので、何も書いていません。")
    others = [f for f in files if (f.get("name"), f.get("type")) not in mine]
    has_onopen = any(
        f.get("type") == "SERVER_JS" and re.search(r"^\s*function\s+onOpen\s*\(", f.get("source", ""), re.M)
        for f in others)
    added_scopes = _fix_scopes(others)
    client._save_backup(sid, content)
    client._put_content(sid, others + build_files(sheet, landscape, title, with_onopen=not has_onopen))

    lines = [f"[完了] 印刷クイックを付けました（A4 {'横' if landscape else '縦'}・"
             f"{'シート「' + sheet + '」' if sheet else '開いているシート'}）。",
             f"スクリプト: https://script.google.com/home/projects/{sid}/edit"]
    if has_onopen:
        lines.append("このプロジェクトには onOpen があるので、その中に 印刷画面_メニュー(); を 1 行足してください。")
    else:
        lines.append("シートを再読み込みすると、メニューに「印刷」が出ます（初回は許可を聞かれます）。")
    if added_scopes:
        lines.append("権限を足しました: " + ", ".join(s.rsplit("/", 1)[-1] for s in added_scopes))
    return "\n".join(lines)


def run(args, get_client):
    if not args or args[0] in ("help", "-h", "--help"):
        return USAGE
    opts = parse_args(args)
    if not opts["target"]:
        return USAGE
    return attach(get_client(), opts.pop("target"), **opts)
