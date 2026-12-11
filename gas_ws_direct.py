# -*- coding: utf-8 -*-
"""
gas_ws_direct.py - ws_do の直接の道（エンジンの往復を省いて Sheets API を直接叩く）

右の枠（GASコンボ）が 0.3 秒台で直せるのと同じ道を、会話からの直し（ws_do）にも通す。
  ・鍵: エンジンの GAS 側の鍵（ScriptApp.getOAuthToken・action "token"）を 1 回もらって手元に持つ（clasp の鍵では Sheets API が止められている）
  ・撃つ前に、触る範囲を Sheets API で 1 回読む（＝控え）。戻しの命令はこの読みから作る
  ・撃った後に同じ範囲をもう 1 回読み、指紋を取る。ws_undo は戻す前に読み直して指紋を比べ、人が手で直していたら止まる
  ・直接撃つのは、戻しまで確かに作れる棚だけ（DIRECT_SHELVES）。ほかの棚・文書・新しいファイルは今のエンジンの道へ
  ・覚えている表の形が今のシートと違えば（見出しの文字が違う）、直接は撃たずエンジンの道へ（エンジンがその場で形を見直す）
"""

import atexit
import copy
import hashlib
import json
import os
import re
import unicodedata
import threading
import time
from datetime import datetime
from pathlib import Path

import requests

FP_FILE = Path(__file__).resolve().parent / ".ws_direct_fp.json"   # 後ろで取った指紋（git に入れない）
_PENDING = {}            # 控えの番号 → 指紋を取っている裏の糸
_FP_LOCK = threading.Lock()
_FP_SESSION = requests.Session()
# 表の末尾の集計の段（合計・小計・消費税 等）の見出し。workspace_engine.gs の findTable_ と同じ
_FOOTER_LABEL_RE = re.compile(r"^(合計|総計|小計|税込合計|税抜合計|消費税|外税|内税|税額|値引き?|割引|計|平均|最大値?|最小値?|件数|total|subtotal|tax|sum)", re.I)

SHEETS = "https://sheets.googleapis.com/v4/spreadsheets/"
DOCS = "https://docs.googleapis.com/v1/documents/"
DIRECT_DOC_SHELVES = {"doc.replace", "doc.append"}
TOKEN_LIFE = 45 * 60          # GAS の鍵はおよそ 1 時間。余裕を見て 45 分で取り直す
TOKEN_AHEAD = 15 * 60         # 切れる 15 分前から裏で取り直す（頼みの最中に GAS の起き上がりを待たせない）
TOKEN_KEEP = 3 * 3600         # 最後に使ってから 3 時間は、切れる前に取り直し続ける

# 鍵は同じプロセスの中で 1 つを分け合う（呼ぶたびに作る DirectRunner や古い st に縛られない）
_TOK = {"token": "", "until": 0.0, "last_use": 0.0}
_TOK_LOCK = threading.Lock()
_KEEPER = {"thread": None}


def _fetch_token(mgr):
    """GAS から鍵をもらい、分け合う鍵を替える。もらった鍵を返す。"""
    res = mgr._post({"action": "token"})
    tok = res.get("token") or ""
    if not tok:
        raise Skip("鍵がもらえない")
    with _TOK_LOCK:
        _TOK["token"], _TOK["until"] = tok, time.time() + TOKEN_LIFE
    return tok


def _keeper_loop(mgr):
    while True:
        time.sleep(30)
        with _TOK_LOCK:
            now = time.time()
            if now - _TOK["last_use"] > TOKEN_KEEP:
                _KEEPER["thread"] = None
                return
            due = _TOK["until"] - now < TOKEN_AHEAD
        if due:
            try:
                _fetch_token(mgr)
            except Exception:
                pass     # 取れなければ、次の頼みが自分で取り直す（今までと同じ道）


def _ensure_keeper(mgr):
    with _TOK_LOCK:
        _TOK["last_use"] = time.time()
        th = _KEEPER["thread"]
        if th is not None and th.is_alive():
            return
        th = threading.Thread(target=_keeper_loop, args=(mgr,), name="direct-token-keeper", daemon=True)
        _KEEPER["thread"] = th
    th.start()


def prewarm(mgr):
    """MCP の立ち上がりで、直の道を前に使ったことがある人だけ、鍵を先にもらっておく（エンジンを入れる手は撃たない）。"""
    try:
        st = mgr._load()
        if not st.get("engine_url") or not st.get("direct_token") or st.get("direct_off"):
            return
        tk = st["direct_token"]
        with _TOK_LOCK:
            if tk.get("token") and tk.get("until", 0) > _TOK["until"]:
                _TOK["token"], _TOK["until"] = tk["token"], tk["until"]
            need = _TOK["until"] - time.time() < TOKEN_AHEAD
        _ensure_keeper(mgr)
        if need:
            _fetch_token(mgr)
    except Exception:
        pass
LEDGER_KEEP = 30
DIRECT_SHELVES = {"format", "format.negred", "font.unify", "bg.clear", "freeze", "unfreeze", "width", "write",
                  "clear.values", "clear.all", "clear.format", "sort", "rows.insert", "cols.insert", "cf.clear",
                  "sheet.rename", "sheet.hide", "sheet.show", "sheet.color", "sheet.gridlines",
                  "sheet.add", "sheet.copy", "sheet.move",
                  "filter.on", "filter.off", "rows.hide", "rows.show", "cols.hide", "cols.show",
                  "note.set", "note.clear", "fmt.copy", "copy.format", "cf.add", "sheet.new", "_raw", "filter.where",
                  "validation.list", "validation.clear", "validation.number", "validation.date",
                  "checkbox", "checkbox.toggle",
                  "banding.add", "banding.remove"}
# 組み替えの中でそのまま通す手（セルの位置も値も動かさない見た目・規則だけ）
_LOWER_PASSTHRU = {"format", "format.negred", "font.unify", "bg.clear", "freeze", "unfreeze", "width", "cf.add", "cf.clear",
                   "banding.add", "banding.remove", "validation.list", "validation.clear", "validation.number",
                   "validation.date", "note.set", "note.clear"}
_SHARED_DEFS_FILE = Path(__file__).resolve().parent / "ws_shared_defs.json"


def load_shared_defs(path=None):
    """Python・JS 共通の色・罫線・エラー表記定義（ws_shared_defs.json）を読み込む。"""
    p = Path(path) if path else _SHARED_DEFS_FILE
    return json.loads(p.read_text(encoding="utf-8"))


_SHARED_DEFS = load_shared_defs()
_BC255 = _SHARED_DEFS["border_color"]["rgb255"]
BORDER_COLOR = {"red": _BC255[0] / 255, "green": _BC255[1] / 255, "blue": _BC255[2] / 255}   # エンジンの STYLE.border（#9E9E9E）

# エンジンの rgb_ と同じ色の名前（どちらの道でも同じ色になるように）
COLOR_MAP = dict(_SHARED_DEFS["color_map"])
NONE_WORDS = set(_SHARED_DEFS["none_words"])
ERR_LABEL = dict(_SHARED_DEFS["err_label"])


# ---- GASターボ・エンジン（script の速い道）: AI が書いた GAS のコードを PC の node で
# 純JS正本コア（gas_turbo_core.js）上で走らせ、書く分を 1 回の batchUpdate で撃つ。
# ブラウザ操作窓（GASコンボ）も同じ gas_turbo_core.js を正本として使用する。
# 代わりが知らない命令・他のシートを読む・時刻を使う などは何も書かずに今のエンジンの道（ws_shelves/script.gs）へ回す。
# 消す・外に届く手（エンジンが止める・承認を求める物）は、ここでは走らせずにエンジンの道で確かめる。
_SCRIPT_DENY = re.compile(r"\b(DriveApp|DocumentApp|GmailApp|MailApp|UrlFetchApp|PropertiesService|CacheService|ScriptApp|CalendarApp|FormApp|SlidesApp|LockService|ContentService|HtmlService|Session|Sheets|eval|Function|setTimeout|globalThis|constructor|__proto__|Reflect|Proxy|import|require|XmlService|Jdbc|Maps|LanguageApp|CardService|AdminDirectory|BigQuery)\b|SpreadsheetApp\s*\.\s*(open|create)\w*|\.\s*(addEditor|addViewer|removeEditor|removeViewer|setSharing|makeCopy)\s*\(")
_SCRIPT_DELETE = re.compile(r"\.\s*(delete\w*|clear\w*|remove\w*)\s*\(")
_SCRIPT_HARD_DELETE = re.compile(r"\.\s*(delete\w*|remove\w*)\s*\(")
_SCRIPT_CLEAR_ANY = re.compile(r"\.\s*(clear\w*)\s*\(")
_SCRIPT_BRACKET_HARD_DELETE = re.compile(r"\[\s*(['\"`])(delete\w*|remove\w*)\1\s*\]")
_SCRIPT_BRACKET_CLEAR_ANY = re.compile(r"\[\s*(['\"`])(clear\w*)\1\s*\]")
_SCRIPT_BRACKET_DENY = re.compile(
    r"\[\s*(['\"`])(constructor|__proto__|addEditor|addEditors|addViewer|addViewers|"
    r"removeEditor|removeViewer|setSharing|copy|makeCopy|rename|setOwner|addMenu)\1\s*\]"
)
_RE_SCRIPT_COMMENT_OR_STR = re.compile(
    r"/\*[\s\S]*?\*/"
    r"|//[^\r\n]*"
    r"|'(?:\\[\s\S]|[^'\\\r\n])*'"
    r'|"(?:\\[\s\S]|[^"\\\r\n])*"'
    r"|`(?:\\[\s\S]|(?!\$\{)[^`\\])*`"
)
_SAFE_CLEAR_NO_VALUE = frozenset({"clearFormat", "clearNote"})
_SAFE_CLEAR_WITH_OK = frozenset({"clear", "clearContent"})
_SAFE_DIM_DELETE_WITH_OK = frozenset({"deleteRow", "deleteRows", "deleteColumn", "deleteColumns"})
TURBO_BATCH_MAX_BYTES = 1_800_000      # Sheets API 推奨 2MB 上限に対する安全チャンク閾値
TURBO_MAX_PREFETCH_SHEETS = 8          # 1 往復で先読みする同一ブック内シートの上限数
TURBO_LARGE_CELLS = 30_000             # これを超えるシートでは部分読み範囲推定を優先する
TURBO_SAFE_OVERWRITE_LIMIT = 500       # 未承認（ok=False）で自動ブレーキをかける既存値上書きセル数上限
TURBO_SAFE_CLEARED_LIMIT = 50          # 未承認（ok=False）で自動ブレーキをかける既存値消去セル数上限
TURBO_DRYRUN_CACHE_TTL = 15.0          # ドライラン連続試し見用の先読みキャッシュ有効秒数
TURBO_COMMIT_PLAN_TTL = 60.0           # ドライラン2段階確定（commit_token）の有効秒数
_TURBO_DRYRUN_CACHE = {}
_TURBO_DRYRUN_PLANS = {}
_TURBO_DRYRUN_LOCK = threading.Lock()
_RE_GET_SHEET_BY_NAME = re.compile(r"\bgetSheetByName\s*\(\s*(['\"])([^'\"\\]+)\1\s*\)")
_RE_RANGE_WITH_SHEET = re.compile(r"\bgetRange\s*\(\s*(['\"])(?:'((?:[^']|'')+)'|([^'\"!\\]+))![^'\"]+\1\s*\)")
_RE_GET_SHEETS_CALL = re.compile(r"\.\s*getSheets\s*\(")
_RE_PARTIAL_BLOCKERS = re.compile(
    r"\b(getDataRange|getLastRow|getLastColumn|appendRow|getDataRegion|getNextDataCell|"
    r"getSheetByName|getSheets|sort|createFilter|insertRow\w*|deleteRow\w*|insertColumn\w*|deleteColumn\w*)\s*\("
)
_RE_A1_GETRANGE = re.compile(r"\.\s*getRange\s*\(\s*['\"]([^'\"]+)['\"]\s*\)")
_RE_NUM_GETRANGE = re.compile(r"\.\s*getRange\s*\(\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*(\d+))?(?:\s*,\s*(\d+))?\s*\)")
_RE_A1_RECT = re.compile(r"^([A-Z]{1,3})(\d+)(?::([A-Z]{1,3})(\d+))?$")
TURBO_CORE_JS = Path(__file__).resolve().parent / "gas_turbo_core.js"
TURBO_RUNNER_JS = Path(__file__).resolve().parent / "gas_turbo_runner.js"
_DEFAULT_TURBO_LOG_FILE = Path(__file__).resolve().parent / ".ws_turbo_fallbacks.tsv"
TURBO_LOG_FILE = _DEFAULT_TURBO_LOG_FILE
_TURBO_LOG_LOCK = threading.Lock()
_CORE = {}


def _strip_script_comments_and_strings(code):
    """JS のコメント・文字列・正規表現・テンプレートリテラル（${...} 補間対応）を文字単位で分離する。
    戻り値: (no_comments, bare)
      - no_comments: コメントのみ空白化し、単純文字列・正規表現リテラルは残した文字列（角括弧アクセス検査用）
      - bare: コメントを空白化・文字列を ""、正規表現を /(?:)/ に潰した文字列（禁止語・ドット呼び出し検査用）
    """
    src = str(code or "")
    n = len(src)
    if not n:
        return "", ""
    no_comm = []
    bare = []
    tpl_braces = []
    # 直前トークンがこれらなら '/' は除算ではなく正規表現リテラル開始とみなす
    regex_prev = {
        "", "(", "[", "{", ",", ";", ":", "=", "?", "!", "&", "|", "^", "~",
        "+", "-", "*", "/", "%", "<", ">",
        "return", "case", "throw", "in", "instanceof", "typeof", "void",
        "delete", "new", "yield", "await", "of", "else", "do",
    }
    prev_tok = ""
    i = 0

    def _scan_tpl(pos):
        while pos < n:
            c0 = src[pos]
            if c0 == "\\" and pos + 1 < n:
                pos += 2
                continue
            if c0 == "`":
                return pos + 1, False
            if c0 == "$" and pos + 1 < n and src[pos + 1] == "{":
                return pos + 2, True
            pos += 1
        return n, False

    while i < n:
        ch = src[i]
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            j = i + 2
            while j < n and src[j] not in "\r\n":
                j += 1
            no_comm.append(" ")
            bare.append(" ")
            i = j
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            end = src.find("*/", i + 2)
            j = (end + 2) if end >= 0 else n
            nl = "\n" if "\n" in src[i:j] else " "
            no_comm.append(nl)
            bare.append(nl)
            i = j
            continue
        if ch == "/" and prev_tok in regex_prev:
            j = i + 1
            in_cls = False
            closed = False
            while j < n:
                c2 = src[j]
                if c2 == "\\" and j + 1 < n:
                    j += 2
                    continue
                if c2 in "\r\n":
                    break
                if c2 == "[":
                    in_cls = True
                elif c2 == "]" and in_cls:
                    in_cls = False
                elif c2 == "/" and not in_cls:
                    j += 1
                    while j < n and src[j].isalpha():
                        j += 1
                    closed = True
                    break
                j += 1
            if closed:
                no_comm.append(src[i:j])
                bare.append("/(?:)/")
                prev_tok = "lit"
                i = j
                continue
        if ch in ("'", '"'):
            j = i + 1
            while j < n:
                c2 = src[j]
                if c2 == "\\" and j + 1 < n:
                    j += 2
                    continue
                if c2 == ch or c2 in "\r\n":
                    if c2 == ch:
                        j += 1
                    break
                j += 1
            lit = src[i:j]
            no_comm.append(lit)
            bare.append('""')
            prev_tok = "lit"
            i = j
            continue
        if ch == "`":
            end_pos, has_interp = _scan_tpl(i + 1)
            if not has_interp:
                lit = src[i:end_pos]
                no_comm.append(lit)
                bare.append('""')
                prev_tok = "lit"
            else:
                no_comm.append('""+(')
                bare.append('""+(')
                tpl_braces.append(0)
                prev_tok = "("
            i = end_pos
            continue
        if tpl_braces:
            if ch == "{":
                tpl_braces[-1] += 1
            elif ch == "}":
                if tpl_braces[-1] > 0:
                    tpl_braces[-1] -= 1
                else:
                    tpl_braces.pop()
                    end_pos, has_interp = _scan_tpl(i + 1)
                    if has_interp:
                        no_comm.append(')+(')
                        bare.append(')+(')
                        tpl_braces.append(0)
                        prev_tok = "("
                    else:
                        no_comm.append(')+""')
                        bare.append(')+""')
                        prev_tok = "lit"
                    i = end_pos
                    continue
        if ch.isalpha() or ch in ("_", "$"):
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] in ("_", "$")):
                j += 1
            ident = src[i:j]
            no_comm.append(ident)
            bare.append(ident)
            prev_tok = ident
            i = j
            continue
        if ch in ("+", "-") and i + 1 < n and src[i + 1] == ch:
            tok = ch + ch
            no_comm.append(tok)
            bare.append(tok)
            prev_tok = tok
            i += 2
            continue
        no_comm.append(ch)
        bare.append(ch)
        if not ch.isspace():
            prev_tok = "0" if ch.isdigit() else ch
        i += 1
    return "".join(no_comm), "".join(bare)


def _check_script_deny_guard(code):
    """コメント・文字列リテラルを除いた上で禁止語・禁止角括弧アクセスを検査する"""
    no_comments, bare = _strip_script_comments_and_strings(code)
    m = _SCRIPT_DENY.search(bare)
    if m:
        return m.group(0)
    mb = _SCRIPT_BRACKET_DENY.search(no_comments)
    if mb:
        return mb.group(2)
    return None


def _check_script_delete_guard(code, ok=False):
    """消去・破壊系命令のガード判定。遮断すべきならマッチ語を返し、ターボ許可なら None を返す。
    - deleteSheet 等・未知の delete*/remove* は常に遮断（本物 GAS 側へ）
    - deleteRow/Rows/Column/Columns は承認済み（ok=True）のみターボ許可（完全 Undo あり）
    - Filter.remove()（getFilter() を含むコードの .remove()）は値を消さないためターボ許可
    - clearFormat / clearNote（値を消さない・Undo あり）はターボ許可
    - clear / clearContent（値を消すが Undo あり）は承認済み（ok=True）のみターボ許可
    - その他未知の clear* は遮断
    """
    no_comments, bare = _strip_script_comments_and_strings(code)
    has_filter_call = bool(
        re.search(r"\.\s*(?:getFilter|createFilter)\s*\(", bare)
        or re.search(r"\[\s*(['\"`])(?:getFilter|createFilter)\1\s*\]\s*\(", no_comments)
    )
    for m_hard in _SCRIPT_HARD_DELETE.finditer(bare):
        nm = m_hard.group(1)
        if nm in _SAFE_DIM_DELETE_WITH_OK and ok:
            continue
        if nm == "remove" and has_filter_call:
            continue
        return m_hard.group(0)
    for mb_hard in _SCRIPT_BRACKET_HARD_DELETE.finditer(no_comments):
        nm = mb_hard.group(2)
        if nm in _SAFE_DIM_DELETE_WITH_OK and ok:
            continue
        if nm == "remove" and has_filter_call:
            continue
        return f".{nm}("
    for m in _SCRIPT_CLEAR_ANY.finditer(bare):
        nm = m.group(1)
        if nm in _SAFE_CLEAR_NO_VALUE:
            continue
        if nm in _SAFE_CLEAR_WITH_OK and ok:
            continue
        return m.group(0)
    for mb in _SCRIPT_BRACKET_CLEAR_ANY.finditer(no_comments):
        nm = mb.group(2)
        if nm in _SAFE_CLEAR_NO_VALUE:
            continue
        if nm in _SAFE_CLEAR_WITH_OK and ok:
            continue
        return f".{nm}("
    return None


def infer_large_sheet_partial_range(code, max_rows=0, max_cols=0):
    """3万セル超の大きいシートで、固定の狭い範囲しか触らない script なら部分読み A1 範囲を返す。
    全体参照・構造変更・範囲が 3万セル超になる場合は空文字を返す。"""
    src = str(code or "")
    if not src or _RE_PARTIAL_BLOCKERS.search(src):
        return ""
    box = None

    def _add_rect(r1, c1, r2, c2):
        nonlocal box
        a, b, c, d = min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2)
        if box is None:
            box = [a, b, c, d]
        else:
            box[0] = min(box[0], a)
            box[1] = min(box[1], b)
            box[2] = max(box[2], c)
            box[3] = max(box[3], d)

    def _add_a1(raw):
        t = str(raw or "").strip().upper()
        if "!" in t:
            t = t.split("!", 1)[1].strip()
        m = _RE_A1_RECT.match(t)
        if not m:
            return False
        c1 = col_num(m.group(1))
        r1 = int(m.group(2))
        c2 = col_num(m.group(3)) if m.group(3) else c1
        r2 = int(m.group(4)) if m.group(4) else r1
        if not c1 or not c2 or r1 < 1 or r2 < 1:
            return False
        _add_rect(r1, c1, r2, c2)
        return True

    for m_s in _RE_A1_GETRANGE.finditer(src):
        if not _add_a1(m_s.group(1)):
            return ""
    for m_n in _RE_NUM_GETRANGE.finditer(src):
        rr, cc = int(m_n.group(1)), int(m_n.group(2))
        hh = int(m_n.group(3)) if m_n.group(3) else 1
        ww = int(m_n.group(4)) if m_n.group(4) else 1
        if rr < 1 or cc < 1 or hh < 1 or ww < 1:
            return ""
        _add_rect(rr, cc, rr + hh - 1, cc + ww - 1)
    if not box:
        return ""
    if max_rows > 0:
        box[2] = min(box[2], int(max_rows))
    if max_cols > 0:
        box[3] = min(box[3], int(max_cols))
    if box[2] < box[0] or box[3] < box[1]:
        return ""
    if (box[2] - box[0] + 1) * (box[3] - box[1] + 1) > TURBO_LARGE_CELLS:
        return ""
    return f"{col_letter(box[1])}{box[0]}:{col_letter(box[3])}{box[2]}"


def _json_utf8_bytes(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _split_update_cells_req(req, max_bytes):
    """単一の updateCells リクエストが max_bytes を超える場合、行単位に安全分割する"""
    if not isinstance(req, dict) or "updateCells" not in req or len(req) != 1:
        return [req]
    uc = req.get("updateCells")
    if not isinstance(uc, dict):
        return [req]
    rows = uc.get("rows")
    gr = uc.get("range")
    if not isinstance(rows, list) or len(rows) <= 1 or not isinstance(gr, dict) or "startRowIndex" not in gr:
        return [req]
    base_r = int(gr["startRowIndex"])
    fields = uc.get("fields")
    overhead = _json_utf8_bytes({"requests": [{"updateCells": {"range": gr, "rows": [], "fields": fields}}]}) + 64
    limit = max(256, max_bytes - overhead)
    out = []
    cur_rows = []
    cur_start = 0
    cur_bytes = 0
    for idx, row in enumerate(rows):
        rb = _json_utf8_bytes(row) + 1
        if cur_rows and cur_bytes + rb > limit:
            sub_gr = dict(gr, startRowIndex=base_r + cur_start, endRowIndex=base_r + idx)
            out.append({"updateCells": {"range": sub_gr, "rows": cur_rows, "fields": fields}})
            cur_rows = [row]
            cur_start = idx
            cur_bytes = rb
        else:
            cur_rows.append(row)
            cur_bytes += rb
    if cur_rows:
        sub_gr = dict(gr, startRowIndex=base_r + cur_start, endRowIndex=base_r + len(rows))
        out.append({"updateCells": {"range": sub_gr, "rows": cur_rows, "fields": fields}})
    return out


def chunk_batch_requests(requests_list, max_bytes=None):
    """batchUpdate の requests 配列が max_bytes（既定 1.8MB）を超える場合のみ安全に分割する"""
    if not requests_list:
        return []
    lim = int(max_bytes if max_bytes is not None else TURBO_BATCH_MAX_BYTES)
    if _json_utf8_bytes({"requests": requests_list}) <= lim:
        return [list(requests_list)]
    expanded = []
    for req in requests_list:
        if _json_utf8_bytes({"requests": [req]}) > lim:
            expanded.extend(_split_update_cells_req(req, lim))
        else:
            expanded.append(req)
    chunks = []
    cur = []
    cur_bytes = 16  # {"requests":[]}
    for req in expanded:
        rb = _json_utf8_bytes(req) + 1
        if cur and cur_bytes + rb > lim:
            chunks.append(cur)
            cur = [req]
            cur_bytes = 16 + rb
        else:
            cur.append(req)
            cur_bytes += rb
    if cur:
        chunks.append(cur)
    return chunks


def extract_script_sheets(code, primary_sheet, extra_sheets=None, known_sheets=None):
    """script 本文と op.sheets から、先読み対象となる同一ブック内シート名の重複排除リストを返す"""
    want = []

    def _add(name):
        s = str(name or "").strip()
        if s and s not in want:
            want.append(s)

    _add(primary_sheet)
    for s in (extra_sheets or []):
        _add(s)
    for m in _RE_GET_SHEET_BY_NAME.finditer(code or ""):
        _add(m.group(2))
    for m in _RE_RANGE_WITH_SHEET.finditer(code or ""):
        raw = m.group(2) if m.group(2) is not None else m.group(3)
        if raw:
            _add(raw.replace("''", "'"))
    if _RE_GET_SHEETS_CALL.search(code or "") and known_sheets and len(known_sheets) <= TURBO_MAX_PREFETCH_SHEETS:
        for s in known_sheets:
            _add(s)
    return want


def _invalidate_dryrun_cache(sid):
    """対象スプレッドシートへ本番書き込みを行った直後にドライランキャッシュと確定プランを破棄する"""
    if not sid:
        return
    with _TURBO_DRYRUN_LOCK:
        for k in [k for k in _TURBO_DRYRUN_CACHE if k[0] == sid]:
            _TURBO_DRYRUN_CACHE.pop(k, None)
        for tk in [tk for tk, pl in _TURBO_DRYRUN_PLANS.items() if pl.get("sid") == sid]:
            _TURBO_DRYRUN_PLANS.pop(tk, None)


def _save_dryrun_plan(sid, sheet, plan):
    """ドライラン実行結果（requests / undo / preview 等）を短時間トークンで保持し、2段階確定に備える"""
    now = time.time()
    token = hashlib.sha1(f"{sid}:{sheet}:{now}:{len(plan.get('reqs') or [])}".encode("utf-8")).hexdigest()[:8]
    entry = dict(plan, sid=sid, sheet=sheet, ts=now)
    with _TURBO_DRYRUN_LOCK:
        # 期限切れを掃除し最大 20 件まで保持
        for k in [k for k, v in _TURBO_DRYRUN_PLANS.items() if now - v.get("ts", 0) > TURBO_COMMIT_PLAN_TTL]:
            _TURBO_DRYRUN_PLANS.pop(k, None)
        _TURBO_DRYRUN_PLANS[token] = entry
        if len(_TURBO_DRYRUN_PLANS) > 20:
            oldest = sorted(_TURBO_DRYRUN_PLANS.items(), key=lambda x: x[1].get("ts", 0))[0][0]
            _TURBO_DRYRUN_PLANS.pop(oldest, None)
    return token


def _pop_dryrun_plan(token, sid, sheet):
    """有効な確定トークンであればプランを 1 回限りで取り出す（期限切れ・対象不一致なら None）"""
    tk = str(token or "").strip()
    if not tk:
        return None
    with _TURBO_DRYRUN_LOCK:
        ent = _TURBO_DRYRUN_PLANS.get(tk)
        if not ent:
            return None
        if (time.time() - ent.get("ts", 0)) > TURBO_COMMIT_PLAN_TTL or ent.get("sid") != sid or ent.get("sheet") != sheet:
            return None
        return _TURBO_DRYRUN_PLANS.pop(tk)


def format_preview_diff_cells(preview, primary_sheet="", max_items=10):
    """コアが返した preview.samples を人間・AI が一目で読める前後差分リストへ整形する"""
    if not isinstance(preview, dict):
        return []
    out = []
    for sp in (preview.get("samples") or [])[:max_items]:
        sh = sp.get("sheet") or ""
        a1_s = sp.get("a1") or ""
        loc = f"{sh}!{a1_s}" if (sh and primary_sheet and sh != primary_sheet) else a1_s
        out.append(f"{loc}: {sp.get('before', '')} → {sp.get('after', '')}")
    return out


def _script_core():
    """正本コア（gas_turbo_core.js）と Node.js ランナー（gas_turbo_runner.js）、および先読みの fields を返す"""
    if not TURBO_CORE_JS.is_file() or not TURBO_RUNNER_JS.is_file():
        raise Skip("GASターボのコアまたはランナーが見つかりません")
    src = TURBO_CORE_JS.read_text(encoding="utf-8")
    key = hashlib.sha1(src.encode("utf-8")).hexdigest()[:12]
    if _CORE.get("key") == key:
        return _CORE["path"], _CORE["fields"]
    m = re.search(r"var FIELDS = ((?:\s*\+?\s*\"[^\"]*\")+);", src)
    if not m:
        raise Skip("代わりの fields が読めない")
    fields = "".join(re.findall(r"\"([^\"]*)\"", m.group(1)))
    _CORE.update(key=key, path=TURBO_RUNNER_JS, fields=fields)
    return TURBO_RUNNER_JS, fields


def _clean_tsv_cell(val, limit=200):
    return re.sub(r"[\t\r\n]+", " ", str(val or "")).strip()[:limit]


def log_turbo_event(status, code="", detail="", reason="", elapsed_ms=0, sheet="", log_path=None):
    """GASターボの実行結果・フォールバック理由を .ws_turbo_fallbacks.tsv に構造化記録する。"""
    lp = Path(log_path) if log_path else TURBO_LOG_FILE
    if log_path is None and os.environ.get("PYTEST_CURRENT_TEST") and lp == _DEFAULT_TURBO_LOG_FILE:
        return
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    row = "\t".join([
        ts,
        _clean_tsv_cell(status, 20),
        _clean_tsv_cell(code, 40),
        _clean_tsv_cell(detail, 120),
        _clean_tsv_cell(reason, 200),
        str(max(0, int(round(elapsed_ms or 0)))),
        _clean_tsv_cell(sheet, 80),
    ]) + "\n"
    try:
        with _TURBO_LOG_LOCK:
            with lp.open("a", encoding="utf-8", newline="\n") as f:
                f.write(row)
    except Exception:
        pass


def summarize_turbo_stats(limit=15, log_path=None):
    """GASターボの実行・フォールバック記録（.ws_turbo_fallbacks.tsv）を集計してテキスト整形する"""
    lp = Path(log_path) if log_path else TURBO_LOG_FILE
    lines = ["=== GASターボ・エンジン 実行・フォールバック集計 ==="]
    if not lp.exists():
        lines.append(f"[{lp.name}] 記録はまだありません。")
        return "\n".join(lines)
    rows = [ln.split("\t") for ln in lp.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    if not rows:
        lines.append(f"[{lp.name}] 記録はまだありません。")
        return "\n".join(lines)
    total = len(rows)
    ok_rows = [r for r in rows if len(r) >= 2 and r[1] == "ok"]
    dry_rows = [r for r in rows if len(r) >= 2 and r[1] == "dry_run"]
    blk_rows = [r for r in rows if len(r) >= 2 and r[1] == "blocked"]
    fb_rows = [r for r in rows if len(r) >= 2 and r[1] not in ("ok", "dry_run", "blocked")]
    run_total = len(ok_rows) + len(fb_rows)
    hit_rate = (len(ok_rows) / run_total * 100.0) if run_total else 0.0
    ok_ms = [int(r[5]) for r in ok_rows if len(r) >= 6 and r[5].isdigit()]
    avg_ms = (sum(ok_ms) / len(ok_ms)) if ok_ms else 0.0
    lines.append(f"総試行: {run_total} 件 ／ ターボ成功: {len(ok_rows)} 件 ／ フォールバック: {len(fb_rows)} 件（ヒット率: {hit_rate:.1f}%）")
    if dry_rows or blk_rows:
        lines.append(f"安全装置: ドライラン {len(dry_rows)} 件 ／ 安全ロック停止 {len(blk_rows)} 件（全記録 {total} 件）")
    if ok_ms:
        s_ms = sorted(ok_ms)
        mid = len(s_ms) // 2
        med_ms = s_ms[mid] if len(s_ms) % 2 == 1 else (s_ms[mid - 1] + s_ms[mid]) / 2.0
        lines.append(f"成功時の平均所要時間: {avg_ms:.0f} ms（中央値 {med_ms:.0f} ms / 最短 {s_ms[0]} ms / 最長 {s_ms[-1]} ms）")
    if fb_rows:
        counts = {}
        samples = {}
        for r in fb_rows:
            code = r[2] if len(r) > 2 and r[2] else "UNKNOWN"
            detail = r[3] if len(r) > 3 and r[3] else (r[4] if len(r) > 4 else "")
            k = (code, detail)
            counts[k] = counts.get(k, 0) + 1
            if len(r) > 4 and r[4]:
                samples.setdefault(k, r[4])
        lines.append(f"\n[フォールバック理由ランキング（上位 {min(limit, len(counts))} 件）]")
        for (code, detail), cnt in sorted(counts.items(), key=lambda x: (-x[1], x[0][0], x[0][1]))[:limit]:
            sample = samples.get((code, detail), "")
            tail = f" （例: {sample}）" if sample and sample != detail else ""
            lines.append(f"  - [{code}] {detail or '(詳細なし)'}: {cnt} 回{tail}")
    lines.append(f"\n[直近の記録（最新 {min(limit, len(rows))} 件）]")
    for r in rows[-limit:][::-1]:
        dt = r[0] if len(r) > 0 else ""
        st_s = r[1] if len(r) > 1 else ""
        code = r[2] if len(r) > 2 else ""
        detail = r[3] if len(r) > 3 else ""
        ms_s = (r[5] + "ms") if len(r) > 5 and r[5] else ""
        sh_s = f" [{r[6]}]" if len(r) > 6 and r[6] else ""
        lines.append(f"  - [{dt}] {st_s} ({code}) {detail} {ms_s}{sh_s}".rstrip())
    return "\n".join(lines)


def prefetch_script_pre(mgr, st, sid, sheet, partial_range=""):
    """script の速い道の読み（今のシートの中身）を、前→後の「前」の読みと同時に走らせる"""
    runner = DirectRunner(mgr)
    runner._token(st)
    _script_core()
    fields = _UNIFIED_SHEET_FIELDS
    p_rng = str(partial_range or "").strip().upper()
    rng_param = f"{q(sheet)}!{p_rng}" if p_rng else q(sheet)
    box = {"sid": sid, "sheet": sheet, "partial_range": p_rng}

    def go():
        try:
            box["json"] = runner._call(st, "GET", SHEETS + sid, params=[("ranges", rng_param), ("fields", fields)])
        except Exception as e:
            box["err"] = e
    box["th"] = threading.Thread(target=go, daemon=True)
    box["th"].start()
    return box


_TURBO_WORKER_LOCK = threading.Lock()
_TURBO_WORKER = {"proc": None, "key": "", "env_hf": ""}


def close_turbo_worker():
    """常駐 GASターボ Node.js ワーカーを安全に終了する"""
    with _TURBO_WORKER_LOCK:
        proc = _TURBO_WORKER.get("proc")
        _TURBO_WORKER.update(proc=None, key="", env_hf="")
    if proc is not None:
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


atexit.register(close_turbo_worker)


def _run_script_core_oneshot(node, path, payload_bytes, timeout):
    import subprocess
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
    p = subprocess.run([node, str(path)], input=payload_bytes,
                       capture_output=True, timeout=timeout, **kw)
    if p.returncode != 0:
        raise Skip("代わりが落ちた: " + p.stderr.decode("utf-8", "replace")[:150])
    return json.loads(p.stdout.decode("utf-8"))


def run_script_core(job, timeout=20):
    """GASターボコアを実行する（常駐 Node.js ワーカー経由で高速化。異常時はワンショットへ安全切替）"""
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        raise Skip("node が無い")
    path, _ = _script_core()
    payload_str = json.dumps(job, ensure_ascii=False, separators=(",", ":"))
    payload_bytes = payload_str.encode("utf-8")
    if os.environ.get("GAS_TURBO_NO_WORKER") == "1":
        return _run_script_core_oneshot(node, path, payload_bytes, timeout)
    cur_key = f"{_CORE.get('key', '')}:{path.stat().st_mtime_ns if path.is_file() else 0}"
    cur_hf = os.environ.get("GAS_TURBO_NO_HF", "")
    cur_tz = os.environ.get("TZ", "")  # node の日付は起動時の TZ で決まる。変わったら起こし直す
    with _TURBO_WORKER_LOCK:
        proc = _TURBO_WORKER.get("proc")
        if (proc is None or proc.poll() is not None
                or _TURBO_WORKER.get("key") != cur_key
                or _TURBO_WORKER.get("env_hf") != cur_hf
                or _TURBO_WORKER.get("env_tz") != cur_tz):
            if proc is not None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
            proc = subprocess.Popen(
                [node, str(path), "--worker"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                **kw,
            )
            _TURBO_WORKER.update(proc=proc, key=cur_key, env_hf=cur_hf, env_tz=cur_tz)
        try:
            proc.stdin.write(payload_bytes + b"\n")
            proc.stdin.flush()
            box = {}

            def _read_line():
                try:
                    box["line"] = proc.stdout.readline()
                except Exception as e_rd:
                    box["err"] = e_rd

            th = threading.Thread(target=_read_line, daemon=True)
            th.start()
            th.join(timeout)
            if th.is_alive():
                try:
                    proc.kill()
                except Exception:
                    pass
                _TURBO_WORKER.update(proc=None, key="", env_hf="")
                raise subprocess.TimeoutExpired([node, str(path), "--worker"], timeout)
            if "err" in box:
                raise box["err"]
            line = box.get("line") or b""
            if not line:
                raise RuntimeError("worker eof")
            return json.loads(line.decode("utf-8"))
        except subprocess.TimeoutExpired:
            raise
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            _TURBO_WORKER.update(proc=None, key="", env_hf="")
    return _run_script_core_oneshot(node, path, payload_bytes, timeout)


class Skip(Exception):
    """直接の道に乗せない（エンジンの道へ回す）。人に見せる失敗ではない"""


class DirectError(Exception):
    """直接の道で撃ったが失敗した（エンジンの道へ回す）"""


class PartialBatchWriteError(Exception):
    """分割 batchUpdate の途中チャンクで通信失敗（1発目以降は既に書込済みのため二重実行禁止・自動ロールバック対象）"""

    def __init__(self, msg, sent=0, total=0, cause=None, sent_chunks=None):
        super().__init__(msg)
        self.sent = sent
        self.total = total
        self.cause = cause
        self.sent_chunks = list(sent_chunks) if sent_chunks is not None else []


def _slice_undo_for_sub_update_cells(undo_group, orig_gr, sub_gr):
    """行分割された updateCells の部分チャンクに対応する Undo のみを切り出す"""
    if len(undo_group) != 1 or not isinstance(undo_group[0], dict):
        return list(undo_group)
    u0 = undo_group[0]
    if "repeatCell" in u0 and isinstance(u0["repeatCell"], dict):
        rc = dict(u0["repeatCell"], range=dict(sub_gr))
        return [{"repeatCell": rc}]
    if "updateCells" in u0 and isinstance(u0["updateCells"], dict):
        uc = u0["updateCells"]
        u_rows = uc.get("rows")
        off = int(sub_gr["startRowIndex"]) - int(orig_gr["startRowIndex"])
        cnt = int(sub_gr["endRowIndex"]) - int(sub_gr["startRowIndex"])
        if isinstance(u_rows, list) and 0 <= off and off + cnt <= len(u_rows):
            return [{"updateCells": dict(uc, range=dict(sub_gr), rows=u_rows[off:off + cnt])}]
    return list(undo_group)


def build_partial_undo_requests(out, sent_chunks):
    """送信に成功したチャンク（sent_chunks）に対応する Undo リクエスト列だけを逆順構築する"""
    if not isinstance(out, dict):
        return []
    orig_reqs = list(out.get("requests") or [])
    undo_by_req = out.get("undoByReq")
    if not isinstance(undo_by_req, list) or len(undo_by_req) != len(orig_reqs) or not sent_chunks:
        return list(out.get("undo") or []) if not sent_chunks else []
    applied_groups = []
    cur_idx = 0
    for ch in sent_chunks:
        for s_req in (ch or []):
            if cur_idx >= len(orig_reqs):
                break
            orig = orig_reqs[cur_idx]
            if s_req == orig:
                applied_groups.append(list(undo_by_req[cur_idx] or []))
                cur_idx += 1
                continue
            if isinstance(s_req, dict) and isinstance(orig, dict) and "updateCells" in s_req and "updateCells" in orig:
                s_gr = (s_req["updateCells"] or {}).get("range") or {}
                o_gr = (orig["updateCells"] or {}).get("range") or {}
                if (s_gr.get("sheetId") == o_gr.get("sheetId")
                        and s_gr.get("startColumnIndex") == o_gr.get("startColumnIndex")
                        and s_gr.get("endColumnIndex") == o_gr.get("endColumnIndex")
                        and "startRowIndex" in s_gr and "endRowIndex" in s_gr
                        and "startRowIndex" in o_gr and "endRowIndex" in o_gr):
                    applied_groups.append(_slice_undo_for_sub_update_cells(undo_by_req[cur_idx] or [], o_gr, s_gr))
                    if int(s_gr["endRowIndex"]) >= int(o_gr["endRowIndex"]):
                        cur_idx += 1
                    continue
            # 万一対応付け不能な変形があった場合は安全側で打ち切る（未送信の破壊的 Undo は絶対に混ぜない）
            break
    partial_undo = []
    for grp in reversed(applied_groups):
        partial_undo.extend(grp)
    return partial_undo


def rgb(val):
    """色の名前・#RRGGBB → Sheets API の rgbColor。なし → None。知らない色は Skip（エンジンに断らせる）"""
    if val is None:
        return None
    s = str(val).strip()
    if s.lower() in NONE_WORDS:
        return None
    if re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", s):
        hx = s if len(s) == 7 else "#" + "".join(ch * 2 for ch in s[1:])
    else:
        hx = COLOR_MAP.get(s.lower()) or COLOR_MAP.get(s)
        if not hx:
            s_shade = re.sub(r"^濃い", "濃", re.sub(r"^薄い", "薄", s))
            norm = re.sub(r"色$", "", s_shade)
            hx = COLOR_MAP.get(norm) or COLOR_MAP.get(s_shade)
    if not hx:
        raise Skip("知らない色")
    return {"red": int(hx[1:3], 16) / 255, "green": int(hx[3:5], 16) / 255, "blue": int(hx[5:7], 16) / 255}


def col_num(s):
    """列記号 → 1 始まり。列記号でなければ 0"""
    s = str(s or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{1,3}", s):
        return 0
    n = 0
    for ch in s:
        n = n * 26 + ord(ch) - 64
    return n


def col_letter(n):
    s = ""
    while n > 0:
        m = (n - 1) % 26
        s = chr(65 + m) + s
        n = (n - 1) // 26
    return s


def q(name):
    return "'" + str(name).replace("'", "''") + "'"


def parse_a1(a1):
    """'B2' / 'B2:D9' → (r1, c1, r2, c2)（1 始まり）。列だけ・行だけの範囲や複数範囲は Skip"""
    m = re.fullmatch(r"\s*([A-Za-z]{1,3})([0-9]{1,7})(?::([A-Za-z]{1,3})([0-9]{1,7}))?\s*", str(a1 or ""))
    if not m:
        raise Skip("範囲の形")
    c1, r1 = col_num(m.group(1)), int(m.group(2))
    c2 = col_num(m.group(3)) if m.group(3) else c1
    r2 = int(m.group(4)) if m.group(4) else r1
    if r2 < r1 or c2 < c1 or r1 < 1 or c1 < 1:
        raise Skip("範囲の形")
    return r1, c1, r2, c2


def a1(r1, c1, r2, c2):
    s = col_letter(c1) + str(r1)
    return s if (r1, c1) == (r2, c2) else s + ":" + col_letter(c2) + str(r2)


def grid(sid, r1, c1, r2, c2):
    return {"sheetId": sid, "startRowIndex": r1 - 1, "endRowIndex": r2, "startColumnIndex": c1 - 1, "endColumnIndex": c2}


def infer_number_format_type(pattern):
    """表示形式の文字列から Sheets API の numberFormat.type を判定する"""
    p = str(pattern or "")
    if "@" in p:
        return "TEXT"
    if "%" in p:
        return "PERCENT"
    if re.search(r"[¥$€£￥]", p):
        return "CURRENCY"
    stripped = re.sub(r'"[^"]*"|\\.', "", p)
    has_date = bool(re.search(r"[ymd]", stripped, re.I))
    has_time = bool(re.search(r"[hs]", stripped, re.I)) or ("AM/PM" in stripped)
    if has_date and has_time:
        return "DATE_TIME"
    if has_date:
        return "DATE"
    if has_time:
        return "TIME"
    return "NUMBER"


def clean_format(f):
    """読んだ書式を書き戻せる形にする（古い色の欄は *Style に寄せて外す）"""
    f = json.loads(json.dumps(f or {}))
    if "backgroundColor" in f:
        f.setdefault("backgroundColorStyle", {"rgbColor": f["backgroundColor"]})
        f.pop("backgroundColor", None)
    tf = f.get("textFormat")
    if isinstance(tf, dict) and "foregroundColor" in tf:
        tf.setdefault("foregroundColorStyle", {"rgbColor": tf["foregroundColor"]})
        tf.pop("foregroundColor", None)
    for side in (f.get("borders") or {}).values():
        if isinstance(side, dict) and "color" in side:
            side.setdefault("colorStyle", {"rgbColor": side["color"]})
            side.pop("color", None)
    return f


def _intersects(m, r1, c1, r2, c2):
    return not (m["endRowIndex"] < r1 or m["startRowIndex"] + 1 > r2 or m["endColumnIndex"] < c1 or m["startColumnIndex"] + 1 > c2)


def _memo_key(url, params):
    return ("GET", url, json.dumps(params, ensure_ascii=False, sort_keys=True, default=str))


class Snapshot:
    """1 回の GET の読み（シートごとの性質・フィルタ・結合・読んだ範囲のセル）"""

    def __init__(self, data):
        self.sheets = {}      # 名前 → {"props", "filter", "merges", "cells": {(r,c): cell}, "colpx": {c: px}, "rowpx": {r: px}, "colhid": {c: bool}, "rowhid": {r: bool}}
        for sh in data.get("sheets") or []:
            p = sh.get("properties") or {}
            ent = self.sheets.setdefault(p.get("title"), {"props": p, "filter": sh.get("basicFilter"), "merges": sh.get("merges") or [],
                                                          "cf_rules": sh.get("conditionalFormats") or [],
                                                          "bandings": sh.get("bandedRanges") or [],
                                                          "cells": {}, "colpx": {}, "rowpx": {}, "colhid": {}, "rowhid": {}})
            for d in sh.get("data") or []:
                r0, c0 = d.get("startRow", 0), d.get("startColumn", 0)
                for i, row in enumerate(d.get("rowData") or []):
                    for j, cell in enumerate(row.get("values") or []):
                        ent["cells"][(r0 + i + 1, c0 + j + 1)] = cell
                for j, cm in enumerate(d.get("columnMetadata") or []):
                    ent["colpx"][c0 + j + 1] = cm.get("pixelSize")
                    ent["colhid"][c0 + j + 1] = bool(cm.get("hiddenByUser"))
                for i, rm in enumerate(d.get("rowMetadata") or []):
                    ent["rowpx"][r0 + i + 1] = rm.get("pixelSize")
                    ent["rowhid"][r0 + i + 1] = bool(rm.get("hiddenByUser"))

    def sheet(self, name):
        ent = self.sheets.get(name)
        if not ent:
            raise Skip("シートが読めない")
        return ent

    @staticmethod
    def value_text(cell):
        v = (cell or {}).get("userEnteredValue") or {}
        for k in ("stringValue", "numberValue", "boolValue", "formulaValue"):
            if k in v:
                x = v[k]
                if k == "numberValue" and float(x).is_integer():
                    x = int(x)
                return str(x)
        return ""

    @staticmethod
    def display_text(cell):
        """formattedValue があれば表示文字列（日付など）を優先して返す。"""
        if isinstance(cell, dict) and cell.get("formattedValue") is not None:
            return str(cell["formattedValue"])
        return Snapshot.value_text(cell)


class DirectRunner:
    def __init__(self, mgr):
        self.mgr = mgr

    # ------------------------------------------------------------ 鍵・通信
    def _token(self, st, fresh=False):
        tk = st.get("direct_token") or {}
        if not fresh:
            with _TOK_LOCK:
                if tk.get("token") and tk.get("until", 0) > _TOK["until"]:
                    _TOK["token"], _TOK["until"] = tk["token"], tk["until"]     # 前のプロセスが取った鍵を引き継ぐ
                tok, until = _TOK["token"], _TOK["until"]
            if tok and time.time() < until:
                st["direct_token"] = {"token": tok, "until": until}
                _ensure_keeper(self.mgr)     # 切れる前に裏で取り直す
                return tok
        tok = _fetch_token(self.mgr)
        cur = self.mgr._load()     # _post がエンジンを入れ直していたら、その記録を手元の st にも写す（古い st で上書きしない）
        for k in ("engine_sid", "engine_url", "engine_deploy_id", "engine_ver"):
            if k in cur:
                st[k] = cur[k]
        with _TOK_LOCK:
            st["direct_token"] = {"token": tok, "until": _TOK["until"]}
        _ensure_keeper(self.mgr)
        return tok

    def _call(self, st, method, url, **kw):
        cli = getattr(self.mgr, "client", None)
        sess = getattr(cli, "session", None)
        if sess is None:
            raise Skip("HTTP session なし")
        if method != "GET":
            self.mgr._diag_pref = None   # 書いたら、まとめ読みした健診の材料も古い
        memo = getattr(self.mgr, "_look_memo", None)
        if method != "GET" and isinstance(memo, dict):
            memo.clear()      # 書いたら、覚えた表の読みは古い
        gkey = None
        if method == "GET" and isinstance(memo, dict):
            # 同じ頼みの中で同じ範囲を何度も読まない（先撃ち・撃つ前・気づき・前→後が同じ A1:Z60 を読んでいた。
            # Sheets API は 1 分 60 回までなので、続けて撃つと上限で 30 秒以上待たされていた）
            gkey = _memo_key(url, kw.get("params"))
            hit = memo.get(gkey)
            if hit and time.time() - hit[0] < 20:
                return copy.deepcopy(hit[1])
        waited, fresh = 0.0, False
        for attempt in range(8):
            h = {"Authorization": "Bearer " + self._token(st, fresh=fresh)}
            if "json" in kw:
                h["Content-Type"] = "application/json"
            r = sess.request(method, url, headers=h, timeout=30, **kw)
            if r.status_code == 401 and not fresh:
                fresh = True
                continue
            if r.status_code == 429 and waited < 40:
                # 1 分あたりの読み書きの上限（Sheets API は 1 人 60 回/分）。断られた要求は何も書いていないので、待って撃ち直す
                import time as _t
                w = min(2 ** attempt, 10)
                _t.sleep(w)
                waited += w
                continue
            if r.status_code == 403 and "SERVICE_DISABLED" in r.text:
                st["direct_off"] = "Sheets API が止められている"
                raise Skip("Sheets API が止められている")
            if r.status_code != 200:
                raise DirectError(f"HTTP {r.status_code}: {r.text[:200]}")
            data = r.json()
            if gkey is not None:
                memo[gkey] = (time.time(), copy.deepcopy(data))
            return data
        raise DirectError("鍵が通らない")

    def _get(self, st, sid, ranges, extra_fields=""):
        params = [("ranges", r) for r in ranges] + [("fields", _FULL_FIELDS)]
        return Snapshot(self._call(st, "GET", SHEETS + sid, params=params))

    def _post_batch_with_after(self, st, sid, requests_list, response_ranges):
        """batchUpdate の応答に updatedSpreadsheet を含め、書き込みと読み直しを 1 往復で済ませる。
        1.8MB を超える場合のみ安全にチャンク分割し、最後のチャンクで updatedSpreadsheet を受け取る。
        試験の偽通信などで updatedSpreadsheet が返らないときは None を返し、従来の GET へ回す"""
        chunks = chunk_batch_requests(requests_list)
        if not chunks:
            return None
        sent = 0
        try:
            for chunk in chunks[:-1]:
                self._call(st, "POST", SHEETS + sid + ":batchUpdate", json={"requests": chunk})
                sent += 1
            last_chunk = chunks[-1]
            if not response_ranges:
                self._call(st, "POST", SHEETS + sid + ":batchUpdate", json={"requests": last_chunk})
                return None
            body = {
                "requests": last_chunk,
                "includeSpreadsheetInResponse": True,
                "responseRanges": list(response_ranges),
                "responseIncludeGridData": True,
            }
            params = [("fields", f"replies,updatedSpreadsheet({_FULL_FIELDS})")]
            resp = self._call(st, "POST", SHEETS + sid + ":batchUpdate", params=params, json=body)
            if isinstance(resp, dict) and isinstance(resp.get("updatedSpreadsheet"), dict):
                return Snapshot(resp["updatedSpreadsheet"])
            return None
        except Exception as e:
            if sent > 0:
                raise PartialBatchWriteError(
                    f"分割送信の {sent + 1}/{len(chunks)} 発目で通信失敗: {e}",
                    sent=sent, total=len(chunks), cause=e, sent_chunks=chunks[:sent],
                ) from e
            raise

    def _recover_partial_batch_write(self, st, tgt, out_t, sheet, out, touched, after_ranges, wrote, pe):
        """分割 batchUpdate の途中失敗時: 二重実行を防ぎ、undo で自動ロールバックを試みる。
        ロールバック自体も通信失敗した場合は台帳に D番号 を残し、復旧後に ws_undo で戻せるようにする"""
        undo_reqs = build_partial_undo_requests(out, getattr(pe, "sent_chunks", None))
        rolled_back = False
        rb_err = ""
        if undo_reqs:
            try:
                for u_chunk in chunk_batch_requests(undo_reqs):
                    self._call(st, "POST", SHEETS + tgt["id"] + ":batchUpdate", json={"requests": u_chunk})
                rolled_back = True
            except Exception as e_rb:
                rb_err = str(e_rb)[:160]
        if rolled_back:
            msg = f"{pe}（1〜{pe.sent}発目を自動ロールバックして元に戻しました）"
            st["direct_last_skip"] = msg[:200]
            return {"ok": False, "partial_write": True, "rolled_back": True, "target": out_t,
                    "error": msg, "direct": True, "script_fast": True}
        backup_id = 0
        if undo_reqs:
            led = st.setdefault("direct_ledger", [])
            n = (max([x["n"] for x in led], default=0) + 1)
            led.append({
                "n": n, "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "ts": time.time(),
                "id": tgt["id"], "name": tgt.get("name", ""), "sheet": sheet,
                "what": f"script(分割途中失敗の控え): {pe.sent}/{pe.total}",
                "undo": undo_reqs, "touched": touched, "fp": None, "ranges": after_ranges, "shape": wrote,
            })
            del led[:-LEDGER_KEEP]
            backup_id = f"D{n}"
        msg = f"{pe}（自動ロールバック失敗: {rb_err}。" + (f"復旧後に ws_undo(backup='{backup_id}', ok=True) で元に戻せます）" if backup_id else "）")
        st["direct_last_skip"] = msg[:200]
        return {"ok": False, "partial_write": True, "rolled_back": False, "backup": backup_id,
                "target": out_t, "error": msg, "direct": True, "script_fast": True}

    def _before(self, st, tgt, sheet, ranges, allow_light=True):
        """撃つ前の読み。同じ呼び出しで先撃ちが今のシートの A1:Z60 を読んでいて、読む範囲がその中に収まれば使い回す"""
        lf = (getattr(self.mgr, "_light_full", None) or getattr(self.mgr, "_light_seen", None)) if allow_light else None
        if lf and lf[0] == tgt.get("id") and lf[1] == sheet:
            ok_all = True
            for rg in ranges:
                m = re.fullmatch(r"(?:'((?:[^']|'')*)'|([^!]+))!(.+)", rg)
                if not m or (m.group(1) or m.group(2)).replace("''", "'") != sheet:
                    ok_all = False
                    break
                try:
                    r1, c1, r2, c2 = parse_a1(m.group(3))
                except Exception:
                    ok_all = False
                    break
                if r2 > 60 or c2 > 26:
                    ok_all = False
                    break
            if ok_all:
                return lf[2]["snap"]
        return self._get(st, tgt["id"], ranges)

    # ------------------------------------------------------------ 場所を決める
    @staticmethod
    def _table_rows(tb):
        m = re.fullmatch(r"([0-9]+)-([0-9]+)", str(tb.get("data") or ""))
        if not m:
            raise Skip("表の形")
        return int(m.group(1)), int(m.group(2))

    @staticmethod
    def _col_of(tb, ref):
        s = str(ref).strip()
        names = [c.get("name") for c in tb.get("columns") or []]
        if s in names:
            return col_num(tb["columns"][names.index(s)]["col"])
        m = re.fullmatch(r"([A-Za-z]{1,3})列?", s)
        if m:
            return col_num(m.group(1))
        raise Skip("列が分からない")

    def _place(self, op, tb):
        """format・bg.clear の場所（title は読みの後で決めるので 'title' を返す）"""
        if op.get("header"):
            if not tb:
                raise Skip("表が無い")
            h_end = tb["header_row"] + max(1, int(tb.get("header_rows") or 1)) - 1
            return (tb["header_row"], col_num(tb["first_col"]), h_end, col_num(tb["last_col"]))
        if op.get("title"):
            return "title"
        if op.get("col"):
            if not tb:
                raise Skip("表が無い")
            c = self._col_of(tb, op["col"])
            f, l = self._table_rows(tb)
            return (f, c, tb.get("total_row") or l, c)
        if op.get("range"):
            return parse_a1(op["range"])
        raise Skip("場所が無い")

    @staticmethod
    def _title_place(ent, tb, op=None):
        """エンジンの titleRange_ と同じ: 見出しの上の行で、最初に中身のあるセル（結合していれば結合の範囲、未結合 1 セルなら表の横幅帯へ拡張）"""
        limit = (tb["header_row"] - 1) if tb else 0
        if limit < 1:
            raise Skip("タイトルの行が無い")
        width = col_num(tb["last_col"])
        first_col = col_num(tb["first_col"])
        for r in range(1, limit + 1):
            for c in range(1, width + 1):
                if Snapshot.value_text(ent["cells"].get((r, c))):
                    for m in ent["merges"]:
                        if m["startRowIndex"] + 1 <= r <= m["endRowIndex"] and m["startColumnIndex"] + 1 <= c <= m["endColumnIndex"]:
                            return (m["startRowIndex"] + 1, m["startColumnIndex"] + 1, m["endRowIndex"], m["endColumnIndex"]), False
                    if op and op.get("shelf") == "format" and op.get("merge") is None:
                        filled = sum(1 for cc in range(min(c, first_col), width + 1) if Snapshot.value_text(ent["cells"].get((r, cc))))
                        if filled <= 1 and width > min(c, first_col):
                            return (r, min(c, first_col), r, width), True
                    return (r, c, r, c), False
        raise Skip("タイトルが見つからない")

    # ------------------------------------------------------------ 命令を組む（撃つ命令と戻す命令）
    def _plan(self, ops, sheet, tb, sheets_known):
        """読む範囲を決める。返すのは (読む範囲のリスト, 組み立ての関数)。組み立ては読みの後に呼ぶ"""
        ranges = set()
        for op in ops:
            if op.get("_new") or op["shelf"] in ("sheet.new", "_raw"):
                continue      # これから作るシートへの手（読む物が無い）
            sh = op.get("sheet") or sheet
            ranges.add(f"{q(sh)}!A1")
            s = op["shelf"]
            if s in ("format", "bg.clear"):
                pl = self._place(op, tb)
                if pl == "title":
                    if not tb or (tb.get("header_row") or 0) <= 1:
                        raise Skip("タイトルの行が無い")
                    ranges.add(f"{q(sh)}!A1:{tb['last_col']}{tb['header_row'] - 1}")
                else:
                    ranges.add(f"{q(sh)}!{a1(*pl)}")
            elif s == "format.negred":
                if op.get("col") or op.get("range"):
                    pl = self._place(op, tb)
                    ranges.add(f"{q(sh)}!{a1(*pl)}")
                elif tb:
                    f, l = self._table_rows(tb)
                    r_end = tb.get("total_row") or l
                    for c_info in tb.get("columns") or []:
                        if c_info.get("number") and not re.fullmatch(r"no\.?|番号|項番|id", str(c_info.get("name") or "").strip(), re.IGNORECASE):
                            ci = col_num(c_info["col"])
                            ranges.add(f"{q(sh)}!{a1(f, ci, r_end, ci)}")
                else:
                    raise Skip("対象範囲が分からない")
            elif s == "font.unify":
                if op.get("all_sheets") or not tb:
                    raise Skip("all_sheets または表無しはエンジンの道へ")
                _, l = self._table_rows(tb)
                r_end = tb.get("total_row") or l
                if r_end * col_num(tb["last_col"]) > 1000:
                    raise Skip("範囲が広いのでエンジンの道へ")
                ranges.add(f"{q(sh)}!A1:{tb['last_col']}{r_end}")
            elif s in ("clear.values", "clear.all"):
                if not op.get("ok") or (s == "clear.values" and op.get("only") == "constants") or not op.get("range"):
                    raise Skip("確認・指定条件のためエンジンの道へ")
                r1, c1, r2, c2 = parse_a1(op["range"])
                if (r2 - r1 + 1) * (c2 - c1 + 1) > 400:
                    raise Skip("範囲が広いのでエンジンの道へ")
                if tb:
                    f, l = self._table_rows(tb)
                    tr_end = tb.get("total_row") or l
                    fc_n, lc_n = col_num(tb["first_col"]), col_num(tb["last_col"])
                    if r1 < tb["header_row"] or r2 > tr_end or c1 < fc_n or c2 > lc_n:
                        raise Skip("表外の広い削除はエンジンの道へ")
                    data_rows = max(1, l - f + 1)
                    if r2 >= f and (min(r2, l) - max(r1, f) + 1) > data_rows / 2:
                        raise Skip("明細の半分超の削除はエンジンの道へ")
                ranges.add(f"{q(sh)}!{a1(r1, c1, r2, c2)}")
            elif s == "clear.format":
                if not op.get("range"):
                    raise Skip("range が要る")
                r1, c1, r2, c2 = parse_a1(op["range"])
                if (r2 - r1 + 1) * (c2 - c1 + 1) > 400:
                    raise Skip("範囲が広いのでエンジンの道へ")
                ranges.add(f"{q(sh)}!{a1(r1, c1, r2, c2)}")
            elif s == "sort":
                if op.get("where") or op.get("filter") or not tb:
                    raise Skip("where/filter/表無しはエンジンの道へ")
                if not (op.get("cols") or op.get("col")):
                    raise Skip("列が要る")
                f, l = self._table_rows(tb)
                if l - f + 1 > 500:
                    raise Skip("行数が多いためエンジンの道へ")
                ranges.add(f"{q(sh)}!{tb['first_col']}{f}:{tb['last_col']}{l}")
            elif s in ("rows.insert", "cols.insert"):
                if op.get("at") in (None, ""):
                    raise Skip("at が要る")
                cnt = int(op.get("count") or 1)
                if cnt < 1 or cnt > 50:
                    raise Skip("count 範囲外")
                if s == "cols.insert" and tb:
                    f_row, l_row = self._table_rows(tb)
                    end_r = max(l_row, int(tb.get("total_row") or 0))
                    if end_r >= f_row and (end_r - f_row + 1) <= 500:
                        ranges.add(f"{q(sh)}!{tb['first_col']}{f_row}:{tb['last_col']}{end_r}")
            elif s == "cf.clear":
                pass
            elif s == "width":
                if op.get("all_sheets") or op.get("auto_rows"):
                    raise Skip("all_sheets / auto_rows はエンジンの道へ")
                for k in list((op.get("cols") or {}).keys()) + ([op["col"]] if op.get("col") and op.get("width") else []) + list(op.get("auto") or []):
                    c = self._col_of(tb, k) if tb else col_num(k)
                    if not c:
                        raise Skip("列が分からない")
                    ranges.add(f"{q(sh)}!{col_letter(c)}1")
                for k in (op.get("rows") or {}):
                    ranges.add(f"{q(sh)}!A{int(k)}")
            elif s in ("rows.hide", "rows.show"):
                r1, r2 = int(op.get("from") or op.get("row") or 0), int(op.get("to") or op.get("from") or op.get("row") or 0)
                if r1 < 1 or r2 < r1:
                    raise Skip("行番号が要る")
                ranges.add(f"{q(sh)}!A{r1}:A{r2}")
            elif s in ("cols.hide", "cols.show"):
                raw = op.get("cols") if isinstance(op.get("cols"), list) else ([op["col"]] if op.get("col") is not None else [])
                if not raw:
                    raise Skip("列が要る")
                for k in raw:
                    c = self._col_of(tb, k) if tb else col_num(k)
                    if not c:
                        raise Skip("列が分からない")
                    ranges.add(f"{q(sh)}!{col_letter(c)}1")
            elif s == "note.set":
                has = False
                if isinstance(op.get("cells"), dict) and op["cells"]:
                    for k in op["cells"]:
                        parse_a1(k)
                        ranges.add(f"{q(sh)}!{k}")
                        has = True
                if op.get("cell") and op.get("text") is not None:
                    parse_a1(op["cell"])
                    ranges.add(f"{q(sh)}!{op['cell']}")
                    has = True
                if not has:
                    raise Skip("note.set の指定が無い")
            elif s == "note.clear":
                if op.get("range"):
                    r1, c1, r2, c2 = parse_a1(op["range"])
                elif tb:
                    _, l = self._table_rows(tb)
                    r1, c1, r2, c2 = 1, 1, max(tb.get("total_row") or l, l), col_num(tb["last_col"])
                else:
                    raise Skip("範囲が無い")
                ranges.add(f"{q(sh)}!{a1(r1, c1, r2, c2)}")
            elif s == "write":
                if op.get("tsv") is not None or not isinstance(op.get("cells"), dict) or not op["cells"]:
                    raise Skip("write は cells だけ")
                for k in op["cells"]:
                    parse_a1(k)
                    ranges.add(f"{q(sh)}!{k}")
            elif s == "cf.add":
                if not op.get("range") or not op.get("when"):
                    raise Skip("range と when が要る")
                parse_a1(op["range"])
            elif s in ("fmt.copy", "copy.format"):
                fr_s, to_s = str(op.get("from") or ""), str(op.get("to") or "")
                if not fr_s or not to_s or "!" in fr_s or "!" in to_s:
                    raise Skip("シート跨ぎ・範囲省略はエンジンの道へ")
                fr1, fc1, fr2, fc2 = parse_a1(fr_s)
                tr1, tc1, tr2, tc2 = parse_a1(to_s)
                if s == "fmt.copy" and (fr2 - fr1, fc2 - fc1) != (tr2 - tr1, tc2 - tc1):
                    raise Skip("写しの大きさが違う")
                if (tr2 - tr1 + 1) * (tc2 - tc1 + 1) > 1000:
                    raise Skip("貼付先が広いためエンジンの道へ")
                ranges.add(f"{q(sh)}!{a1(tr1, tc1, tr2, tc2)}")
            elif s in ("sheet.rename", "sheet.hide", "sheet.color"):
                if op.get("name"):
                    ranges.add(f"{q(op['name'])}!A1")
            elif s == "sheet.show":
                if op.get("name"):
                    ranges.add(f"{q(op['name'])}!A1")
                else:
                    for n in sheets_known or []:
                        ranges.add(f"{q(n)}!A1")
            elif s == "filter.where":
                if not tb or not op.get("col"):
                    raise Skip("表と列が要る")
                f_r, l_r = self._table_rows(tb)
                if l_r - f_r + 1 > 500:
                    raise Skip("行数が多いためエンジンの道へ")
                ci_w = self._col_of(tb, op["col"])
                if not ci_w:
                    raise Skip("列が分からない")
                ranges.add(f"{q(sh)}!{col_letter(ci_w)}{f_r}:{col_letter(ci_w)}{l_r}")
            elif s == "filter.on":
                if op.get("range"):
                    ranges.add(f"{q(sh)}!{op['range']}")
            elif s == "validation.list":
                if not op.get("range") or (not op.get("items") and not op.get("from")):
                    raise Skip("validation.list の指定が足りない")
                rg_str = str(op["range"]).strip()
                if "!" in rg_str:
                    raise Skip("別シート指定はエンジンの道へ")
                r1, c1, r2, c2 = parse_a1(rg_str)
                ranges.add(f"{q(sh)}!{a1(r1, c1, r2, c2)}")
            elif s == "checkbox.toggle":
                rg_str = str(op.get("range") or "").strip()
                if not rg_str or "!" in rg_str:
                    raise Skip("checkbox.toggle の範囲不正はエンジンの道へ")
                r1, c1, r2, c2 = parse_a1(rg_str)
                if (r2 - r1 + 1) * (c2 - c1 + 1) > 2000:
                    raise Skip("範囲が広いためエンジンの道へ")
                ranges.add(f"{q(sh)}!{a1(r1, c1, r2, c2)}")
            elif s == "validation.clear" or s in ("checkbox", "validation.number", "validation.date"):
                if not op.get("range"):
                    raise Skip("range が要る")
                rg_str = str(op["range"]).strip()
                if "!" in rg_str:
                    raise Skip("別シート指定はエンジンの道へ")
                r1, c1, r2, c2 = parse_a1(rg_str)
                ranges.add(f"{q(sh)}!{a1(r1, c1, r2, c2)}")
            elif s == "sheet.add":
                if op.get("rename") or op.get("move") or op.get("before") or not op.get("name"):
                    raise Skip("複雑な sheet.add はエンジンの道へ")
                nm_add = str(op["name"]).strip()
                if not nm_add or nm_add in (sheets_known or []):
                    raise Skip("既存シートまたは名前空はエンジンの道へ")
            elif s == "sheet.copy":
                if op.get("before") or not op.get("name") or not op.get("as"):
                    raise Skip("before または名前省略の sheet.copy はエンジンの道へ")
                src_nm = str(op["name"]).strip()
                as_nm = str(op["as"]).strip()
                if not as_nm or as_nm in (sheets_known or []):
                    raise Skip("コピー先名不正または重複はエンジンの道へ")
                ranges.add(f"{q(src_nm)}!A1")
            elif s == "sheet.move":
                nm_mv = str(op.get("name") or sh).strip()
                if not nm_mv or op.get("index") is None:
                    raise Skip("sheet.move の引数不足")
                if sheets_known and nm_mv not in sheets_known:
                    raise Skip("対象シート不明のためエンジンの道へ")
                pass
            elif s in ("banding.add", "banding.remove"):
                if op.get("range"):
                    r1, c1, r2, c2 = parse_a1(op["range"])
                    ranges.add(f"{q(sh)}!{a1(r1, c1, r2, c2)}")
                elif tb:
                    f, l = self._table_rows(tb)
                    r_end = tb.get("total_row") or l
                    ranges.add(f"{q(sh)}!{tb['first_col']}{tb['header_row']}:{tb['last_col']}{r_end}")
                else:
                    raise Skip("範囲が分からない")
            elif s in ("freeze", "unfreeze", "filter.off", "sheet.gridlines"):
                if s == "sheet.gridlines" and op.get("all_sheets"):
                    raise Skip("all_sheets はエンジンの道へ")
                pass
            else:
                raise Skip("直接の道に無い棚")
        if tb:   # 覚えている表の形が今と同じかを確かめる見出しの行（2 段見出しは 2 段とも）
            ranges.add(f"{q(sheet)}!{tb['first_col']}{tb['header_row']}:{tb['last_col']}{int(tb['header_row']) + int(tb.get('header_rows') or 1) - 1}")
        return sorted(ranges)

    @staticmethod
    def _rgb_eq(c1, c2, tol=0.03):
        if not isinstance(c1, dict) or not isinstance(c2, dict):
            return False
        for k in ("red", "green", "blue"):
            if abs(float(c1.get(k, 0.0) or 0.0) - float(c2.get(k, 0.0) or 0.0)) > tol:
                return False
        return True

    @classmethod
    def _format_already_applied(cls, ent, r1, c1, r2, c2, op, title_band):
        """対象範囲の全セルに op で指定された書式がすでに当たっているか判定する。"""
        if op.get("borders") is not None or op.get("merge") is not None or op.get("size_delta") is not None:
            return False
        checked = False
        cells = ent.get("cells") or {}
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                cell = cells.get((r, c)) or {}
                ef = cell.get("effectiveFormat") or {}
                uf = cell.get("userEnteredFormat") or {}
                if not ef and not uf:
                    return False
                if op.get("bg") is not None:
                    checked = True
                    want = rgb(op["bg"])
                    cur_bg = ((ef.get("backgroundColorStyle") or {}).get("rgbColor")) or ef.get("backgroundColor")
                    if want is None:
                        if uf.get("backgroundColorStyle") or uf.get("backgroundColor"):
                            return False
                    elif not cls._rgb_eq(want, cur_bg):
                        return False
                if op.get("bold") is not None:
                    checked = True
                    if bool(op["bold"]) != bool((ef.get("textFormat") or {}).get("bold", False)):
                        return False
                if op.get("italic") is not None:
                    checked = True
                    if bool(op["italic"]) != bool((ef.get("textFormat") or {}).get("italic", False)):
                        return False
                if op.get("color") is not None:
                    checked = True
                    want_c = rgb(op["color"])
                    cur_c = ((ef.get("textFormat") or {}).get("foregroundColorStyle") or {}).get("rgbColor") or (ef.get("textFormat") or {}).get("foregroundColor")
                    if want_c is not None and not cls._rgb_eq(want_c, cur_c):
                        return False
                if op.get("size") is not None:
                    checked = True
                    if int(op["size"]) != int((ef.get("textFormat") or {}).get("fontSize") or 10):
                        return False
                if op.get("font") is not None:
                    checked = True
                    if str(op["font"]).lower() != str((ef.get("textFormat") or {}).get("fontFamily") or "").lower():
                        return False
                if op.get("number_format") is not None:
                    checked = True
                    if str(op["number_format"]) != str((ef.get("numberFormat") or {}).get("pattern") or ""):
                        return False
                if op.get("align") is not None:
                    checked = True
                    al = str(op["align"]).upper()
                    if title_band and al in ("CENTER", "MIDDLE", "RIGHT"):
                        al = "LEFT"
                    want_al = "CENTER" if al == "MIDDLE" else al
                    if want_al != str(ef.get("horizontalAlignment") or "").upper():
                        return False
                if op.get("valign") is not None:
                    checked = True
                    va = str(op["valign"]).upper()
                    want_va = "MIDDLE" if va == "CENTER" else va
                    if want_va != str(ef.get("verticalAlignment") or "").upper():
                        return False
                if op.get("wrap") is not None:
                    checked = True
                    want_w = "WRAP" if op["wrap"] else "OVERFLOW_CELL"
                    if want_w != str(ef.get("wrapStrategy") or "").upper():
                        return False
        return checked

    def _build(self, ops, sheet, tb, snap):
        req, undo, changed, touched, already = [], [], [], [], []
        self._cf_added = {}

        def area(shname, r1, c1, r2, c2):
            touched.append((shname, r1, c1, r2, c2))

        for op in ops:
            s = op["shelf"]
            shn = op.get("sheet") or sheet
            if s == "sheet.new":
                req.append({"addSheet": {"properties": {"sheetId": op["sheet_id"], "title": op["name"], "index": op["index"]}}})
                undo.append({"deleteSheet": {"sheetId": op["sheet_id"]}})     # 戻しは最後にシートごと消す
                continue
            if s == "sheet.add":
                used_sids = {int(v["props"]["sheetId"]) for v in snap.sheets.values() if v.get("props") and v["props"].get("sheetId") is not None}
                new_sid = (int(time.time() * 1000) % 100000000) + 1000000
                while new_sid in used_sids:
                    new_sid += 1
                used_sids.add(new_sid)
                nm_add = str(op["name"]).strip()
                req.append({"addSheet": {"properties": {"sheetId": new_sid, "title": nm_add, "index": len(snap.sheets)}}})
                undo.append({"deleteSheet": {"sheetId": new_sid}})
                changed.append(f"{nm_add}! シートを追加")
                continue
            if s == "sheet.copy":
                src_ent = snap.sheet(str(op["name"]).strip())
                src_sid = src_ent["props"]["sheetId"]
                used_sids = {int(v["props"]["sheetId"]) for v in snap.sheets.values() if v.get("props") and v["props"].get("sheetId") is not None}
                new_sid = (int(time.time() * 1000) % 100000000) + 2000000
                while new_sid in used_sids:
                    new_sid += 1
                as_nm = str(op["as"]).strip()
                req.append({"duplicateSheet": {"sourceSheetId": src_sid, "insertSheetIndex": len(snap.sheets), "newSheetId": new_sid, "newSheetName": as_nm}})
                undo.append({"deleteSheet": {"sheetId": new_sid}})
                changed.append(f"{as_nm}! シート「{op['name']}」を複製（名前: {as_nm}）")
                continue
            if s == "sheet.move":
                nm_mv = str(op.get("name") or shn).strip()
                ent_mv = snap.sheet(nm_mv)
                sid_mv = ent_mv["props"]["sheetId"]
                old_idx = int(ent_mv["props"].get("index", 0))
                total_sh = max(1, len(snap.sheets))
                new_idx = max(0, min(total_sh - 1, int(op["index"]) - 1))
                if new_idx == old_idx:
                    already.append(f"{nm_mv}!（すでに {new_idx + 1} 番目）")
                    continue
                req.append({"updateSheetProperties": {"properties": {"sheetId": sid_mv, "index": new_idx}, "fields": "index"}})
                undo.insert(0, {"updateSheetProperties": {"properties": {"sheetId": sid_mv, "index": old_idx}, "fields": "index"}})
                area(nm_mv, 0, 0, 0, 0)
                changed.append(f"{nm_mv}! シートの順番を {new_idx + 1} 番目へ移動")
                continue
            if s == "_raw":
                req.extend(op["requests"])
                undo[0:0] = list(op.get("undo") or [])
                for t_ in op.get("touch") or []:
                    area(*t_)
                if op.get("said"):
                    changed.append(op["said"])
                continue
            if s == "write" and op.get("_new"):
                for k in op["cells"]:
                    r1, c1, _, _ = parse_a1(k)
                    area(shn, r1, c1, r1, c1)
                req.append({"_values": {shn: op["cells"]}})
                continue
            ent = snap.sheet(shn)
            sid = ent["props"]["sheetId"]
            if s in ("format", "bg.clear"):
                pl = self._place(op, tb)
                if pl == "title":
                    (r1, c1, r2, c2), title_band = self._title_place(ent, tb, op)
                else:
                    (r1, c1, r2, c2), title_band = pl, False
                if s == "format" and self._format_already_applied(ent, r1, c1, r2, c2, op, title_band):
                    already.append(f"{shn}!{a1(r1, c1, r2, c2)}")
                    continue
                g = grid(sid, r1, c1, r2, c2)
                cf, tf, fields, did = {}, {}, [], []
                if s == "bg.clear" or (op.get("bg") is not None and rgb(op["bg"]) is None):
                    fields.append("userEnteredFormat.backgroundColorStyle"); did.append("背景色なし" if s == "bg.clear" else "bg")
                elif op.get("bg") is not None:
                    cf["backgroundColorStyle"] = {"rgbColor": rgb(op["bg"])}; fields.append("userEnteredFormat.backgroundColorStyle"); did.append("bg")
                if s == "format":
                    if op.get("bold") is not None:
                        tf["bold"] = bool(op["bold"]); fields.append("userEnteredFormat.textFormat.bold"); did.append("bold")
                    if op.get("italic") is not None:
                        tf["italic"] = bool(op["italic"]); fields.append("userEnteredFormat.textFormat.italic"); did.append("italic")
                    if op.get("color") is not None:
                        c = rgb(op["color"])
                        if c is not None:
                            tf["foregroundColorStyle"] = {"rgbColor": c}
                        fields.append("userEnteredFormat.textFormat.foregroundColorStyle"); did.append("color")
                    if op.get("size_delta") is not None:
                        raise Skip("size_delta")
                    if op.get("size") is not None:
                        tf["fontSize"] = int(op["size"]); fields.append("userEnteredFormat.textFormat.fontSize"); did.append("size")
                    if op.get("font") is not None:
                        tf["fontFamily"] = str(op["font"]); fields.append("userEnteredFormat.textFormat.fontFamily"); did.append("font")
                    if op.get("number_format") is not None:
                        pat = str(op["number_format"])
                        cf["numberFormat"] = {"type": infer_number_format_type(pat), "pattern": pat}; fields.append("userEnteredFormat.numberFormat"); did.append("number_format")
                    if op.get("align") is not None:
                        al = str(op["align"]).upper()
                        if title_band and al in ("CENTER", "MIDDLE", "RIGHT"):
                            al = "LEFT"
                        cf["horizontalAlignment"] = "CENTER" if al == "MIDDLE" else al; fields.append("userEnteredFormat.horizontalAlignment"); did.append("align")
                    if op.get("valign") is not None:
                        va = str(op["valign"]).upper()
                        cf["verticalAlignment"] = "MIDDLE" if va == "CENTER" else va; fields.append("userEnteredFormat.verticalAlignment"); did.append("valign")
                    if op.get("wrap") is not None:
                        cf["wrapStrategy"] = "WRAP" if op["wrap"] else "OVERFLOW_CELL"; fields.append("userEnteredFormat.wrapStrategy"); did.append("wrap")
                if tf:
                    cf["textFormat"] = tf
                if op.get("borders") is not None:
                    fields_b = True
                else:
                    fields_b = False
                if fields:
                    req.append({"repeatCell": {"range": g, "cell": {"userEnteredFormat": cf}, "fields": ",".join(fields)}})
                if fields or fields_b:
                    rows = [{"values": [{"userEnteredFormat": clean_format((ent["cells"].get((r, c)) or {}).get("userEnteredFormat"))}
                                        for c in range(c1, c2 + 1)]} for r in range(r1, r2 + 1)]
                    mask = list(fields) + (["userEnteredFormat.borders"] if fields_b else [])
                    undo.insert(0, {"updateCells": {"range": g, "rows": rows, "fields": ",".join(mask)}})
                if fields_b:
                    v = op["borders"]
                    on = {"style": "SOLID", "width": 1, "colorStyle": {"rgbColor": BORDER_COLOR}}
                    off = {"style": "NONE"}
                    if v in (False, "none", "なし", "false"):
                        b = dict(top=off, bottom=off, left=off, right=off, innerHorizontal=off, innerVertical=off)
                    elif v == "outer":
                        b = dict(top=on, bottom=on, left=on, right=on)
                    else:
                        b = dict(top=on, bottom=on, left=on, right=on, innerHorizontal=on, innerVertical=on)
                    req.append({"updateBorders": dict(range=g, **b)}); did.append("borders")
                if op.get("merge") is not None:
                    prior = [m for m in ent["merges"] if _intersects(m, r1, c1, r2, c2)]
                    if op["merge"]:
                        req.append({"mergeCells": {"range": g, "mergeType": "MERGE_ALL"}}); did.append("merge")
                        undo.insert(0, {"unmergeCells": {"range": g}})
                        for m in prior:
                            undo.insert(1, {"mergeCells": {"range": m, "mergeType": "MERGE_ALL"}})
                    else:
                        req.append({"unmergeCells": {"range": g}}); did.append("merge")
                        for m in prior:
                            undo.insert(0, {"mergeCells": {"range": m, "mergeType": "MERGE_ALL"}})
                if not did:
                    raise Skip("書式の指定が無い")
                area(shn, r1, c1, r2, c2)
                changed.append(f"{shn}!{a1(r1, c1, r2, c2)} {'・'.join(did)}")
            elif s in ("freeze", "unfreeze"):
                gp = ent["props"].get("gridProperties") or {}
                fr = 0 if s == "unfreeze" else int(op.get("rows", 1) if op.get("rows") is not None else 1)
                fc = 0 if s == "unfreeze" else int(op.get("cols", 0) if op.get("cols") is not None else 0)
                if fr > 0 or fc > 0:
                    for m in (ent.get("merges") or []):
                        if fr > 0 and m.get("startRowIndex", 0) < fr < m.get("endRowIndex", 0):
                            raise Skip("結合を跨ぐ行の固定")
                        if fc > 0 and m.get("startColumnIndex", 0) < fc < m.get("endColumnIndex", 0):
                            raise Skip("結合を跨ぐ列の固定")
                f = "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"
                req.append({"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": fr, "frozenColumnCount": fc}}, "fields": f}})
                undo.insert(0, {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {
                    "frozenRowCount": gp.get("frozenRowCount", 0), "frozenColumnCount": gp.get("frozenColumnCount", 0)}}, "fields": f}})
                area(shn, 0, 0, 0, 0)
                changed.append(f"{shn}!" + ("固定を解除" if s == "unfreeze" else f"行固定: {fr}、列固定: {fc}"))
            elif s == "width":
                did = []
                pairs = [(k, w) for k, w in (op.get("cols") or {}).items()]
                if op.get("col") and op.get("width"):
                    pairs.append((op["col"], op["width"]))
                for k, w in pairs:
                    c = self._col_of(tb, k) if tb else col_num(k)
                    req.append({"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": c - 1, "endIndex": c},
                                                              "properties": {"pixelSize": int(w)}, "fields": "pixelSize"}})
                    did.append(f"{k}列")
                for k in op.get("auto") or []:
                    c = self._col_of(tb, k) if tb else col_num(k)
                    req.append({"autoResizeDimensions": {"dimensions": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": c - 1, "endIndex": c}}})
                    did.append(f"{k}列(自動)")
                    pairs.append((k, None))
                for k, _ in pairs:
                    c = self._col_of(tb, k) if tb else col_num(k)
                    px = ent["colpx"].get(c)
                    if not px:
                        raise Skip("前の幅が読めない")
                    undo.insert(0, {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": c - 1, "endIndex": c},
                                                                  "properties": {"pixelSize": px}, "fields": "pixelSize"}})
                for k, h in (op.get("rows") or {}).items():
                    r = int(k)
                    px = ent["rowpx"].get(r)
                    if not px:
                        raise Skip("前の高さが読めない")
                    req.append({"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": r - 1, "endIndex": r},
                                                              "properties": {"pixelSize": int(h)}, "fields": "pixelSize"}})
                    undo.insert(0, {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": r - 1, "endIndex": r},
                                                                  "properties": {"pixelSize": px}, "fields": "pixelSize"}})
                    did.append(f"{k}行")
                if not did:
                    raise Skip("幅の指定が無い")
                area(shn, 0, 0, 0, 0)
                changed.append(f"{shn}!{'・'.join(did)} 幅・高さを変更")
            elif s == "cf.add":
                if not lower_pin_ok("cf.add"):
                    raise Skip("エンジンの cf.add が書き換わった（直の道の写しが古い）")
                r1, c1, r2, c2 = parse_a1(op["range"])
                w = str(op["when"]).lower()
                val = "" if op.get("value") is None else str(op["value"])
                clean = val.replace(",", "").strip()
                try:
                    is_num = clean != "" and float(clean) == float(clean)
                except ValueError:
                    is_num = False
                if w == "between" or (not is_num and w in ("gt", "ge", "lt", "le", "eq", "ne") and re.search(r"\d+\s*[/年月\-]|今日|昨日|明日", val)):
                    raise Skip("日付の比べはエンジンの道で")
                a1c = f"{col_letter(c1)}{r1}"
                num = {"gt": "NUMBER_GREATER", "ge": "NUMBER_GREATER_THAN_EQ", "lt": "NUMBER_LESS", "le": "NUMBER_LESS_THAN_EQ"}
                if w in num:
                    if not is_num:
                        raise Skip("数でない比べ")
                    cond = {"type": num[w], "values": [{"userEnteredValue": clean}]}
                elif w == "eq":
                    cond = {"type": "NUMBER_EQ", "values": [{"userEnteredValue": clean}]} if is_num else {"type": "TEXT_EQ", "values": [{"userEnteredValue": val}]}
                elif w == "ne":
                    cond = ({"type": "NUMBER_NOT_EQ", "values": [{"userEnteredValue": clean}]} if is_num else
                            {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f'={a1c}<>"' + val.replace('"', '""') + '"'}]})
                elif w == "contains":
                    cond = {"type": "TEXT_CONTAINS", "values": [{"userEnteredValue": val}]}
                elif w == "blank":
                    cond = {"type": "BLANK"}
                elif w == "notblank":
                    cond = {"type": "NOT_BLANK"}
                elif w == "formula":
                    cond = {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": val}]}
                else:
                    raise Skip("知らない when")
                fmt = {}
                if op.get("bg"):
                    fmt["backgroundColor"] = rgb(op["bg"])
                if op.get("color"):
                    fmt.setdefault("textFormat", {})["foregroundColor"] = rgb(op["color"])
                if op.get("bold"):
                    fmt.setdefault("textFormat", {})["bold"] = True
                cf_n = getattr(self, "_cf_added", {})
                idx = len(ent.get("cf_rules") or []) + cf_n.get(shn, 0)
                cf_n[shn] = cf_n.get(shn, 0) + 1
                self._cf_added = cf_n
                req.append({"addConditionalFormatRule": {"rule": {"ranges": [grid(sid, r1, c1, r2, c2)],
                                                                  "booleanRule": {"condition": cond, "format": fmt}}, "index": idx}})
                undo.insert(0, {"deleteConditionalFormatRule": {"sheetId": sid, "index": idx}})
                area(shn, 0, 0, 0, 0)
                changed.append(f"{shn}!{op['range']} 条件付き書式を付与（when: {op['when']}）")
            elif s in ("fmt.copy", "copy.format"):
                fr1, fc1, fr2, fc2 = parse_a1(op["from"])
                tr1, tc1, tr2, tc2 = parse_a1(op["to"])
                rows_u = []
                for r in range(tr1, tr2 + 1):
                    rows_u.append({"values": [{"userEnteredFormat": clean_format((ent["cells"].get((r, c)) or {}).get("userEnteredFormat"))}
                                              for c in range(tc1, tc2 + 1)]})
                undo.insert(0, {"updateCells": {"start": {"sheetId": sid, "rowIndex": tr1 - 1, "columnIndex": tc1 - 1},
                                                "rows": rows_u, "fields": "userEnteredFormat"}})
                req.append({"copyPaste": {"source": grid(sid, fr1, fc1, fr2, fc2), "destination": grid(sid, tr1, tc1, tr2, tc2),
                                          "pasteType": "PASTE_FORMAT", "pasteOrientation": "NORMAL"}})
                area(shn, tr1, tc1, tr2, tc2)
                if s == "copy.format":
                    changed.append(f"{shn}!{a1(tr1, tc1, tr2, tc2)} 書式のみ貼り付け")
            elif s == "write":
                for k, v in op["cells"].items():
                    r1, c1, r2, c2 = parse_a1(k)
                    if (r1, c1) != (r2, c2):
                        raise Skip("write は 1 セルずつ")
                    old = (ent["cells"].get((r1, c1)) or {}).get("userEnteredValue")
                    undo.insert(0, {"updateCells": {"start": {"sheetId": sid, "rowIndex": r1 - 1, "columnIndex": c1 - 1},
                                                    "rows": [{"values": [{"userEnteredValue": old} if old else {}]}], "fields": "userEnteredValue"}})
                    area(shn, r1, c1, r1, c1)
                changed.append(f"{shn}!{'・'.join(op['cells'].keys())} 値・式を書いた")
                req.append({"_values": {shn: op["cells"]}})
            elif s in ("sheet.rename", "sheet.hide", "sheet.color", "sheet.show"):
                names = [op.get("name") or shn] if s != "sheet.show" or op.get("name") else \
                    [n for n, e in snap.sheets.items() if e["props"].get("hidden")]
                if s in ("sheet.rename", "sheet.hide") and not op.get("name"):
                    raise Skip("name が要る")
                for nm in names:
                    e2 = snap.sheet(nm)
                    sid2 = e2["props"]["sheetId"]
                    if s == "sheet.rename":
                        to = str(op.get("to") or "").strip()
                        if not to or to in snap.sheets:
                            raise Skip("名前が空か、もうある")
                        req.append({"updateSheetProperties": {"properties": {"sheetId": sid2, "title": to}, "fields": "title"}})
                        undo.insert(0, {"updateSheetProperties": {"properties": {"sheetId": sid2, "title": nm}, "fields": "title"}})
                        changed.append(f"{nm}!シート名を「{to}」に変更")
                    elif s == "sheet.hide":
                        visible = [n for n, e in snap.sheets.items() if not e["props"].get("hidden")]
                        if visible == [nm]:
                            raise Skip("最後のシート")
                        req.append({"updateSheetProperties": {"properties": {"sheetId": sid2, "hidden": True}, "fields": "hidden"}})
                        undo.insert(0, {"updateSheetProperties": {"properties": {"sheetId": sid2, "hidden": bool(e2['props'].get('hidden'))}, "fields": "hidden"}})
                        changed.append(f"{nm}!シート「{nm}」を非表示に設定")
                    elif s == "sheet.show":
                        req.append({"updateSheetProperties": {"properties": {"sheetId": sid2, "hidden": False}, "fields": "hidden"}})
                        undo.insert(0, {"updateSheetProperties": {"properties": {"sheetId": sid2, "hidden": bool(e2['props'].get('hidden'))}, "fields": "hidden"}})
                        changed.append(f"{nm}!シート「{nm}」を再表示")
                    else:
                        c = rgb(op.get("color"))
                        p = {"sheetId": sid2}
                        if c is not None:
                            p["tabColorStyle"] = {"rgbColor": c}
                        req.append({"updateSheetProperties": {"properties": p, "fields": "tabColorStyle"}})
                        p0 = {"sheetId": sid2}
                        if e2["props"].get("tabColorStyle"):
                            p0["tabColorStyle"] = e2["props"]["tabColorStyle"]
                        undo.insert(0, {"updateSheetProperties": {"properties": p0, "fields": "tabColorStyle"}})
                        changed.append(f"{nm}!タブの色を「{op.get('color')}」に変更")
                    area(nm, 0, 0, 0, 0)
                if s == "sheet.show" and not names:
                    raise Skip("隠したシートが無い")
            elif s == "filter.where":
                if not lower_pin_ok("sort"):
                    raise Skip("エンジンの sort（絞り込みの本体）が書き換わった")
                if int(tb.get("header_rows") or 1) > 1:
                    raise Skip("2 段見出しはエンジンの道で")
                f_r, l_r = self._table_rows(tb)
                c_first, c_last = col_num(tb["first_col"]), col_num(tb["last_col"])
                ci_w = self._col_of(tb, op["col"])
                wh = str(op.get("when") or "").lower()
                wv = op.get("value") if op.get("value") is not None else op.get("equals")
                wvs = "" if wv is None else str(wv)
                wvn = wvs.replace(",", "").strip()
                try:
                    is_n = wvn != "" and float(wvn) == float(wvn)
                except ValueError:
                    is_n = False
                fy = None
                for r in range(f_r, l_r + 1):
                    c0 = ent["cells"].get((r, ci_w)) or {}
                    e0 = c0.get("effectiveValue") or {}
                    if "numberValue" in e0 and (((c0.get("effectiveFormat") or {}).get("numberFormat")) or {}).get("type") in ("DATE", "DATE_TIME"):
                        fy = _low_serial_date(e0["numberValue"]).year
                        break
                    if "stringValue" in e0 and re.match(r"^\s*\d{4}", e0["stringValue"]):
                        d0 = _low_cmp_date(e0["stringValue"], False, 2000)
                        if d0:
                            fy = d0.year
                            break
                if fy is None:
                    from datetime import date as _d
                    fy = _d.today().year
                ref = f"{col_letter(ci_w)}{f_r}"
                de = lambda d: f"DATE({d.year},{d.month},{d.day})"
                d_rng = None
                if wh == "between" and ".." in wvs:
                    d1, d2 = _low_cmp_date(wvs.split("..")[0], False, fy), _low_cmp_date(wvs.split("..")[1], False, fy)
                    d_rng = (min(d1, d2), max(d1, d2)) if d1 and d2 else None
                d_one = _low_cmp_date(wvs, False, fy) if (not is_n and (wh in ("gt", "ge", "lt", "le", "eq", "ne") or (wh == "" and op.get("equals") is not None))) else None
                cf_ = lambda t, v=None: {"type": t, **({"values": [{"userEnteredValue": v}]} if v is not None else {})}
                if wh == "blank":
                    cond = cf_("BLANK")
                elif wh in ("notblank", "not_blank"):
                    cond = cf_("NOT_BLANK")
                elif wh == "contains":
                    cond = cf_("TEXT_CONTAINS", wvs)
                elif wh == "between" and d_rng:
                    cond = cf_("CUSTOM_FORMULA", f"=AND(ISNUMBER({ref}),{ref}>={de(d_rng[0])},{ref}<={de(d_rng[1])})")
                elif d_one:
                    opm = {"gt": ">", "ge": ">=", "lt": "<", "le": "<=", "eq": "=", "ne": "<>"}.get(wh or "eq", "=")
                    cond = cf_("CUSTOM_FORMULA", f"=AND(ISNUMBER({ref}),{ref}{opm}{de(d_one)})")
                elif wh == "ne":
                    if wvs == "":
                        cond = cf_("NOT_BLANK")
                    elif is_n:
                        cond = cf_("NUMBER_NOT_EQ", wvn)
                    else:
                        cond = cf_("CUSTOM_FORMULA", f'={ref}<>"' + wvs.replace('"', '""') + '"')
                elif wh in ("gt", "ge", "lt", "le"):
                    cond = cf_({"gt": "NUMBER_GREATER", "ge": "NUMBER_GREATER_THAN_EQ", "lt": "NUMBER_LESS", "le": "NUMBER_LESS_THAN_EQ"}[wh], wvn)
                elif wh == "eq" or op.get("equals") is not None:
                    cond = cf_("NUMBER_EQ", wvn) if is_n else cf_("TEXT_EQ", wvs)
                else:
                    cond = cf_("NOT_BLANK")
                prev = ent.get("filter")
                g_f = grid(sid, int(tb["header_row"]), c_first, l_r, c_last)
                req.append({"setBasicFilter": {"filter": {"range": g_f, "filterSpecs": [{"columnIndex": ci_w - 1, "filterCriteria": {"condition": cond}}]}}})
                undo.insert(0, {"setBasicFilter": {"filter": prev}} if prev else {"clearBasicFilter": {"sheetId": sid}})
                area(shn, 0, 0, 0, 0)
                changed.append(f"{shn}!{a1(int(tb['header_row']), c_first, l_r, c_last)} フィルタを設定")
            elif s in ("filter.on", "filter.off"):
                prev = ent.get("filter")
                if s == "filter.off" and not prev:
                    raise Skip("フィルタが無い")
                if s == "filter.on":
                    if op.get("range"):
                        r1, c1, r2, c2 = parse_a1(op["range"])
                    elif tb:
                        f, l = self._table_rows(tb)
                        r1, c1, r2, c2 = tb["header_row"], col_num(tb["first_col"]), l, col_num(tb["last_col"])
                    else:
                        raise Skip("表が無い")
                    req.append({"setBasicFilter": {"filter": {"range": grid(sid, r1, c1, r2, c2)}}})
                    changed.append(f"{shn}!{a1(r1, c1, r2, c2)} フィルタを設定")
                else:
                    req.append({"clearBasicFilter": {"sheetId": sid}})
                    changed.append(f"{shn}!フィルタを解除")
                undo.insert(0, {"setBasicFilter": {"filter": prev}} if prev else {"clearBasicFilter": {"sheetId": sid}})
                area(shn, 0, 0, 0, 0)
            elif s == "sheet.gridlines":
                gp = ent["props"].get("gridProperties") or {}
                show = op.get("show") is not False
                f = "gridProperties.hideGridlines"
                req.append({"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"hideGridlines": not show}}, "fields": f}})
                undo.insert(0, {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"hideGridlines": bool(gp.get("hideGridlines", False))}}, "fields": f}})
                area(shn, 0, 0, 0, 0)
                changed.append(f"{shn}!枠線を{'表示' if show else '非表示'}")
            elif s in ("rows.hide", "rows.show"):
                r1, r2 = int(op.get("from") or op.get("row") or 0), int(op.get("to") or op.get("from") or op.get("row") or 0)
                hide = (s == "rows.hide")
                req.append({"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": r1 - 1, "endIndex": r2},
                                                          "properties": {"hiddenByUser": hide}, "fields": "hiddenByUser"}})
                for r in range(r1, r2 + 1):
                    undo.insert(0, {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": r - 1, "endIndex": r},
                                                                  "properties": {"hiddenByUser": bool(ent["rowhid"].get(r, False))}, "fields": "hiddenByUser"}})
                area(shn, 0, 0, 0, 0)
                changed.append(f"{shn}!{r1}〜{r2}行を{'非表示' if hide else '再表示'}")
            elif s in ("cols.hide", "cols.show"):
                raw = op.get("cols") if isinstance(op.get("cols"), list) else ([op["col"]] if op.get("col") is not None else [])
                hide = (s == "cols.hide")
                done = []
                for k in raw:
                    c = self._col_of(tb, k) if tb else col_num(k)
                    req.append({"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": c - 1, "endIndex": c},
                                                              "properties": {"hiddenByUser": hide}, "fields": "hiddenByUser"}})
                    undo.insert(0, {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": c - 1, "endIndex": c},
                                                                  "properties": {"hiddenByUser": bool(ent["colhid"].get(c, False))}, "fields": "hiddenByUser"}})
                    done.append(f"{col_letter(c)}列")
                area(shn, 0, 0, 0, 0)
                changed.append(f"{shn}!{'・'.join(done)}を{'非表示' if hide else '再表示'}")
            elif s == "note.set":
                pairs = []
                if isinstance(op.get("cells"), dict):
                    pairs.extend(op["cells"].items())
                if op.get("cell") and op.get("text") is not None:
                    pairs.append((op["cell"], op["text"]))
                done = []
                for k, txt in pairs:
                    r1, c1, r2, c2 = parse_a1(k)
                    g = grid(sid, r1, c1, r2, c2)
                    req.append({"repeatCell": {"range": g, "cell": {"note": "" if txt is None else str(txt)}, "fields": "note"}})
                    rows = [{"values": [{"note": (ent["cells"].get((r, c)) or {}).get("note") or ""} for c in range(c1, c2 + 1)]} for r in range(r1, r2 + 1)]
                    undo.insert(0, {"updateCells": {"range": g, "rows": rows, "fields": "note"}})
                    area(shn, r1, c1, r2, c2)
                    done.append(k)
                changed.append(f"{shn}!{'・'.join(done)} メモを設定")
            elif s == "note.clear":
                if op.get("range"):
                    r1, c1, r2, c2 = parse_a1(op["range"])
                    label = op["range"]
                else:
                    _, l = self._table_rows(tb)
                    r1, c1, r2, c2 = 1, 1, max(tb.get("total_row") or l, l), col_num(tb["last_col"])
                    label = "シート全体"
                g = grid(sid, r1, c1, r2, c2)
                req.append({"repeatCell": {"range": g, "cell": {"note": ""}, "fields": "note"}})
                rows = [{"values": [{"note": (ent["cells"].get((r, c)) or {}).get("note") or ""} for c in range(c1, c2 + 1)]} for r in range(r1, r2 + 1)]
                undo.insert(0, {"updateCells": {"range": g, "rows": rows, "fields": "note"}})
                area(shn, r1, c1, r2, c2)
                changed.append(f"{shn}!{label} メモを消去")
            elif s == "format.negred":
                unit = str(op.get("unit") or "none").lower()
                base = "¥#,##0" if unit == "yen" else ("#,##0," if unit == "thousand" else ("#,##0,," if unit == "million" else "#,##0"))
                neg = ('"▲"' if op.get("triangle") else "-") + base
                fmt = f"{base};[Red]{neg}"
                pls = []
                if op.get("col") or op.get("range"):
                    pls.append(self._place(op, tb))
                else:
                    f_r, l_r = self._table_rows(tb)
                    r_end = tb.get("total_row") or l_r
                    for c_info in tb.get("columns") or []:
                        if c_info.get("number") and not re.fullmatch(r"no\.?|番号|項番|id", str(c_info.get("name") or "").strip(), re.IGNORECASE):
                            ci = col_num(c_info["col"])
                            pls.append((f_r, ci, r_end, ci))
                if not pls:
                    raise Skip("数値列が見つからない")
                nf_obj = {"type": "NUMBER", "pattern": fmt}
                done_lbls = []
                for r1, c1, r2, c2 in pls:
                    g = grid(sid, r1, c1, r2, c2)
                    req.append({"repeatCell": {"range": g, "cell": {"userEnteredFormat": {"numberFormat": nf_obj}}, "fields": "userEnteredFormat.numberFormat"}})
                    rows = [{"values": [{"userEnteredFormat": clean_format((ent["cells"].get((r, c)) or {}).get("userEnteredFormat"))}
                                        for c in range(c1, c2 + 1)]} for r in range(r1, r2 + 1)]
                    undo.insert(0, {"updateCells": {"range": g, "rows": rows, "fields": "userEnteredFormat.numberFormat"}})
                    area(shn, r1, c1, r2, c2)
                    done_lbls.append(a1(r1, c1, r2, c2))
                changed.append(f"{shn}!{'・'.join(done_lbls)} 数値表示（{fmt}）を適用")
            elif s == "font.unify":
                font_nm = str(op.get("font") or "Noto Sans JP").strip() or "Noto Sans JP"
                sz = int(op["size"]) if op.get("size") is not None else 0
                _, l_r = self._table_rows(tb)
                r1, c1, r2, c2 = 1, 1, tb.get("total_row") or l_r, col_num(tb["last_col"])
                g = grid(sid, r1, c1, r2, c2)
                tf_u = {"fontFamily": font_nm}
                flds = ["userEnteredFormat.textFormat.fontFamily"]
                if sz > 0:
                    tf_u["fontSize"] = sz
                    flds.append("userEnteredFormat.textFormat.fontSize")
                req.append({"repeatCell": {"range": g, "cell": {"userEnteredFormat": {"textFormat": tf_u}}, "fields": ",".join(flds)}})
                rows = [{"values": [{"userEnteredFormat": clean_format((ent["cells"].get((r, c)) or {}).get("userEnteredFormat"))}
                                    for c in range(c1, c2 + 1)]} for r in range(r1, r2 + 1)]
                undo.insert(0, {"updateCells": {"range": g, "rows": rows, "fields": ",".join(flds)}})
                area(shn, r1, c1, r2, c2)
                changed.append(f"{shn}! フォントを「{font_nm}」" + (f"・{sz}pt " if sz > 0 else "") + "に統一")
            elif s in ("clear.values", "clear.all"):
                r1, c1, r2, c2 = parse_a1(op["range"])
                g = grid(sid, r1, c1, r2, c2)
                if s == "clear.values":
                    req.append({"updateCells": {"range": g, "fields": "userEnteredValue"}})
                    rows = [{"values": [{"userEnteredValue": (ent["cells"].get((r, c)) or {}).get("userEnteredValue")}
                                        if (ent["cells"].get((r, c)) or {}).get("userEnteredValue") else {}
                                        for c in range(c1, c2 + 1)]} for r in range(r1, r2 + 1)]
                    undo.insert(0, {"updateCells": {"range": g, "rows": rows, "fields": "userEnteredValue"}})
                    changed.append(f"{shn}!{a1(r1, c1, r2, c2)} 値を消去")
                else:
                    req.append({"updateCells": {"range": g, "fields": "userEnteredValue,userEnteredFormat"}})
                    rows = []
                    for r in range(r1, r2 + 1):
                        vals = []
                        for c in range(c1, c2 + 1):
                            cell = ent["cells"].get((r, c)) or {}
                            c_u = {}
                            if cell.get("userEnteredValue"):
                                c_u["userEnteredValue"] = cell["userEnteredValue"]
                            if cell.get("userEnteredFormat"):
                                c_u["userEnteredFormat"] = clean_format(cell["userEnteredFormat"])
                            vals.append(c_u)
                        rows.append({"values": vals})
                    undo.insert(0, {"updateCells": {"range": g, "rows": rows, "fields": "userEnteredValue,userEnteredFormat"}})
                    changed.append(f"{shn}!{a1(r1, c1, r2, c2)} 値と書式をクリア")
                area(shn, r1, c1, r2, c2)
            elif s == "clear.format":
                r1, c1, r2, c2 = parse_a1(op["range"])
                g = grid(sid, r1, c1, r2, c2)
                req.append({"repeatCell": {"range": g, "cell": {}, "fields": "userEnteredFormat"}})
                rows = [{"values": [{"userEnteredFormat": clean_format((ent["cells"].get((r, c)) or {}).get("userEnteredFormat"))}
                                    for c in range(c1, c2 + 1)]} for r in range(r1, r2 + 1)]
                undo.insert(0, {"updateCells": {"range": g, "rows": rows, "fields": "userEnteredFormat"}})
                area(shn, r1, c1, r2, c2)
                changed.append(f"{shn}!{a1(r1, c1, r2, c2)} 書式をクリア")
            elif s == "sort":
                f_r, l_r = self._table_rows(tb)
                r1, c1, r2, c2 = f_r, col_num(tb["first_col"]), l_r, col_num(tb["last_col"])
                raw_specs = op.get("cols") if isinstance(op.get("cols"), list) else ([op["cols"]] if op.get("cols") else [])
                sort_specs, lbl_specs = [], []
                if raw_specs:
                    for item in raw_specs:
                        if isinstance(item, dict):
                            cn, is_desc = item.get("col"), bool(item.get("desc"))
                        else:
                            st_s = str(item or "").strip()
                            is_desc = st_s.startswith("-") or st_s.lower().endswith(":desc")
                            cn = re.sub(r":(?:asc|desc)$", "", st_s.lstrip("-"), flags=re.IGNORECASE).strip()
                        ci = self._col_of(tb, cn)
                        sort_specs.append({"dimensionIndex": ci - 1, "sortOrder": "DESCENDING" if is_desc else "ASCENDING"})
                        lbl_specs.append(f"{cn}({'降順' if is_desc else '昇順'})")
                else:
                    ci = self._col_of(tb, op["col"])
                    is_desc = bool(op.get("desc"))
                    sort_specs.append({"dimensionIndex": ci - 1, "sortOrder": "DESCENDING" if is_desc else "ASCENDING"})
                    lbl_specs.append(f"{op['col']} で{'降順' if is_desc else '昇順'}")
                g = grid(sid, r1, c1, r2, c2)
                req.append({"sortRange": {"range": g, "sortSpecs": sort_specs}})
                rows = [{"values": [
                    {k: v for k, v in (
                        ("userEnteredValue", (ent["cells"].get((r, c)) or {}).get("userEnteredValue")),
                        ("userEnteredFormat", clean_format((ent["cells"].get((r, c)) or {}).get("userEnteredFormat"))),
                    ) if v is not None}
                    for c in range(c1, c2 + 1)
                ]} for r in range(r1, r2 + 1)]
                undo.insert(0, {"updateCells": {"range": g, "rows": rows, "fields": "userEnteredValue,userEnteredFormat"}})
                area(shn, r1, c1, r2, c2)
                changed.append(f"{shn}!{a1(r1, c1, r2, c2)} {'→'.join(lbl_specs)} に並べ替え")
            elif s in ("rows.insert", "cols.insert"):
                is_col_ins = (s == "cols.insert")
                cnt = int(op.get("count") or 1)
                at_num = (self._col_of(tb, op["at"]) if tb else col_num(op["at"])) if is_col_ins else int(op["at"])
                if at_num < 1:
                    raise Skip("挿入位置が不正")
                # 式のあるシートも直の道で撃つ。空の列の差し込みは、エンジン（insertColsSafe_ の exclude=false）と同じく
                # 式の範囲を外さない（Sheets が広げた範囲に、後で入れる値が入る）
                dim = "COLUMNS" if is_col_ins else "ROWS"
                req.append({"insertDimension": {
                    "range": {"sheetId": sid, "dimension": dim, "startIndex": at_num - 1, "endIndex": at_num - 1 + cnt},
                    "inheritFromBefore": at_num > 1
                }})
                undo.insert(0, {"deleteDimension": {"range": {"sheetId": sid, "dimension": dim, "startIndex": at_num - 1, "endIndex": at_num - 1 + cnt}}})
                area(shn, 0, 0, 0, 0)
                if tb and shn == sheet:      # 撃った後に表を読み直して、新しいエラー（式の参照のずれ）を見る
                    f_r, l_r = self._table_rows(tb)
                    area(shn, int(tb["header_row"]), col_num(tb["first_col"]), max(l_r, int(tb.get("total_row") or 0)) + (0 if is_col_ins else cnt),
                         col_num(tb["last_col"]) + (cnt if is_col_ins else 0))
                changed.append(f"{shn}!{op['at']}{'列' if is_col_ins else '行目'}の前に {cnt} {'列' if is_col_ins else '行'}挿入")
            elif s == "cf.clear":
                rules = ent.get("cf_rules") or []
                targets_cf = []
                if not op.get("range"):
                    targets_cf = list(enumerate(rules))
                else:
                    tr1, tc1, tr2, tc2 = parse_a1(op["range"])
                    for idx_cf, rule in enumerate(rules):
                        if any(
                            r_g.get("sheetId", sid) == sid and _intersects(r_g, tr1, tc1, tr2, tc2)
                            for r_g in (rule.get("ranges") or [])
                        ):
                            targets_cf.append((idx_cf, rule))
                if not targets_cf:
                    raise Skip("消す条件付き書式が無い")
                for idx_cf, _ in reversed(targets_cf):
                    req.append({"deleteConditionalFormatRule": {"sheetId": sid, "index": idx_cf}})
                for idx_cf, rule in targets_cf:
                    undo.append({"addConditionalFormatRule": {"rule": rule, "index": idx_cf}})
                area(shn, 0, 0, 0, 0)
                changed.append(f"{shn}!{op.get('range') or 'シート全体'} 条件付き書式を解除（{len(targets_cf)} 件）")
            elif s == "checkbox.toggle":
                r1, c1, r2, c2 = parse_a1(op["range"])
                mode = str(op.get("mode") or "off").lower()
                if mode not in ("on", "off", "invert"):
                    raise Skip("未知の checkbox.toggle モード")
                cells_map = ent.get("cells") or {}
                toggled = 0
                new_rows, old_rows = [], []
                for rr in range(r1, r2 + 1):
                    nv_list, ov_list = [], []
                    for cc in range(c1, c2 + 1):
                        uv = (cells_map.get((rr, cc)) or {}).get("userEnteredValue") or {}
                        ov_list.append({"userEnteredValue": uv} if uv else {})
                        if "formulaValue" not in uv and "boolValue" in uv:
                            cur_b = bool(uv["boolValue"])
                            tgt_b = True if mode == "on" else (not cur_b if mode == "invert" else False)
                            if tgt_b != cur_b:
                                toggled += 1
                            nv_list.append({"userEnteredValue": {"boolValue": tgt_b}})
                        else:
                            nv_list.append({"userEnteredValue": uv} if uv else {})
                    new_rows.append({"values": nv_list})
                    old_rows.append({"values": ov_list})
                if toggled == 0:
                    already.append(f"{shn}!{a1(r1, c1, r2, c2)}（チェック変更なし）")
                    continue
                g = grid(sid, r1, c1, r2, c2)
                req.append({"updateCells": {"range": g, "rows": new_rows, "fields": "userEnteredValue"}})
                undo.insert(0, {"updateCells": {"range": g, "rows": old_rows, "fields": "userEnteredValue"}})
                area(shn, r1, c1, r2, c2)
                changed.append(f"{shn}!{a1(r1, c1, r2, c2)} チェックボックスを {mode.upper()}（{toggled} 件）")
            elif s in ("validation.list", "validation.clear", "checkbox", "validation.number", "validation.date"):
                rg_str = str(op.get("range") or "").strip()
                if not rg_str or "!" in rg_str:
                    raise Skip("範囲が不正または別シート指定")
                r1, c1, r2, c2 = parse_a1(rg_str)
                if (r2 - r1 + 1) * (c2 - c1 + 1) > 2000:
                    raise Skip("範囲が大きいためエンジンの道へ")
                g = grid(sid, r1, c1, r2, c2)
                cells_map = ent.get("cells") or {}
                if s == "checkbox":
                    if not op.get("ok"):
                        for rr in range(r1, r2 + 1):
                            for cc in range(c1, c2 + 1):
                                if (cells_map.get((rr, cc)) or {}).get("userEnteredValue"):
                                    raise Skip("既存値があるため確認へ")
                    rule = {"condition": {"type": "BOOLEAN"}, "showCustomUi": True}
                    req.append({"setDataValidation": {"range": g, "rule": rule}})
                    changed.append(f"{shn}!{a1(r1, c1, r2, c2)} チェックボックスを設定")
                elif s == "validation.number":
                    v_min, v_max = op.get("min"), op.get("max")
                    if v_min is not None and v_max is not None:
                        cond = {"type": "NUMBER_BETWEEN", "values": [{"userEnteredValue": str(v_min)}, {"userEnteredValue": str(v_max)}]}
                    elif v_min is not None:
                        cond = {"type": "NUMBER_GREATER_THAN_EQ", "values": [{"userEnteredValue": str(v_min)}]}
                    elif v_max is not None:
                        cond = {"type": "NUMBER_LESS_THAN_EQ", "values": [{"userEnteredValue": str(v_max)}]}
                    else:
                        cond = {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f"=ISNUMBER({a1(r1, c1, r1, c1)})"}]}
                    rule = {"condition": cond, "showCustomUi": True, "strict": True}
                    req.append({"setDataValidation": {"range": g, "rule": rule}})
                    changed.append(f"{shn}!{a1(r1, c1, r2, c2)} 数値限定の入力規則を設定")
                elif s == "validation.date":
                    rule = {"condition": {"type": "DATE_IS_VALID"}, "showCustomUi": True, "strict": True}
                    req.append({"setDataValidation": {"range": g, "rule": rule}})
                    changed.append(f"{shn}!{a1(r1, c1, r2, c2)} 日付限定の入力規則を設定")
                elif s == "validation.list":
                    if op.get("items"):
                        raw_items = op["items"] if isinstance(op["items"], list) else [op["items"]]
                        items_list = [str(x) for x in raw_items if str(x) != ""]
                        if not items_list:
                            raise Skip("items が空")
                        cond = {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": x} for x in items_list]}
                    elif op.get("from"):
                        from_s = str(op["from"]).strip()
                        if not from_s:
                            raise Skip("from が空")
                        if from_s.startswith("="):
                            formula = from_s
                        elif "!" in from_s:
                            formula = f"={from_s}"
                        else:
                            formula = f"={q(shn)}!{from_s}"
                        cond = {"type": "ONE_OF_RANGE", "values": [{"userEnteredValue": formula}]}
                    else:
                        raise Skip("items か from が要る")
                    strict = True if op.get("strict") is None else bool(op["strict"])
                    rule = {"condition": cond, "showCustomUi": True, "strict": strict}
                    req.append({"setDataValidation": {"range": g, "rule": rule}})
                    changed.append(f"{shn}!{a1(r1, c1, r2, c2)} プルダウン入力規則を設定")
                else:
                    req.append({"setDataValidation": {"range": g}})
                    changed.append(f"{shn}!{a1(r1, c1, r2, c2)} 入力規則を解除")
                undo_reqs = [{"setDataValidation": {"range": g}}]
                if s == "checkbox":
                    rows_uv = [
                        {"values": [{"userEnteredValue": (cells_map.get((rr, cc)) or {}).get("userEnteredValue")}
                                    if (cells_map.get((rr, cc)) or {}).get("userEnteredValue") else {}
                                    for cc in range(c1, c2 + 1)]}
                        for rr in range(r1, r2 + 1)
                    ]
                    undo_reqs.append({"updateCells": {"range": g, "rows": rows_uv, "fields": "userEnteredValue"}})
                for rr in range(r1, r2 + 1):
                    for cc in range(c1, c2 + 1):
                        old_dv = (cells_map.get((rr, cc)) or {}).get("dataValidation")
                        if old_dv:
                            undo_reqs.append({"setDataValidation": {"range": grid(sid, rr, cc, rr, cc), "rule": old_dv}})
                undo[:0] = undo_reqs
                area(shn, r1, c1, r2, c2)
            elif s in ("banding.add", "banding.remove"):
                if op.get("range"):
                    r1, c1, r2, c2 = parse_a1(op["range"])
                elif tb:
                    f, l = self._table_rows(tb)
                    r1, c1 = int(tb["header_row"]), col_num(tb["first_col"])
                    r2, c2 = int(tb.get("total_row") or l), col_num(tb["last_col"])
                else:
                    raise Skip("範囲が分からない")
                existing_bs = list(ent.get("bandings") or [])
                hit_bs = [
                    b for b in existing_bs
                    if b.get("range") and _intersects(
                        {
                            "startRowIndex": int(b["range"].get("startRowIndex") or 0),
                            "endRowIndex": int(b["range"].get("endRowIndex") or 0),
                            "startColumnIndex": int(b["range"].get("startColumnIndex") or 0),
                            "endColumnIndex": int(b["range"].get("endColumnIndex") or 0),
                        },
                        r1, c1, r2, c2,
                    )
                ]
                if s == "banding.remove" and not hit_bs:
                    hit_bs = existing_bs
                for hb in hit_bs:
                    bid_old = hb.get("bandedRangeId")
                    if bid_old is not None:
                        req.append({"deleteBanding": {"bandedRangeId": bid_old}})
                        undo.append({"addBanding": {"bandedRange": hb}})
                if s == "banding.add":
                    theme_key = str(op.get("theme") or "gray").strip().lower()
                    theme_palettes = {
                        "gray": ("#bdbdbd", "#ffffff", "#f3f3f3", "#dedede"),
                        "grey": ("#bdbdbd", "#ffffff", "#f3f3f3", "#dedede"),
                        "blue": ("#4a86e8", "#ffffff", "#e8f0fe", "#d2e3fc"),
                        "green": ("#6aa84f", "#ffffff", "#e6f4ea", "#ceead6"),
                        "orange": ("#e69138", "#ffffff", "#fef3e2", "#fce5cd"),
                    }
                    pal = theme_palettes.get(theme_key)
                    if not pal:
                        raise Skip("知らない交互色テーマ")
                    used_bids = {int(b.get("bandedRangeId")) for b in existing_bs if b.get("bandedRangeId") is not None}
                    new_bid = (int(time.time() * 1000) % 100000000) + 3000000
                    while new_bid in used_bids:
                        new_bid += 1
                    row_props = {
                        "headerColor": rgb(pal[0]) if (not tb or r1 == int(tb["header_row"])) else None,
                        "firstBandColor": rgb(pal[1]),
                        "secondBandColor": rgb(pal[2]),
                        "footerColor": rgb(pal[3]) if (tb and tb.get("total_row") and r2 == int(tb["total_row"])) else None,
                    }
                    row_props = {k: v for k, v in row_props.items() if v is not None}
                    req.append({"addBanding": {"bandedRange": {"bandedRangeId": new_bid, "range": grid(sid, r1, c1, r2, c2), "rowProperties": row_props}}})
                    undo.append({"deleteBanding": {"bandedRangeId": new_bid}})
                    changed.append(f"{shn}!{a1(r1, c1, r2, c2)} 交互の背景色（{theme_key}）を設定")
                else:
                    if not any("deleteBanding" in r for r in req):
                        already.append(f"{shn}!{a1(r1, c1, r2, c2)}（交互の背景色なし）")
                        continue
                    changed.append(f"{shn}!{a1(r1, c1, r2, c2)} 交互の背景色を解除")
                area(shn, r1, c1, r2, c2)
        self._last_already = already
        return req, undo, changed, touched

    # ------------------------------------------------------------ 指紋（撃った後の姿。戻す前に人の手直しを見つける）
    @staticmethod
    def _fp(snap, touched):
        parts = []
        for shn, r1, c1, r2, c2 in touched:
            ent = snap.sheets.get(shn) or {}
            p = ent.get("props") or {}
            if r1 == 0:
                cells = ent.get("cells") or {}
                parts.append([shn, p.get("title"), p.get("hidden"), p.get("tabColorStyle"), p.get("gridProperties"), ent.get("filter"),
                              ent.get("cf_rules"),
                              sorted(ent.get("colpx", {}).items()), sorted(ent.get("rowpx", {}).items()),
                              sorted(ent.get("colhid", {}).items()), sorted(ent.get("rowhid", {}).items()),
                              [[rc, (c_obj or {}).get("userEnteredValue"), clean_format((c_obj or {}).get("userEnteredFormat")),
                                (c_obj or {}).get("note") or "", (c_obj or {}).get("dataValidation")]
                               for rc, c_obj in sorted(cells.items())]])
            else:
                parts.append([shn, [[(ent.get("cells") or {}).get((r, c), {}).get("userEnteredValue"),
                                     clean_format((ent.get("cells") or {}).get((r, c), {}).get("userEnteredFormat")),
                                     (ent.get("cells") or {}).get((r, c), {}).get("note") or "",
                                     (ent.get("cells") or {}).get((r, c), {}).get("dataValidation")]
                                    for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)]])
        return hashlib.sha1(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _errors(snap, touched):
        out = {}
        for shn, r1, c1, r2, c2 in touched:
            cells = (snap.sheets.get(shn) or {}).get("cells") or {}
            if r1 == 0:
                for (r, c), cell_obj in cells.items():
                    ev = ((cell_obj or {}).get("effectiveValue") or {}).get("errorValue")
                    if ev and ERR_LABEL.get(ev.get("type"), "x") != "":
                        out[f"{shn}!{col_letter(c)}{r}"] = ERR_LABEL.get(ev.get("type")) or "#" + str(ev.get("type"))
                continue
            for r in range(r1, r2 + 1):
                for c in range(c1, c2 + 1):
                    ev = ((cells.get((r, c)) or {}).get("effectiveValue") or {}).get("errorValue")
                    if ev and ERR_LABEL.get(ev.get("type"), "x") != "":
                        out[f"{shn}!{col_letter(c)}{r}"] = ERR_LABEL.get(ev.get("type")) or "#" + str(ev.get("type"))
        return out

    # ------------------------------------------------------------ 式の映し（FILTER・ARRAYFORMULA など）
    # 式のどこかに配列を返す関数・{} があれば映す式の候補（=IF(…,FILTER(…))・=IFNA(FILTER(…))・LET で包んだ式も拾う・12/3）
    _SPILL_FN_RE = re.compile(r"^=.*?(?:\{|\b(?:ARRAYFORMULA|FILTER|QUERY|SORT|SORTN|UNIQUE|IMPORTRANGE|SEQUENCE|FLATTEN|SPLIT|TRANSPOSE|MMULT|VSTACK|HSTACK|CHOOSECOLS|CHOOSEROWS|TOCOL|TOROW|MAP|BYROW|BYCOL|MAKEARRAY|IMPORTDATA|IMPORTHTML|IMPORTXML|GOOGLEFINANCE)\s*\()", re.I | re.S)

    @staticmethod
    def _spill_rect(cells, ar, ac, max_r=None, max_c=None):
        """(ar, ac) の式が映している広がり (er, ec)。右へは自分の中身のあるセルの手前までで最後に値が見える列、
        下へは自分の中身のあるセルか、値の何も無い行の手前までで最後に値が見える行"""
        u = lambda r, c: bool(((cells.get((r, c)) or {}).get("userEnteredValue")))
        s = lambda r, c: (not u(r, c)) and bool((cells.get((r, c)) or {}).get("effectiveValue"))
        max_c = max_c or max([k[1] for k in cells] + [ac])
        max_r = max_r or max([k[0] for k in cells] + [ar])
        ec = ac
        for c in range(ac + 1, max_c + 1):
            if u(ar, c):
                break
            if s(ar, c):
                ec = c
        er = ar
        for r in range(ar + 1, max_r + 1):
            cs = range(ac, ec + 1)
            if any(u(r, c) for c in cs):
                break
            if any(s(r, c) for c in cs):
                er = r
            else:
                break
        return er, ec

    def _spill_hits(self, ops, sheet, before, more=None):
        """値を書くセルが、ほかのセルの式が映している範囲（自分の中身が無いのに値が見えるセル）なら、止める文を返す（12/3）。
        書くと映しが崩れて、映していた表全体が #REF! になる。別のシートを名指しした手も、そのシートで見る。
        映している式のセルそのものへの上書き（映しの表ごと消える）は、承認（ok）が無ければ止める"""
        self._spill_watch = []
        targets = {}
        for o in ops:
            if o.get("shelf") != "write" or o.get("_new"):
                continue
            sh_o = o.get("sheet") or sheet
            keys = list((o.get("cells") or {}).keys()) if isinstance(o.get("cells"), dict) else []
            if o.get("range") and o.get("tsv") is not None:
                keys.append(str(o["range"]))
            for k in keys:
                mk = re.fullmatch(r"(?:'((?:[^']|'')+)'|([^!]+))!(.+)", str(k))
                sh_k = (mk.group(1) or mk.group(2)).replace("''", "'") if mk else sh_o
                k = (mk.group(3) if mk else str(k)).replace("$", "")
                try:
                    r1, c1, r2, c2 = parse_a1(k)
                except Exception:
                    continue
                targets.setdefault(sh_k, []).append((r1, c1, min(r2, r1 + 5000), min(c2, c1 + 100), bool(o.get("ok"))))
        for sh_t, rects in targets.items():
            msg = self._spill_hits_sheet(sh_t, rects, before, more if sh_t == sheet else None, sheet_more=(sh_t != sheet))
            if msg:
                return msg
        return ""

    def _spill_hits_sheet(self, sh_t, rects, before, more=None, sheet_more=False):
        is_f = lambda cv: bool(self._SPILL_FN_RE.search(str(((cv or {}).get("userEnteredValue") or {}).get("formulaValue") or "")))
        try:
            cells = before.sheet(sh_t).get("cells") or {}
        except Exception:
            cells = {}
        hits, empties, anchor_over = [], [], []
        for r1, c1, r2, c2, ok_op in rects:
            for r in range(r1, r2 + 1):
                for c in range(c1, c2 + 1):
                    cv = cells.get((r, c)) or {}
                    if cv.get("userEnteredValue"):
                        if is_f(cv) and not (ok_op or getattr(self, "ok", False)):
                            anchor_over.append((r, c))      # 映している式のセルそのものへの上書き
                        continue
                    shown = cv.get("formattedValue")
                    if (shown not in (None, "")) or (cv.get("effectiveValue") or {}):
                        hits.append((r, c))
                    else:
                        empties.append((r, c))     # 空に見えるセル＝本当の空か、空の文字の映し（API では見分けられない）
        if not hits and not empties and not anchor_over:
            return ""
        if (more or sheet_more) and not any(is_f(cv) for cv in cells.values()):
            try:      # 撃つ前の読みが書くセルだけのとき、映している式を探すために上を読み足す（同じ呼び出しで読んだ表があれば使い回す）
                snap = more() if more else self._get(self._st_cur, self._tgt_cur["id"], [f"{q(sh_t)}!A1:Z60"])
                cells = dict(snap.sheet(sh_t).get("cells") or {})
            except Exception:
                pass
        anchors = sorted(((r, c), str(((cv or {}).get("userEnteredValue") or {}).get("formulaValue") or ""))
                         for (r, c), cv in cells.items() if is_f(cv))
        if anchor_over:
            (ar, ac) = anchor_over[0]
            fv = next((f for (rr, cc), f in anchors if (rr, cc) == (ar, ac)), "")
            er, ec = self._spill_rect(cells, ar, ac)
            span = a1(ar, ac, er, ec)
            return (f"{q(sh_t)}!{a1(ar, ac, ar, ac)} は映している式のセルです（{fv[:40]}{'…' if len(fv) > 40 else ''}）。"
                    f"上書きすると、映していた {span} の表ごと消えます。消してよいなら、その承認の言葉（「上書きしてよい」）を添えて ok=True で撃ち直してください")
        if empties and anchors:
            # 空の文字の映し（合計の行の空き欄など）は、映している式の広がりの中かで見る
            for (ar, ac), fv in anchors:
                er, ec = self._spill_rect(cells, ar, ac)
                for (r, c) in empties:
                    if ar <= r <= er and ac <= c <= ec and (r, c) != (ar, ac):
                        hits.append((r, c))
                    elif (ac <= c <= ec and r > er) or (ar <= r <= er and c > ec):
                        # 見えている広がりのすぐ外（最後の行・列が空の文字の映しかもしれない）＝書いた後に式が #REF! に変わらないかを見る
                        was = bool(((cells.get((ar, ac)) or {}).get("effectiveValue") or {}).get("errorValue"))
                        if not any(w[:3] == (sh_t, ar, ac) for w in self._spill_watch):
                            self._spill_watch.append((sh_t, ar, ac, was, fv))
        if not hits:
            return ""
        hits = sorted(set(hits))
        r0, c0 = hits[0]
        anchor = None
        for (r, c), fv in anchors:
            if r <= r0 and c <= c0:
                if anchor is None or (r, c) > anchor[0]:
                    anchor = ((r, c), fv)
        where = "・".join(a1(r, c, r, c) for r, c in hits[:5]) + (f" ほか {len(hits) - 5} セル" if len(hits) > 5 else "")
        return self._spill_text(where if sh_t == getattr(self, "_sheet_cur", sh_t) else f"{q(sh_t)}!{where}", anchor)

    @staticmethod
    def _spill_text(where, anchor):
        if anchor:
            (ar, ac), fv = anchor
            refs = sorted(set(m.group(1) or m.group(2) for m in re.finditer(r"'((?:[^']|'')+)'!|([^\s'!(),{};=&+\-*/<>\"]+)!", fv)))
            src = f"{a1(ar, ac, ar, ac)} の式（{fv[:40]}{'…' if len(fv) > 40 else ''}）が映している値です。" + (
                f"値を変えるなら元の「{'」「'.join(refs[:2])}」シートを直してください。" if refs else "値を変えるなら、映している式か、式が読んでいる元を直してください。")
        else:
            src = "ほかのセルの式が映している値です。値を変えるなら、映している式か、式が読んでいる元を直してください。"
        return f"{where} は{src}ここに書くと映しが崩れて、映していた表全体が #REF! になります"

    # ------------------------------------------------------------ 撃つ
    def _fix_after_col_insert(self, st, tgt, specs):
        """列を差し込んだ後、差し込んだ所をまたいで広がった式（ブックの全シート）から新しい列を外す（エンジンの fixFormulasAfterColInsert_ と同じ）。
        戻り値 (戻しの命令[]＝外す前の式に書き戻す, 直した数)。戻しは列を消す前に撃つ（消すと Sheets が範囲を元へ縮める）"""
        fields = "sheets(properties(sheetId,title),data(startRow,startColumn,rowData(values(userEnteredValue))))"
        resp = self._call(st, "GET", SHEETS + tgt["id"], params=[("includeGridData", "true"), ("fields", fields)])
        fixes, restores, n = [], [], 0
        for sh in resp.get("sheets") or []:
            p = sh.get("properties") or {}
            title, sid = p.get("title"), p.get("sheetId")
            for gd in sh.get("data") or []:
                r0, c0 = int(gd.get("startRow") or 0), int(gd.get("startColumn") or 0)
                rows = gd.get("rowData") or []
                if len(rows) * max([len(r_.get("values") or []) for r_ in rows] or [0]) > 60000:
                    continue      # エンジンと同じ: 大きすぎるシートは見ない
                for ri, rd in enumerate(rows):
                    for ci, cv in enumerate(rd.get("values") or []):
                        f0 = ((cv or {}).get("userEnteredValue") or {}).get("formulaValue")
                        if not f0 or ":" not in f0:
                            continue
                        r, c = r0 + ri + 1, c0 + ci + 1
                        f1 = f0
                        for sp in specs:
                            same = title == sp["sheet"]
                            if same and c in sp["new"]:
                                f1 = None
                                break
                            if not same and sp["sheet"] not in f1:
                                continue
                            for at in sorted(sp["ins"], reverse=True):
                                f1, _ = exclude_inserted_cols(f1, at, 1, sp["sheet"], same)
                        if f1 is None or f1 == f0:
                            continue
                        g = grid(sid, r, c, r, c)
                        fixes.append({"updateCells": {"range": g, "fields": "userEnteredValue", "rows": [{"values": [{"userEnteredValue": {"formulaValue": f1}}]}]}})
                        restores.append({"updateCells": {"range": g, "fields": "userEnteredValue", "rows": [{"values": [{"userEnteredValue": {"formulaValue": f0}}]}]}})
                        n += 1
        if fixes:
            self._call(st, "POST", SHEETS + tgt["id"] + ":batchUpdate", json={"requests": fixes})
        return restores, n

    def try_do(self, st, tgt, ops, tim=None):
        """直接撃てたら res（エンジンの返事と同じ形）を返す。乗らなければ None（エンジンの道へ）"""
        self._fix_note = ""
        t_do0 = time.perf_counter()
        is_dry = bool(getattr(self, "dry_run", False))
        if st.get("direct_off") or not tgt.get("id") or tgt.get("new"):
            return None
        if tgt.get("kind") == "doc":
            return self._try_doc_do(st, tgt, ops, tim=tim, dry_run=is_dry)
        if tgt.get("kind") != "sheet":
            return None
        if ops and len(ops) == 1 and ops[0].get("shelf") == "script":
            return self._try_script(st, tgt, ops[0], tim, dry_run=is_dry)
        if not ops or any(o.get("shelf") not in DIRECT_SHELVES for o in ops):
            return None
        if any(o.get("shelf") == "write" for o in ops) and len(ops) > 1:
            # 値を書く棚を組み替えた手（write 1 本＋書式・書式の写し）だけは一緒に撃つ（書式が先・値が後）
            if not all(o.get("shelf") in ("write", "format", "fmt.copy", "cf.add", "sort", "sheet.new", "_raw", "filter.where") for o in ops):
                return None
            if sum(1 for o in ops if o.get("shelf") == "write" and not o.get("_new")) > 1:
                return None
        if any(o.get("shelf") == "fmt.copy" for o in ops) and not any(o.get("shelf") == "write" for o in ops):
            return None
        tc = self.mgr._cached_table(st, tgt) or {}
        sheet = tgt.get("sheet") or tc.get("sheet") or ""
        if not sheet:
            return None
        tb = tc.get("table")
        try:
            ranges = self._plan(ops, sheet, tb, tc.get("sheets"))
            multi_sh = (
                any(o.get("shelf") in ("sheet.add", "sheet.copy", "sheet.move", "sheet.rename", "sheet.hide", "sheet.show", "sheet.new") for o in ops)
                or any(o.get("sheet") and o.get("sheet") != sheet for o in ops)
            )
            before = self._before(st, tgt, sheet, ranges, allow_light=not multi_sh)
            if tim:
                tim.lap("直接:読む")
            if tb:      # 覚えている見出しが今の見出しと同じか（違えばエンジンの道でその場の形を見る）
                ent = before.sheet(sheet)
                h_n = int(tb.get("header_rows") or 1)
                if h_n > 1:
                    # 2 段見出し: 列名は「親・子」。下の段（無ければ上の段＝縦の結合）の文字と、名前の「・」の後ろを比べる
                    hb = int(tb["header_row"]) + h_n - 1
                    now = [Snapshot.value_text(ent["cells"].get((hb, col_num(c["col"])))) or Snapshot.value_text(ent["cells"].get((tb["header_row"], col_num(c["col"]))))
                           for c in tb.get("columns") or []]
                    want = [str(c.get("name")).split("・")[-1] for c in tb.get("columns") or []]
                else:
                    now = [Snapshot.value_text(ent["cells"].get((tb["header_row"], col_num(c["col"])))) for c in tb.get("columns") or []]
                    want = [str(c.get("name")) for c in tb.get("columns") or []]
                if now != want:
                    st["direct_last_skip"] = "見出しが覚えた形と違う"
                    return None
            def _more_spill():
                lf_s = getattr(self.mgr, "_light_seen", None) or getattr(self.mgr, "_light_full", None)
                if lf_s and lf_s[0] == tgt.get("id") and lf_s[1] == sheet:
                    return lf_s[2]["snap"]
                return self._get(st, tgt["id"], [f"{q(sheet)}!A1:Z60"])
            self._st_cur, self._tgt_cur, self._sheet_cur = st, tgt, sheet
            spill = self._spill_hits(ops, sheet, before, more=_more_spill)
            if spill:
                out_t = {k: tgt[k] for k in ("id", "name", "kind", "url") if tgt.get(k)}
                out_t["sheet"] = sheet
                # 映している式のセルそのものへの上書きは、承認があれば撃てる普通の止め。映しの中へは ok=True でも撃たない
                return {"ok": False, "blocked": True, "spill": "映している式のセルです" not in spill, "needs_ok": "映している式のセルです" in spill,
                        "target": out_t, "changed": [], "backup": 0, "direct": True, "error": spill}
            req, undo, changed, touched = self._build(ops, sheet, tb, before)
            already = getattr(self, "_last_already", []) or []
            vals = [r["_values"] for r in req if "_values" in r]
            req = [r for r in req if "_values" not in r]
            if not req and not vals and already:
                out_t = {k: tgt[k] for k in ("id", "name", "kind", "url") if tgt.get(k)}
                out_t["sheet"] = sheet
                return {
                    "ok": True,
                    "dry_run": is_dry,
                    "target": out_t,
                    "changed": [],
                    "notes": [f"すでにその書式が当たっています（変更なし）: {'・'.join(already)}"],
                    "remaining": [],
                    "backup": 0,
                    "direct": True,
                    "already": True,
                }
            if is_dry:
                # 直接棚（DIRECT_SHELVES）のドライラン: 本番へ一切書かずに差分プレビューを返す
                out_t = {k: tgt[k] for k in ("id", "name", "kind", "url") if tgt.get(k)}
                out_t["sheet"] = sheet
                samples = []
                val_cells = 0
                ow_cells = 0
                cl_cells = 0
                for v in vals:
                    for shn, cells in v.items():
                        ent_d = before.sheet(shn) if shn in before.sheets else None
                        for k_a1, new_v in cells.items():
                            val_cells += 1
                            old_s = ""
                            if ent_d:
                                try:
                                    r1d, c1d, _, _ = parse_a1(k_a1)
                                    old_s = Snapshot.value_text(ent_d["cells"].get((r1d, c1d)))
                                except Exception:
                                    pass
                            new_s = "" if new_v is None else str(new_v)
                            if old_s != "":
                                ow_cells += 1
                                if new_s == "":
                                    cl_cells += 1
                            if len(samples) < 20:
                                samples.append({"sheet": shn, "a1": k_a1, "before": old_s[:60], "after": new_s[:60]})
                tot_cells = 0
                for s_t, r1t, c1t, r2t, c2t in touched:
                    if r1t and c1t and r2t >= r1t and c2t >= c1t:
                        tot_cells += (r2t - r1t + 1) * (c2t - c1t + 1)
                tot_cells = max(tot_cells, val_cells)
                preview = {
                    "totalCells": tot_cells,
                    "valueCells": val_cells,
                    "formatCells": max(0, tot_cells - val_cells),
                    "overwriteCells": ow_cells,
                    "clearedCells": cl_cells,
                    "samples": samples,
                }
                pv_diffs = format_preview_diff_cells(preview, primary_sheet=sheet)
                elapsed_ms = (time.perf_counter() - t_do0) * 1000
                notes_d = ["ドライラン（試し見）のため本番シートには一切書き込んでいません"]
                if changed:
                    notes_d.append("変更予定: " + " ／ ".join(changed[:5]))
                log_turbo_event("dry_run", code="DIRECT_PREVIEW",
                                detail=f"reqs={len(req)},vals={val_cells},cells={tot_cells}",
                                reason="", elapsed_ms=elapsed_ms, sheet=sheet)
                return {
                    "ok": True,
                    "dry_run": True,
                    "target": out_t,
                    "changed": list(changed),
                    "notes": notes_d,
                    "remaining": [],
                    "backup": 0,
                    "direct": True,
                    "preview": preview,
                    "diff_cells": pv_diffs,
                    "dry_run_ms": round(elapsed_ms, 1),
                }
            # 撃つ順: 書式など → 値 → 並べ替え（汚れを直した値で並べる）
            post = [r for r in req if "sortRange" in r or ("setBasicFilter" in r and r["setBasicFilter"]["filter"].get("filterSpecs"))] if vals else []
            req = [r for r in req if not (vals and r in post)]
            fix_specs = [o["_fix_ins"] for o in ops if o.get("_fix_ins")]
            renamed_pre = {o.get("name") or sheet: str(o.get("to") or "").strip() for o in ops if o.get("shelf") == "sheet.rename" and o.get("to")}
            def _map_rng_pre(rng):
                for o_nm, n_nm in renamed_pre.items():
                    pref = f"{q(o_nm)}!"
                    if rng.startswith(pref):
                        return f"{q(n_nm)}!" + rng[len(pref):]
                return rng
            ranges_pre = sorted({_map_rng_pre(r) for r in ranges}) if renamed_pre else list(ranges)
            touched_pre = [(renamed_pre.get(s, s), r1, c1, r2, c2) for s, r1, c1, r2, c2 in touched] if renamed_pre else list(touched)
            after_ranges_pre = sorted(set(ranges_pre) | {f"{q(s)}!{a1(r1, c1, r2, c2)}" for s, r1, c1, r2, c2 in touched_pre if r1})
            out_sh_pre = (
                next((o.get("to") for o in ops if o.get("shelf") == "sheet.rename" and (o.get("name") or sheet) == sheet), None)
                or next((o.get("as") for o in ops if o.get("shelf") == "sheet.copy" and o.get("as")), None)
                or next((o.get("name") for o in ops if o.get("shelf") == "sheet.add" and o.get("name")), None)
                or sheet
            )
            if tb and any(o.get("shelf") == "write" for o in ops):
                _f0, _l0 = self._table_rows(tb)
                _end0 = max(_l0, int(tb.get("total_row") or 0))
                _lc0 = max([col_num(tb["last_col"])] + [c2 for s, r1, c1, r2, c2 in touched_pre if r1 and s == out_sh_pre])
                after_ranges_pre = sorted(set(after_ranges_pre) | {f"{q(out_sh_pre)}!A1:{col_letter(_lc0)}{_end0}"})
            shaped_pre = any(o.get("_shape") or o.get("shelf") in ("rows.insert", "cols.insert") for o in ops)
            writes_pre = shaped_pre or any(o.get("shelf") in ("write", "clear.values", "clear.all", "sort", "rows.insert", "cols.insert", "checkbox.toggle") for o in ops)
            watch_pre = [w for w in (getattr(self, "_spill_watch", None) or []) if not w[3]]
            has_del_sh = any(o.get("shelf") == "sheet.delete" for o in ops)
            resp_ranges = []
            if not has_del_sh:
                extra_r = set()
                if watch_pre and writes_pre:
                    extra_r |= {f"{q(w[0])}!{a1(w[1], w[2], w[1], w[2])}" for w in watch_pre}
                if writes_pre and out_sh_pre:
                    extra_r.add(f"{q(out_sh_pre)}!A1:Z60")
                resp_ranges = sorted(set(after_ranges_pre) | extra_r)
            inline_after = None
            wrote_phase = False
            req_is_final = bool(req) and not fix_specs and not vals and not post
            if req:
                if req_is_final:
                    inline_after = self._post_batch_with_after(st, tgt["id"], req, resp_ranges)
                else:
                    self._call(st, "POST", SHEETS + tgt["id"] + ":batchUpdate", json={"requests": req})
                wrote_phase = True
            if fix_specs:
                try:
                    restores, fixed_n = self._fix_after_col_insert(st, tgt, fix_specs)
                except Exception as e_fx:
                    restores, fixed_n = [], -1
                    self._fix_note = f"差し込みで広がった式の範囲を直せませんでした（{type(e_fx).__name__}）。合計の式に新しい列が混ざっていないか確かめてください"
                undo[0:0] = restores
                if fixed_n > 0:
                    self._fix_note = f"既存の数式 {fixed_n} 件に新しい列が混ざらないよう範囲を調整しました"
            for v in vals:
                for shn, cells in v.items():
                    data = [{"range": f"{q(shn)}!{k}", "values": [[x]]} for k, x in cells.items()]
                    self._call(st, "POST", SHEETS + tgt["id"] + "/values:batchUpdate", json={"valueInputOption": "USER_ENTERED", "data": data})
                    wrote_phase = True
            if post:
                inline_after = self._post_batch_with_after(st, tgt["id"], post, resp_ranges)
                wrote_phase = True
            if tim:
                tim.lap("直接:撃つ")
        except PartialBatchWriteError as pe:
            out_t_pe = {k: tgt[k] for k in ("id", "name", "kind", "url") if tgt.get(k)}
            out_t_pe["sheet"] = sheet
            undo_all = list(locals().get("undo") or [])
            safe_u = [u for u in undo_all if isinstance(u, dict) and ("updateCells" in u or "repeatCell" in u)]
            has_struct_u = bool(undo_all) and len(safe_u) != len(undo_all)
            rb_ok = False
            if safe_u and not has_struct_u:
                try:
                    for u_ch in chunk_batch_requests(safe_u):
                        self._call(st, "POST", SHEETS + tgt["id"] + ":batchUpdate", json={"requests": u_ch})
                    rb_ok = True
                except Exception:
                    rb_ok = False
            backup_pe = 0
            if not rb_ok and undo_all:
                led_pe = st.setdefault("direct_ledger", [])
                n_pe = max([x["n"] for x in led_pe], default=0) + 1
                led_pe.append({
                    "n": n_pe, "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "ts": time.time(),
                    "id": tgt["id"], "name": tgt.get("name", ""), "sheet": sheet,
                    "what": f"direct(分割途中失敗の控え): {pe.sent}/{pe.total}",
                    "undo": undo_all, "touched": list(locals().get("touched_pre") or []),
                    "fp": None, "ranges": list(locals().get("after_ranges_pre") or []), "shape": bool(locals().get("wrote")),
                })
                del led_pe[:-LEDGER_KEEP]
                backup_pe = f"D{n_pe}"
            msg_pe = f"{pe}（" + ("先行分を自動ロールバックしました" if rb_ok else ("二重実行防止のため再実行せず停止しました" + (f"。復旧後に ws_undo(backup='{backup_pe}', ok=True) で戻せます" if backup_pe else ""))) + "）"
            st["direct_last_skip"] = msg_pe[:200]
            ret_pe = {"ok": False, "partial_write": True, "rolled_back": rb_ok, "target": out_t_pe, "error": msg_pe, "direct": True}
            if backup_pe:
                ret_pe["backup"] = backup_pe
            return ret_pe
        except (Skip, DirectError) as e:
            if locals().get("wrote_phase"):
                out_t_w = {k: tgt[k] for k in ("id", "name", "kind", "url") if tgt.get(k)}
                out_t_w["sheet"] = sheet
                undo_w = list(locals().get("undo") or [])
                rb_w = False
                if undo_w:
                    try:
                        for u_ch in chunk_batch_requests(undo_w):
                            self._call(st, "POST", SHEETS + tgt["id"] + ":batchUpdate", json={"requests": u_ch})
                        rb_w = True
                    except Exception:
                        rb_w = False
                backup_w = 0
                if not rb_w and undo_w:
                    led_w = st.setdefault("direct_ledger", [])
                    n_w = max([x["n"] for x in led_w], default=0) + 1
                    led_w.append({
                        "n": n_w, "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "ts": time.time(),
                        "id": tgt["id"], "name": tgt.get("name", ""), "sheet": sheet,
                        "what": "direct(書き込み途中失敗の控え)",
                        "undo": undo_w, "touched": list(locals().get("touched_pre") or []),
                        "fp": None, "ranges": list(locals().get("after_ranges_pre") or []), "shape": bool(locals().get("wrote")),
                    })
                    del led_w[:-LEDGER_KEEP]
                    backup_w = f"D{n_w}"
                msg_w = f"書き込み途中で通信失敗: {e}（" + ("先行分を自動ロールバックしました" if rb_w else ("二重実行防止のため停止しました" + (f"。復旧後に ws_undo(backup='{backup_w}', ok=True) で戻せます" if backup_w else ""))) + "）"
                st["direct_last_skip"] = msg_w[:200]
                ret_w = {"ok": False, "partial_write": True, "rolled_back": rb_w, "target": out_t_w, "error": msg_w, "direct": True}
                if backup_w:
                    ret_w["backup"] = backup_w
                return ret_w
            st["direct_last_skip"] = str(e)[:200]
            return None
        except Exception as e:     # まだ何も書いていない場合のみエンジンの道へ回す（書いた後は二重実行防止のため止める）
            if locals().get("wrote_phase"):
                out_t_w2 = {k: tgt[k] for k in ("id", "name", "kind", "url") if tgt.get(k)}
                out_t_w2["sheet"] = sheet
                undo_w2 = list(locals().get("undo") or [])
                rb_w2 = False
                if undo_w2:
                    try:
                        for u_ch in chunk_batch_requests(undo_w2):
                            self._call(st, "POST", SHEETS + tgt["id"] + ":batchUpdate", json={"requests": u_ch})
                        rb_w2 = True
                    except Exception:
                        rb_w2 = False
                backup_w2 = 0
                if not rb_w2 and undo_w2:
                    led_w2 = st.setdefault("direct_ledger", [])
                    n_w2 = max([x["n"] for x in led_w2], default=0) + 1
                    led_w2.append({
                        "n": n_w2, "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "ts": time.time(),
                        "id": tgt["id"], "name": tgt.get("name", ""), "sheet": sheet,
                        "what": "direct(書き込み途中失敗の控え)",
                        "undo": undo_w2, "touched": list(locals().get("touched_pre") or []),
                        "fp": None, "ranges": list(locals().get("after_ranges_pre") or []), "shape": bool(locals().get("wrote")),
                    })
                    del led_w2[:-LEDGER_KEEP]
                    backup_w2 = f"D{n_w2}"
                msg_w2 = f"書き込み途中で失敗（{type(e).__name__}: {e}・" + ("先行分を自動ロールバックしました" if rb_w2 else ("二重実行防止のため停止しました" + (f"。復旧後に ws_undo(backup='{backup_w2}', ok=True) で戻せます" if backup_w2 else ""))) + "）"
                st["direct_last_skip"] = msg_w2[:200]
                ret_w2 = {"ok": False, "partial_write": True, "rolled_back": rb_w2, "target": out_t_w2, "error": msg_w2, "direct": True}
                if backup_w2:
                    ret_w2["backup"] = backup_w2
                return ret_w2
            st["direct_last_skip"] = f"{type(e).__name__}: {e}"[:200]
            return None
        # ここから先は書いた後。失敗してもエンジンの道へは回さない（二重に書かない）
        ranges = ranges_pre
        touched = touched_pre
        notes = []
        led = st.setdefault("direct_ledger", [])
        n = (max([x["n"] for x in led], default=0) + 1)
        after_ranges = after_ranges_pre
        shaped = shaped_pre
        tb_now = next((o["_tb_after"] for o in ops if o.get("_tb_after")), tb)
        if self._fix_note:
            notes.append(self._fix_note)
        writes = writes_pre
        watch = watch_pre
        self._spill_watch = []
        if watch and writes:
            # 見えている映しのすぐ外に書いた → 映している式が #REF!（映しを広げられない）に変わっていたら、すぐ戻して止める（12/3）
            try:
                chk = inline_after if inline_after is not None else self._get(st, tgt["id"], [f"{q(w[0])}!{a1(w[1], w[2], w[1], w[2])}" for w in watch])
                broke = [w for w in watch if (((chk.sheet(w[0]).get("cells") or {}).get((w[1], w[2])) or {}).get("effectiveValue") or {}).get("errorValue")]
            except Exception:
                broke = []
            if broke:
                self._call(st, "POST", SHEETS + tgt["id"] + ":batchUpdate", json={"requests": undo})
                out_t = {k: tgt[k] for k in ("id", "name", "kind", "url") if tgt.get(k)}
                out_t["sheet"] = sheet
                where = "・".join(sorted({a1(r1, c1, r2, c2) for s_, r1, c1, r2, c2 in touched if r1 and s_ == sheet}))[:60] or "書いた所"
                return {"ok": False, "blocked": True, "spill": True, "target": out_t, "changed": [], "backup": 0, "direct": True,
                        "error": self._spill_text(where, ((broke[0][1], broke[0][2]), broke[0][4])) + "（書いた直後に式が #REF! になったので、すぐ元に戻しました）"}
        after, fp = None, None
        if writes:     # 値を書いたときは、新しいエラーを返事に入れるので、ここで読み直す（1 往復で取れていればそのまま使う）
            try:
                after = inline_after if inline_after is not None else self._get(st, tgt["id"], after_ranges)
                fp = self._fp(after, touched)
                if tim:
                    tim.lap("直接:読み直す")
            except Exception as e:
                notes.append(f"書いた後の読み直しに失敗しました（{type(e).__name__}）。戻すときは人の手直しを確かめられないので ok=True が要ります")
        elif inline_after is not None:
            fp = self._fp(inline_after, touched)
        else:          # 書式などで updatedSpreadsheet が無いときは返事を先に返し、指紋は裏で取る
            fp = "pending"
            self._fp_later(n, st["direct_token"]["token"], tgt["id"], after_ranges, touched)
        if after is not None and tb_now and not (shaped and tb_now is tb):
            self.mgr._after_light = (tgt["id"], sheet, {"snap": after, "table": tb_now, "sheet": sheet})
        e0, e1 = self._errors(before, touched), (self._errors(after, touched) if after else {})
        news = [f"{k} {v}" for k, v in e1.items() if k not in e0]
        if shaped and news:
            # 列を差し込むと元からあったエラーのセルも右へずれる。エラーの種類ごとの数が増えた分だけを新しいエラーとする
            from collections import Counter
            more = Counter(e1.values()) - Counter(e0.values())
            news = [f"{k} {v}" for k, v in e1.items() if more.get(v, 0) > 0 and not more.subtract({v: 1})]
        if news:
            notes.append("新しいエラー: " + "・".join(news[:5]) + (f" ほか {len(news) - 5} 件" if len(news) > 5 else ""))
        led.append({"n": n, "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "ts": time.time(), "id": tgt["id"], "name": tgt.get("name", ""),
                    "sheet": sheet, "what": " ／ ".join(changed)[:120], "undo": undo, "touched": touched,
                    "fp": fp, "ranges": after_ranges, "shape": shaped or any(o.get("shelf") in ("write", "clear.values", "clear.all", "sort", "rows.insert", "cols.insert", "sheet.rename") for o in ops)})
        del led[:-LEDGER_KEEP]
        if shaped or any(o.get("shelf") in ("write", "clear.values", "clear.all", "sort", "rows.insert", "cols.insert", "sheet.rename") for o in ops):
            st.pop("table_cache", None)      # 値やシート名が変わったので、次の頼みで表の形を見直す
        elif any(o.get("shelf") in ("sheet.add", "sheet.copy") for o in ops):
            tc_cur = st.get("table_cache")
            if isinstance(tc_cur, dict) and tc_cur.get("id") == tgt.get("id"):
                shs_cur = tc_cur.setdefault("sheets", [])
                for o in ops:
                    add_nm = (o.get("as") if o.get("shelf") == "sheet.copy" else o.get("name")) if o.get("shelf") in ("sheet.add", "sheet.copy") else None
                    if add_nm and add_nm not in shs_cur:
                        shs_cur.append(add_nm)
        out_t = {k: tgt[k] for k in ("id", "name", "kind", "url") if tgt.get(k)}
        out_t["sheet"] = (
            next((o.get("to") for o in ops if o.get("shelf") == "sheet.rename" and (o.get("name") or sheet) == sheet), None)
            or next((o.get("as") for o in ops if o.get("shelf") == "sheet.copy" and o.get("as")), None)
            or next((o.get("name") for o in ops if o.get("shelf") == "sheet.add" and o.get("name")), None)
            or sheet
        )
        already = getattr(self, "_last_already", []) or []
        if already:
            notes.append(f"すでに書式が当たっている範囲はスキップしました: {'・'.join(already)}")
        insights = []
        diff_cells = []
        verify = {"ok": True, "checks": [], "mismatch": []}
        if tb and not any(o.get("shelf") in ("sheet.rename", "sheet.delete", "sheet.add", "sheet.copy") for o in ops):
            try:
                import gas_ws_insights
                snap_ins = after or before
                # 行・列を差し込んで今の形が分からないときは、ここでは見ない（呼んだ側が表を見直してから気づきを出す）
                insights = None if (shaped and tb_now is tb) else gas_ws_insights.analyze_from_snapshot(snap_ins, out_t["sheet"], tb_now, ops=ops)
                if after and shaped:
                    # 列を差し込んだ後は前と後でセルの番地がずれるので、前→後の比べはせず、今の形が分かれば検算だけする
                    if tb_now is not tb:
                        v_grid, f_grid, _ = snapshot_to_grids(after, out_t["sheet"], tb_now)
                        verify = gas_ws_insights.verify_after_do(tb_now, v_grid, f_grid, ops=ops)
                elif after:
                    b_map = snapshot_cell_map(before, sheet)
                    a_map = snapshot_cell_map(after, out_t["sheet"])
                    # 前→後は触ったセルだけで比べる（読み直しは表全体、撃つ前の読みは触るセルだけなので）
                    _rects = [(r1, c1, r2, c2) for s_, r1, c1, r2, c2 in touched if r1 and s_ in (sheet, out_t["sheet"])]
                    _in = lambda k: any(r1 <= k[0] <= r2 and c1 <= k[1] <= c2 for r1, c1, r2, c2 in _rects)
                    a_map = {k: v for k, v in a_map.items() if _in(k)}
                    b_map = {k: v for k, v in b_map.items() if _in(k)}
                    diff_cells = gas_ws_insights.diff_cell_values(b_map, a_map)
                    v_grid, f_grid, _ = snapshot_to_grids(after, out_t["sheet"], tb)
                    verify = gas_ws_insights.verify_after_do(tb, v_grid, f_grid, ops=ops)
            except Exception:
                insights = []
        return {
            "ok": True,
            "target": out_t,
            "changed": changed,
            "notes": notes,
            "remaining": [],
            "backup": f"D{n}",
            "direct": True,
            "insights": insights,
            "diff_cells": diff_cells,
            "verify": verify,
            **({"cols_shifted": True} if shaped else {}),
        }

    # ------------------------------------------------------------ script の速い道
    def _try_script(self, st, tgt, op, tim=None, dry_run=False):
        """AI が書いた GAS のコードを代わりの上で走らせ、書く分を 1 回で撃つ。
        dry_run=True のときは本番へ一切書かず差分プレビューのみを返す。乗らなければ None（エンジンの道へ。まだ何も書いていない）"""
        t_start = time.perf_counter()
        is_dry = bool(dry_run or getattr(self, "dry_run", False) or op.get("dry_run"))
        commit_token = str(op.get("commit_token") or "").strip()
        code = str(op.get("code") or "")
        if not code.strip() and not commit_token:
            return None
        tc = self.mgr._cached_table(st, tgt) or {}
        shs = [s for s in (op.get("sheets") or []) if s]
        sheet = op.get("sheet") or (shs[0] if shs else "") or tgt.get("sheet") or tc.get("sheet") or ""
        out_t = {k: tgt[k] for k in ("id", "name", "kind", "url") if tgt.get(k)}
        out_t["sheet"] = sheet
        is_ok = bool(getattr(self, "ok", False))

        # 2段階確定（commit_token）: 直前ドライラン済みのプランを再計算なしで即反映
        if commit_token and not is_dry:
            plan = _pop_dryrun_plan(commit_token, tgt["id"], sheet)
            if plan is None:
                return {"ok": False, "blocked": True, "target": out_t,
                        "error": f"確定トークン「{commit_token}」が見つからないか有効期限（{int(TURBO_COMMIT_PLAN_TTL)}秒）切れです。もう一度ドライランしてください"}
            pv_pl = plan.get("preview") or {}
            ow_pl = int(pv_pl.get("overwriteCells") or 0)
            cl_pl = int(pv_pl.get("clearedCells") or 0)
            if not is_ok and (plan.get("needs_ok") or ow_pl >= TURBO_SAFE_OVERWRITE_LIMIT or cl_pl >= TURBO_SAFE_CLEARED_LIMIT):
                # 承認が足りなければプランを戻して確認を求める
                with _TURBO_DRYRUN_LOCK:
                    _TURBO_DRYRUN_PLANS[commit_token] = plan
                return {"ok": False, "blocked": True, "safety_lock": True, "target": out_t,
                        "error": f"このプランの確定には承認（ok=True）が必要です（上書き {ow_pl} セル・消去 {cl_pl} セル）",
                        "preview": pv_pl, "diff_cells": plan.get("diff_cells") or [], "direct": True, "script_fast": True}
            try:
                pre = plan["pre"]
                out = plan["out"]
                reqs = plan["reqs"]
                wrote = bool(plan["wrote"])
                notes_pre = list(plan.get("notes_pre") or [])
                notes_pre.append(f"ドライラン確定（token={commit_token}・再計算スキップ）")
                touched = plan["touched"]
                whole = bool(plan["whole"])
                after_ranges = plan["after_ranges"]
                resp_ranges = plan["resp_ranges"]
                inline_after = None
                if reqs:
                    inline_after = self._post_batch_with_after(st, tgt["id"], reqs, resp_ranges)
                    _invalidate_dryrun_cache(tgt["id"])
                if tim:
                    tim.lap("直接:確定撃つ")
            except PartialBatchWriteError as pe:
                _invalidate_dryrun_cache(tgt["id"])
                return self._recover_partial_batch_write(st, tgt, out_t, sheet, out, touched, after_ranges, wrote, pe)
            except Exception as e:
                st["direct_last_skip"] = f"commit: {type(e).__name__}: {e}"[:200]
                return {"ok": False, "target": out_t, "error": f"確定反映に失敗しました: {e}"}
            notes = list(notes_pre)
            if not reqs:
                notes.append("書き換える所はありませんでした（何も書いていません）")
                log_turbo_event("ok", code="COMMIT_NOOP", detail="reqs=0", reason="",
                                elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet=sheet)
                return {"ok": True, "target": out_t, "changed": [], "notes": notes, "remaining": [], "backup": 0, "direct": True, "script_fast": True, "committed": True}
            led = st.setdefault("direct_ledger", [])
            n = (max([x["n"] for x in led], default=0) + 1)
            after, fp = inline_after, None
            if wrote:
                try:
                    if after is None:
                        after = self._get(st, tgt["id"], after_ranges)
                    fp = self._fp(after, touched)
                    try:
                        e0 = self._errors(Snapshot(pre), touched)
                    except Exception:
                        e0 = {}
                    news = [f"{k} {v}" for k, v in self._errors(after, touched).items() if k not in e0]
                    if news:
                        notes.append("新しいエラー: " + "・".join(news[:5]) + (f" ほか {len(news) - 5} 件" if len(news) > 5 else ""))
                    if tim:
                        tim.lap("直接:確定読み直す")
                except Exception as e:
                    notes.append(f"書いた後の読み直しに失敗しました（{type(e).__name__}）。戻すときは人の手直しを確かめられないので ok=True が要ります")
            elif after is not None:
                fp = self._fp(after, touched)
            else:
                fp = "pending"
                tok_str = ((st.get("direct_token") or {}).get("token")) or ""
                if tok_str:
                    self._fp_later(n, tok_str, tgt["id"], after_ranges, touched)
            changed = list(out.get("changed") or [])
            led.append({"n": n, "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "ts": time.time(), "id": tgt["id"], "name": tgt.get("name", ""),
                        "sheet": sheet, "what": ("script: " + (op.get("why") or " ／ ".join(changed)))[:120], "undo": out.get("undo") or [],
                        "touched": touched, "fp": fp, "ranges": after_ranges, "shape": wrote})
            del led[:-LEDGER_KEEP]
            if wrote:
                st.pop("table_cache", None)
            log_turbo_event("ok", code="COMMIT_APPLIED", detail=f"reqs={len(reqs)}", reason="",
                            elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet=sheet)
            return {"ok": True, "target": out_t, "changed": changed, "notes": notes, "remaining": [], "backup": f"D{n}",
                    "direct": True, "script_fast": True, "committed": True, "diff_cells": plan.get("diff_cells") or []}

        def _dry_abort(err_msg):
            return {"ok": False, "dry_run": True, "blocked": True, "target": out_t, "error": err_msg, "direct": True, "script_fast": True}

        deny_hit = _check_script_deny_guard(code)
        if deny_hit:
            msg = "script: 消す・外に届く手はエンジンの道で確かめる"
            st["direct_last_skip"] = msg
            log_turbo_event("fallback", code="GUARD_DENY", detail=deny_hit, reason=msg,
                            elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet=sheet)
            return _dry_abort(f"ドライラン対象外の命令（{deny_hit}）のため何も書かずに止めました") if is_dry else None
        needs_ok_for_commit = _check_script_delete_guard(code, ok=False) is not None
        del_hit = _check_script_delete_guard(code, ok=(is_ok or is_dry))
        if del_hit:
            msg = "script: 消す・外に届く手はエンジンの道で確かめる"
            st["direct_last_skip"] = msg
            log_turbo_event("fallback", code="GUARD_DELETE", detail=del_hit, reason=msg,
                            elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet=sheet)
            return _dry_abort(f"ドライラン対象外の削除命令（{del_hit}）のため何も書かずに止めました") if is_dry else None
        if not sheet:
            msg = "script: 対象のシートが分からない"
            st["direct_last_skip"] = msg
            log_turbo_event("fallback", code="NO_SHEET", detail="no_sheet", reason=msg,
                            elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet="")
            return _dry_abort("対象シートが特定できないためドライランを止めました") if is_dry else None
        known_sheets = [s for s in (tc.get("sheets") or []) if s]
        want_sheets = extract_script_sheets(code, sheet, extra_sheets=shs, known_sheets=known_sheets or None)
        fetch_sheets = [s for s in want_sheets if s in known_sheets] if known_sheets else list(want_sheets)
        if not fetch_sheets:
            fetch_sheets = [sheet]
        if len(fetch_sheets) > TURBO_MAX_PREFETCH_SHEETS:
            msg = f"script: 対象シートが多すぎる（{len(fetch_sheets)} シート）"
            st["direct_last_skip"] = msg
            log_turbo_event("fallback", code="MULTI_SHEET_LIMIT", detail=",".join(fetch_sheets[:4]), reason=msg,
                            elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet=sheet)
            return _dry_abort(msg) if is_dry else None
        # 3万セル超の大きいシート（または明示 partial_range 指定時）は狭い範囲だけ部分読みする
        partial_range = str(op.get("partial_range") or "").strip().upper()
        if not partial_range and len(fetch_sheets) == 1:
            dims_map = tc.get("sheet_dims") or {}
            d_sh = dims_map.get(sheet) if isinstance(dims_map, dict) else None
            est_r = int((d_sh or {}).get("maxRows") or (d_sh or {}).get("rows") or 0)
            est_c = int((d_sh or {}).get("maxCols") or (d_sh or {}).get("cols") or 0)
            if est_r * est_c > TURBO_LARGE_CELLS:
                partial_range = infer_large_sheet_partial_range(code, max_rows=est_r, max_cols=est_c)
        fb_logged = False
        cache_key = (tgt["id"], tuple(fetch_sheets), partial_range)
        try:
            _, fields = _script_core()
            pre, box = None, getattr(self.mgr, "_script_pre", None)
            self.mgr._script_pre = None
            if is_dry:
                with _TURBO_DRYRUN_LOCK:
                    ent = _TURBO_DRYRUN_CACHE.get(cache_key)
                    if ent and (time.time() - ent["ts"]) <= TURBO_DRYRUN_CACHE_TTL:
                        pre = ent["json"]
            if pre is None and len(fetch_sheets) == 1 and fetch_sheets[0] == sheet and box and box.get("sid") == tgt["id"] and box.get("sheet") == sheet and str(box.get("partial_range") or "") == partial_range:
                box["th"].join(30)
                pre = box.get("json")
            if pre is None:
                if partial_range and len(fetch_sheets) == 1:
                    params = [("ranges", f"{q(sheet)}!{partial_range}"), ("fields", fields)]
                else:
                    params = [("ranges", q(s)) for s in fetch_sheets] + [("fields", fields)]
                try:
                    pre = self._call(st, "GET", SHEETS + tgt["id"], params=params)
                except Exception as e_get:
                    if len(fetch_sheets) > 1 and "Unable to parse range" in str(e_get):
                        meta = self._call(st, "GET", SHEETS + tgt["id"], params=[("fields", "sheets(properties(title))")])
                        known_sheets = [
                            (sh.get("properties") or {}).get("title")
                            for sh in (meta.get("sheets") or [])
                            if (sh.get("properties") or {}).get("title")
                        ]
                        fetch_sheets = [s for s in want_sheets if s in known_sheets] or [sheet]
                        params = [("ranges", q(s)) for s in fetch_sheets] + [("fields", fields)]
                        pre = self._call(st, "GET", SHEETS + tgt["id"], params=params)
                    else:
                        raise
            if pre is not None and is_dry:
                with _TURBO_DRYRUN_LOCK:
                    _TURBO_DRYRUN_CACHE[cache_key] = {"ts": time.time(), "json": pre}
            if tim:
                tim.lap("直接:読む")
            job = {"src": 'function __ws_script__() {\n"use strict";\nvar ss = SpreadsheetApp.getActive();\nvar sheet = ss.getActiveSheet();\n'
                          + code + "\n}",
                   "name": "__ws_script__", "ssId": tgt["id"], "sheetName": sheet, "selection": "", "pre": pre, "dryRun": is_dry,
                   "guardDelete": bool(not is_ok and not is_dry)}
            if partial_range:
                job["partialRange"] = partial_range
            if known_sheets:
                job["allSheetNames"] = list(known_sheets)
            out = run_script_core(job)
            if tim:
                tim.lap("直接:代わりで走らせる")
            if not isinstance(out, dict) or out.get("kind") != "done":
                reason = str((out or {}).get("reason") or "代わりで走らない")
                fb_code = str((out or {}).get("code") or "CORE_FALLBACK")
                fb_detail = str((out or {}).get("detail") or reason)
                log_turbo_event("fallback", code=fb_code, detail=fb_detail, reason=reason,
                                elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet=sheet)
                fb_logged = True
                if is_dry:
                    return _dry_abort(f"ドライラン非対応の命令（{fb_detail}）のため何も書かずに止めました")
                raise Skip("script: " + reason)
            reqs = out.get("requests") or []
            wrote = bool(out.get("valuesWritten"))
            preview = out.get("preview") or {}
            pv_diffs = format_preview_diff_cells(preview, primary_sheet=sheet)
            notes_pre = []
            if partial_range:
                notes_pre.append(f"大きいシート部分読み（{partial_range}）")
            if out.get("retText"):
                notes_pre.append("script の返り値: " + out["retText"])
            if out.get("toasts"):
                notes_pre.append("script の知らせ: " + " / ".join(out["toasts"])[:300])
            if out.get("logs"):
                notes_pre.append("script のログ: " + " / ".join(out["logs"][:10])[:300])
            sid_of = {}
            max_dims = {}
            for shj in pre.get("sheets") or []:
                pr = shj.get("properties") or {}
                sh_title = pr.get("title")
                sid_of[pr.get("sheetId")] = sh_title
                gp = pr.get("gridProperties") or {}
                if sh_title:
                    max_dims[sh_title] = [int(gp.get("rowCount") or 0), int(gp.get("columnCount") or 0)]
            for sh_nm, sh_info in (out.get("sheets") or {}).items():
                if isinstance(sh_info, dict) and sh_info.get("maxRows") and sh_info.get("maxCols"):
                    max_dims[sh_nm] = [int(sh_info["maxRows"]), int(sh_info["maxCols"])]
            raw_touched = []
            whole_sheets = set()
            for rq in reqs:
                body = next(iter(rq.values())) if isinstance(rq, dict) and rq else {}
                if not isinstance(body, dict):
                    whole_sheets.add(sheet)
                    continue
                g = body.get("range")
                if isinstance(g, dict) and "startRowIndex" in g and "startColumnIndex" in g:
                    shn = sid_of.get(g.get("sheetId", 0), sheet)
                    raw_touched.append((shn, g["startRowIndex"] + 1, g["startColumnIndex"] + 1,
                                        g.get("endRowIndex", g["startRowIndex"] + 1), g.get("endColumnIndex", g["startColumnIndex"] + 1)))
                else:
                    rq_sid = None
                    if isinstance(g, dict) and "sheetId" in g:
                        rq_sid = g.get("sheetId")
                    elif isinstance(body.get("properties"), dict) and "sheetId" in body["properties"]:
                        rq_sid = body["properties"].get("sheetId")
                    elif isinstance(body.get("filter"), dict) and isinstance(body["filter"].get("range"), dict):
                        rq_sid = body["filter"]["range"].get("sheetId")
                    elif "sheetId" in body:
                        rq_sid = body.get("sheetId")
                    whole_sheets.add(sid_of.get(rq_sid, sheet) if rq_sid is not None else sheet)
            touched = []
            for s, r1, c1, r2, c2 in raw_touched:
                lim = max_dims.get(s)
                if lim and lim[0] > 0 and lim[1] > 0:
                    if r1 > lim[0] or c1 > lim[1]:
                        whole_sheets.add(s)
                        continue
                    r2 = min(r2, lim[0])
                    c2 = min(c2, lim[1])
                touched.append((s, r1, c1, r2, c2))
            touched = sorted(set(touched))
            for ws in sorted(whole_sheets):
                touched.append((ws, 0, 0, 0, 0))
            whole = sheet in whole_sheets
            touched_cells = sum((r2 - r1 + 1) * (c2 - c1 + 1) for _, r1, c1, r2, c2 in touched if r1)
            huge_touch = touched_cells > 10_000
            if huge_touch:
                # 1万セル超の一括更新では巨大な応答ペイロード（30MB超）を避け、指紋は代表先頭60行で取る
                touched = [(s, r1, c1, min(r2, r1 + 59), min(c2, c1 + 25)) if r1 else (s, 0, 0, 0, 0) for s, r1, c1, r2, c2 in touched]
            after_ranges = sorted({f"{q(s)}!{a1(r1, c1, r2, c2)}" for s, r1, c1, r2, c2 in touched if r1} | {f"{q(ws)}!A1:Z60" for ws in whole_sheets})
            resp_ranges = [] if huge_touch else sorted(set(after_ranges) | ({f"{q(sheet)}!A1:Z60"} if wrote else set()))
            # 0.01秒ドライラン: 本番へ 1 文字も書かず差分プレビュー＋確定トークンを返却
            if is_dry:
                elapsed_ms = (time.perf_counter() - t_start) * 1000
                tk_out = ""
                if reqs:
                    tk_out = _save_dryrun_plan(tgt["id"], sheet, {
                        "pre": pre, "out": out, "reqs": reqs, "wrote": wrote, "preview": preview,
                        "diff_cells": pv_diffs, "notes_pre": list(notes_pre), "touched": touched,
                        "whole": whole, "after_ranges": after_ranges, "resp_ranges": resp_ranges,
                        "needs_ok": bool(needs_ok_for_commit or out.get("usedDeleteOp")),
                    })
                    notes_pre.append(f"確定トークン: {tk_out}（{int(TURBO_COMMIT_PLAN_TTL)}秒以内なら commit_token で再計算なし即反映）")
                log_turbo_event("dry_run", code="PREVIEW",
                                detail=f"cells={preview.get('totalCells', 0)},val={preview.get('valueCells', 0)}",
                                reason="", elapsed_ms=elapsed_ms, sheet=sheet)
                return {
                    "ok": True,
                    "dry_run": True,
                    "commit_token": tk_out,
                    "target": out_t,
                    "changed": list(out.get("changed") or []),
                    "notes": notes_pre,
                    "remaining": [],
                    "backup": 0,
                    "direct": True,
                    "script_fast": True,
                    "preview": preview,
                    "diff_cells": pv_diffs,
                    "dry_run_ms": round(elapsed_ms, 1),
                }
            # ホワイトリスト型安全ロック: 未承認（ok=False）の大量上書き・大量消去は本番送信前に自動停止
            ow_cnt = int(preview.get("overwriteCells") or 0)
            cl_cnt = int(preview.get("clearedCells") or 0)
            if not is_ok and (ow_cnt >= TURBO_SAFE_OVERWRITE_LIMIT or cl_cnt >= TURBO_SAFE_CLEARED_LIMIT):
                msg = f"大量の既存データ変更（上書き {ow_cnt} セル・消去 {cl_cnt} セル）を検知したため、本番へ書かずに止めました"
                log_turbo_event("blocked", code="SAFETY_LOCK", detail=f"overwrite={ow_cnt},cleared={cl_cnt}",
                                reason=msg, elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet=sheet)
                return {
                    "ok": False,
                    "blocked": True,
                    "safety_lock": True,
                    "target": out_t,
                    "error": msg,
                    "preview": preview,
                    "diff_cells": pv_diffs,
                    "direct": True,
                    "script_fast": True,
                }
            inline_after = None
            if reqs:
                inline_after = self._post_batch_with_after(st, tgt["id"], reqs, resp_ranges)
                _invalidate_dryrun_cache(tgt["id"])
            if tim:
                tim.lap("直接:撃つ")
        except PartialBatchWriteError as pe:
            _invalidate_dryrun_cache(tgt["id"])
            return self._recover_partial_batch_write(st, tgt, out_t, sheet, out, touched, after_ranges, wrote, pe)
        except (Skip, DirectError) as e:
            st["direct_last_skip"] = str(e)[:200]
            if not fb_logged:
                log_turbo_event("fallback", code=type(e).__name__.upper(), detail=str(e)[:120], reason=str(e)[:200],
                                elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet=sheet)
            return _dry_abort(f"ドライランを実行できませんでした（{e}）") if is_dry else None
        except Exception as e:
            msg = f"script: {type(e).__name__}: {e}"[:200]
            st["direct_last_skip"] = msg
            if not fb_logged:
                log_turbo_event("fallback", code=type(e).__name__.upper(), detail=str(e)[:120], reason=msg,
                                elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet=sheet)
            return _dry_abort(f"ドライランでエラーが起きました（{msg}）") if is_dry else None
        # ここから先は書いた後。失敗してもエンジンの道へは回さない（二重に書かない）
        notes = list(notes_pre)
        if not reqs:
            notes.append("書き換える所はありませんでした（何も書いていません）")
            log_turbo_event("ok", code="NOOP", detail="reqs=0", reason="",
                            elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet=sheet)
            return {"ok": True, "target": out_t, "changed": [], "notes": notes, "remaining": [], "backup": 0, "direct": True, "script_fast": True}
        led = st.setdefault("direct_ledger", [])
        n = (max([x["n"] for x in led], default=0) + 1)
        after, fp = inline_after, None
        if wrote:      # 値を書いたときは読み直して、新しいエラーを返事に入れる（1 往復で取れていればそのまま使う）
            try:
                if after is None:
                    after = self._get(st, tgt["id"], after_ranges)
                fp = self._fp(after, touched)
                try:
                    e0 = self._errors(Snapshot(pre), touched)
                except Exception:
                    e0 = {}
                news = [f"{k} {v}" for k, v in self._errors(after, touched).items() if k not in e0]
                if news:
                    notes.append("新しいエラー: " + "・".join(news[:5]) + (f" ほか {len(news) - 5} 件" if len(news) > 5 else ""))
                if tim:
                    tim.lap("直接:読み直す")
            except Exception as e:
                notes.append(f"書いた後の読み直しに失敗しました（{type(e).__name__}）。戻すときは人の手直しを確かめられないので ok=True が要ります")
        elif after is not None:
            fp = self._fp(after, touched)
        else:
            fp = "pending"
            self._fp_later(n, st["direct_token"]["token"], tgt["id"], after_ranges, touched)
        tb_sc = tc.get("table")
        if not tb_sc and pre.get("sheets"):
            try:
                d_sh0 = pre["sheets"][0]
                rd0 = ((d_sh0.get("data") or [{}])[0]).get("rowData") or []
                tb_sc = _find_table_direct(rd0, merges=d_sh0.get("merges") or [])
            except Exception:
                tb_sc = None
        if after is not None and tb_sc:
            self.mgr._after_light = (tgt["id"], sheet, {"snap": after, "table": tb_sc, "sheet": sheet})
        insights, diff_cells, verify = [], [], {"ok": True, "checks": [], "mismatch": []}
        if after is not None and tb_sc:
            try:
                import gas_ws_insights
                pre_snap = Snapshot(pre)
                insights = gas_ws_insights.analyze_from_snapshot(after, sheet, tb_sc, ops=[op])
                if wrote:
                    b_map = snapshot_cell_map(pre_snap, sheet)
                    a_map = snapshot_cell_map(after, sheet)
                    if not whole:
                        _rects = [(r1, c1, r2, c2) for s_, r1, c1, r2, c2 in touched if r1 and s_ == sheet]
                        _in = lambda k: any(r1 <= k[0] <= r2 and c1 <= k[1] <= c2 for r1, c1, r2, c2 in _rects)
                        a_map = {k: v for k, v in a_map.items() if _in(k)}
                        b_map = {k: v for k, v in b_map.items() if _in(k)}
                    diff_cells = gas_ws_insights.diff_cell_values(b_map, a_map)
                    v_grid, f_grid, _ = snapshot_to_grids(after, sheet, tb_sc)
                    verify = gas_ws_insights.verify_after_do(tb_sc, v_grid, f_grid, ops=[op])
            except Exception:
                insights = []
        changed = list(out.get("changed") or [])
        led.append({"n": n, "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "ts": time.time(), "id": tgt["id"], "name": tgt.get("name", ""),
                    "sheet": sheet, "what": ("script: " + (op.get("why") or " ／ ".join(changed)))[:120], "undo": out.get("undo") or [],
                    "touched": touched, "fp": fp, "ranges": after_ranges, "shape": wrote})
        del led[:-LEDGER_KEEP]
        if wrote:
            st.pop("table_cache", None)
        log_turbo_event("ok", code="APPLIED", detail=f"reqs={len(reqs)}", reason="",
                        elapsed_ms=(time.perf_counter() - t_start) * 1000, sheet=sheet)
        return {"ok": True, "target": out_t, "changed": changed, "notes": notes, "remaining": [], "backup": f"D{n}",
                "direct": True, "script_fast": True, "insights": insights, "diff_cells": diff_cells, "verify": verify}

    # ------------------------------------------------------------ 裏の指紋
    def _fp_later(self, n, token, sid, ranges, touched):
        fields = ("sheets(properties(sheetId,title,index,hidden,tabColorStyle,gridProperties(frozenRowCount,frozenColumnCount,hideGridlines)),"
                  "basicFilter,merges,conditionalFormats,data(startRow,startColumn,rowData(values(userEnteredFormat,userEnteredValue,note,dataValidation,effectiveValue(errorValue))),"
                  "columnMetadata(pixelSize,hiddenByUser),rowMetadata(pixelSize,hiddenByUser)))")

        def run():
            try:
                r = _FP_SESSION.get(SHEETS + sid, headers={"Authorization": "Bearer " + token},
                                    params=[("ranges", x) for x in ranges] + [("fields", fields)], timeout=30)
                fp = self._fp(Snapshot(r.json()), touched) if r.status_code == 200 else None
            except Exception:
                fp = None
            with _FP_LOCK:
                try:
                    d = json.loads(FP_FILE.read_text(encoding="utf-8"))
                except Exception:
                    d = {}
                d[str(n)] = fp
                keys = sorted(d, key=lambda k: int(k))[-LEDGER_KEEP:]
                FP_FILE.write_text(json.dumps({k: d[k] for k in keys}), encoding="utf-8")

        th = threading.Thread(target=run, daemon=False)     # 道具が終わる前に指紋を書き切る（daemon にしない）
        _PENDING[n] = th
        th.start()

    @staticmethod
    def _fp_of(item):
        if item.get("fp") != "pending":
            return item.get("fp")
        th = _PENDING.get(item["n"])
        if th:
            th.join(10)
        try:
            return json.loads(FP_FILE.read_text(encoding="utf-8")).get(str(item["n"]))
        except Exception:
            return None

    # ------------------------------------------------------------ 戻す
    def latest(self, st, target_id):
        for it in reversed(st.get("direct_ledger") or []):
            if it["id"] == target_id and not it.get("undone"):
                return it
        return None

    def undo(self, st, item, ok=False):
        if item.get("kind") == "doc":
            if not ok:
                doc_now = self._doc_get(st, item["id"])
                want = self._fp_of(item)
                if want is None or self._doc_fp(doc_now) != want:
                    return {"ok": False, "needs_ok": True,
                            "error": f"道具が書いた後に手で直した所があります（戻すと消えます）: {item['what']}。それでも戻すなら ok=True"}
            for undo_chunk in chunk_batch_requests(item["undo"]):
                self._call(st, "POST", DOCS + item["id"] + ":batchUpdate", json={"requests": undo_chunk})
            item["undone"] = True
            return {"ok": True}
        if not ok:
            snap = self._get(st, item["id"], sorted(set(item["ranges"]) | {f"{q(s)}!{a1(r1, c1, r2, c2)}" for s, r1, c1, r2, c2 in item["touched"] if r1}))
            want = self._fp_of(item)
            if want is None or self._fp(snap, item["touched"]) != want:
                return {"ok": False, "needs_ok": True,
                        "error": f"道具が書いた後に手で直した所があります（戻すと消えます）: {item['what']}。それでも戻すなら ok=True"}
        for undo_chunk in chunk_batch_requests(item["undo"]):
            self._call(st, "POST", SHEETS + item["id"] + ":batchUpdate", json={"requests": undo_chunk})
        item["undone"] = True
        if item.get("shape", True):      # 値やシート名を戻したときだけ、表の形を見直す（書式だけなら形は変わらない）
            st.pop("table_cache", None)
        return {"ok": True}

    # ------------------------------------------------------------ Docs ターボ（Google Docs API v1 直接の道）
    def _doc_get(self, st, doc_id):
        return self._call(st, "GET", DOCS + doc_id)

    @staticmethod
    def _doc_iter_text_runs(content_list):
        """Docs API の body.content から (paragraph_no, startIndex, endIndex, text) を順に列挙する"""
        runs = []
        p_no = 0
        for el in (content_list or []):
            if "paragraph" in el:
                p_no += 1
                for pe in (el["paragraph"].get("elements") or []):
                    tr = pe.get("textRun")
                    if tr and isinstance(tr.get("content"), str):
                        s_i = int(pe.get("startIndex") or 0)
                        e_i = int(pe.get("endIndex") or (s_i + len(tr["content"])))
                        runs.append((p_no, s_i, e_i, tr["content"]))
            elif "table" in el:
                p_no += 1
                for row in (el["table"].get("tableRows") or []):
                    for cell in (row.get("tableCells") or []):
                        for sub in (cell.get("content") or []):
                            if "paragraph" in sub:
                                for pe in (sub["paragraph"].get("elements") or []):
                                    tr = pe.get("textRun")
                                    if tr and isinstance(tr.get("content"), str):
                                        s_i = int(pe.get("startIndex") or 0)
                                        e_i = int(pe.get("endIndex") or (s_i + len(tr["content"])))
                                        runs.append((p_no, s_i, e_i, tr["content"]))
        return runs

    @classmethod
    def _doc_fp(cls, doc_json):
        body = (doc_json.get("body") or {}).get("content") or []
        full = "".join(t for _, _, _, t in cls._doc_iter_text_runs(body))
        return hashlib.sha1(full.encode("utf-8")).hexdigest()[:16]

    def _look_doc_raw(self, st, tgt):
        """Google Docs API v1 を直接叩いて actLook_ 互換の文書概要を返す。非対応・エラー時は None でエンジンへフォールバック。"""
        doc_id = tgt.get("id")
        if not doc_id or st.get("direct_off"):
            return None
        try:
            doc = self._doc_get(st, doc_id)
            title = doc.get("title") or tgt.get("name") or ""
            content = (doc.get("body") or {}).get("content") or []
            blocks = [el for el in content if "paragraph" in el or "table" in el]
            headings = []
            outline = []
            for idx, el in enumerate(blocks):
                if "paragraph" in el:
                    p = el["paragraph"]
                    txt = "".join(
                        (pe.get("textRun") or {}).get("content") or ""
                        for pe in (p.get("elements") or [])
                    ).rstrip("\r\n")
                    style = (p.get("paragraphStyle") or {}).get("namedStyleType") or ""
                    m_h = re.fullmatch(r"HEADING_([1-6])", style)
                    if m_h:
                        headings.append({"no": idx, "level": int(m_h.group(1)), "text": txt})
                    if idx < 80:
                        prefix = "L" if p.get("bullet") else "P"
                        outline.append(f"{idx}: {prefix} {txt[:40]}")
                elif "table" in el:
                    n_rows = len(el["table"].get("tableRows") or [])
                    if idx < 80:
                        outline.append(f"{idx}: T 〔表 {n_rows}行〕")
            return {
                "ok": True,
                "target": {
                    "id": doc_id,
                    "name": title,
                    "kind": "doc",
                    "url": tgt.get("url") or f"https://docs.googleapis.com/document/d/{doc_id}/edit",
                },
                "paragraphs": len(blocks),
                "headings": headings,
                "outline": outline,
                "direct": True,
            }
        except (Skip, DirectError):
            return None
        except Exception as e:
            st["direct_last_skip"] = f"doc.look: {type(e).__name__}: {e}"[:160]
            return None

    def _try_doc_do(self, st, tgt, ops, tim=None, dry_run=False):
        """Google Docs API v1 で doc.replace / プレーン doc.append を直接高速実行する（Undo・ドライラン対応）。乗らなければ None。"""
        if not ops or len(ops) != 1:
            return None
        op = ops[0]
        sh_name = op.get("shelf")
        if sh_name not in DIRECT_DOC_SHELVES:
            return None
        t0 = time.perf_counter()
        doc_id = tgt["id"]
        out_t = {k: tgt[k] for k in ("id", "name", "kind", "url") if tgt.get(k)}
        out_t.setdefault("url", f"https://docs.googleapis.com/document/d/{doc_id}/edit")
        try:
            doc = self._doc_get(st, doc_id)
            if not out_t.get("name") and doc.get("title"):
                out_t["name"] = doc["title"]
            content = (doc.get("body") or {}).get("content") or []
            reqs = []
            undos = []
            changed = []
            notes = []
            samples = []
            if sh_name == "doc.replace":
                find_s = str(op.get("find") or "")
                if not find_s:
                    raise Skip("find が空")
                rep_s = "" if op.get("with") is None else str(op.get("with"))
                match_case = op.get("match_case") is not False
                flags = 0 if match_case else re.IGNORECASE
                pat = re.compile(re.escape(find_s), flags)
                runs = self._doc_iter_text_runs(content)
                hits = []
                for p_no, s_i, _e_i, txt in runs:
                    for m in pat.finditer(txt):
                        ms, me = m.start(), m.end()
                        # 置換後文字列に検索語が含まれる場合の二重置換を回避（doc.gs と同じ挙動）
                        if rep_s and find_s in rep_s:
                            k = rep_s.index(find_s)
                            if ms - k >= 0 and txt[ms - k:ms - k + len(rep_s)] == rep_s:
                                continue
                        hits.append((p_no, s_i + ms, s_i + me, m.group(0)))
                if not hits:
                    notes.append(f"「{find_s}」は見つかりませんでした")
                    return {"ok": True, "dry_run": bool(dry_run), "target": out_t, "changed": [], "notes": notes, "remaining": [], "backup": 0, "direct": True}
                # 後ろから順に置換するとインデックスがずれない。Undo は正順（昇順の削除→元テキスト挿入）で元に戻る
                hits.sort(key=lambda x: x[1])
                for p_no, hs, he, old_txt in reversed(hits):
                    reqs.append({"deleteContentRange": {"range": {"startIndex": hs, "endIndex": he}}})
                    if rep_s:
                        reqs.append({"insertText": {"location": {"index": hs}, "text": rep_s}})
                    if len(samples) < 20:
                        samples.append({"sheet": "", "a1": f"段落{p_no}", "before": old_txt[:60], "after": rep_s[:60]})
                for _p_no, hs, _he, old_txt in hits:
                    if rep_s:
                        undos.append({"deleteContentRange": {"range": {"startIndex": hs, "endIndex": hs + len(rep_s)}}})
                    undos.append({"insertText": {"location": {"index": hs}, "text": old_txt}})
                ps = sorted({h[0] for h in hits})
                p_str = "・".join(str(x) for x in ps[:6]) + (" ほか" if len(ps) > 6 else "")
                changed.append(f"段落 {p_str} 番目: 「{find_s}」→「{rep_s}」{len(hits)} か所")
            elif sh_name == "doc.append":
                if op.get("under"):
                    raise Skip("under 指定の追記はエンジン経由")
                md = str(op.get("markdown") or "").replace("\r", "")
                lines_md = [ln.strip() for ln in md.split("\n") if ln.strip()]
                if not lines_md:
                    raise Skip("追記内容が空")
                # 見出し・箇条書き・表・装飾・水平線を含む Markdown はエンジン側で正確に描画する
                if any(re.match(r"^(#{1,6}\s|[-*+]\s|\d+[.)]\s|\||-{3,}|\*{3,})", ln) or "*" in ln for ln in lines_md):
                    raise Skip("装飾付き Markdown の追記はエンジン経由")
                para_texts = []
                end_idx = 1
                for el in content:
                    if el.get("endIndex"):
                        end_idx = max(end_idx, int(el["endIndex"]))
                    if "paragraph" in el:
                        pt = "".join((pe.get("textRun") or {}).get("content") or "" for pe in (el["paragraph"].get("elements") or [])).rstrip("\r\n")
                        if pt:
                            para_texts.append(pt)
                if len(lines_md) == 1 and para_texts and para_texts[-1] == lines_md[0]:
                    notes.append("同じ行がすでにあります（変更なし）")
                    return {"ok": True, "dry_run": bool(dry_run), "target": out_t, "changed": [], "notes": notes, "remaining": [], "backup": 0, "direct": True}
                insert_at = max(1, end_idx - 1)
                prefix_nl = "\n" if (para_texts or insert_at > 1) else ""
                ins_text = prefix_nl + "\n".join(lines_md)
                reqs.append({"insertText": {"location": {"index": insert_at}, "text": ins_text}})
                undos.append({"deleteContentRange": {"range": {"startIndex": insert_at, "endIndex": insert_at + len(ins_text)}}})
                samples.append({"sheet": "", "a1": "末尾", "before": "", "after": lines_md[0][:60]})
                changed.append(f"末尾: {len(lines_md)} ブロックを追記")
            if dry_run:
                elapsed_ms = (time.perf_counter() - t0) * 1000
                preview = {
                    "totalCells": len(samples),
                    "valueCells": len(samples),
                    "formatCells": 0,
                    "overwriteCells": len(samples) if sh_name == "doc.replace" else 0,
                    "clearedCells": 0,
                    "samples": samples,
                }
                pv_diffs = format_preview_diff_cells(preview)
                notes_d = ["ドライラン（試し見）のため本番文書には一切書き込んでいません"]
                log_turbo_event("dry_run", code="DOC_PREVIEW", detail=f"reqs={len(reqs)}", reason="", elapsed_ms=elapsed_ms, sheet=out_t.get("name", ""))
                return {
                    "ok": True,
                    "dry_run": True,
                    "target": out_t,
                    "changed": changed,
                    "notes": notes_d,
                    "remaining": [],
                    "backup": 0,
                    "direct": True,
                    "preview": preview,
                    "diff_cells": pv_diffs,
                    "dry_run_ms": round(elapsed_ms, 1),
                }
            if reqs:
                self._call(st, "POST", DOCS + doc_id + ":batchUpdate", json={"requests": reqs})
            if tim:
                tim.lap("直接:文書撃つ")
            doc_after = self._doc_get(st, doc_id)
            fp = self._doc_fp(doc_after)
            led = st.setdefault("direct_ledger", [])
            n = max([x["n"] for x in led], default=0) + 1
            led.append({
                "n": n,
                "kind": "doc",
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "ts": time.time(),
                "id": doc_id,
                "name": out_t.get("name", ""),
                "sheet": "",
                "what": (" ／ ".join(changed))[:120],
                "undo": undos,
                "touched": [],
                "fp": fp,
                "ranges": [],
                "shape": False,
            })
            del led[:-LEDGER_KEEP]
            log_turbo_event("ok", code="DOC_APPLIED", detail=f"reqs={len(reqs)}", reason="",
                            elapsed_ms=(time.perf_counter() - t0) * 1000, sheet=out_t.get("name", ""))
            return {"ok": True, "target": out_t, "changed": changed, "notes": notes, "remaining": [], "backup": f"D{n}", "direct": True}
        except (Skip, DirectError):
            return None
        except Exception as e:
            st["direct_last_skip"] = f"doc.do: {type(e).__name__}: {e}"[:160]
            return None

    # ------------------------------------------------------------ ws_look 直接の道
    def look(self, st, tgt, sheet="", range_str=""):
        """同じ呼び出しの中で同じ表をもう一度読まない（書き込みがあれば覚えを捨てる＝_call）。Sheets API の 1 分 60 回の上限のため"""
        memo = getattr(self.mgr, "_look_memo", None)
        key = (tgt.get("id"), tgt.get("kind"), sheet or "", str(range_str or ""))
        if isinstance(memo, dict) and key in memo:
            return memo[key]
        out = self._look_raw(st, tgt, sheet, range_str)
        if isinstance(memo, dict) and out is not None:
            memo[key] = out
        return out

    def _look_raw(self, st, tgt, sheet="", range_str=""):
        """Sheets API / Docs API を直接叩いて actLook_ 互換の結果を返す。非対応時は None を返しエンジンへフォールバック。"""
        if not tgt.get("id") or st.get("direct_off"):
            return None
        if tgt.get("kind") == "doc":
            return self._look_doc_raw(st, tgt)
        if tgt.get("kind") != "sheet":
            return None
        sid = tgt["id"]
        range_str = str(range_str or "").strip()
        try:
            parsed_range = parse_a1(range_str) if range_str else None
            # トークンを先に確定させて後続の並列呼び出しでの二重取得を防ぐ
            self._token(st)
            meta_fields = (
                "spreadsheetId,properties(title),spreadsheetUrl,namedRanges,"
                "sheets(properties(sheetId,title,gridProperties(rowCount,columnCount,frozenRowCount,frozenColumnCount)),"
                "basicFilter,bandedRanges(range),protectedRanges(range,warningOnly),"
                "rowGroups,columnGroups,"
                # 目（11/27・Excel の materials の写し）: グラフは種類と題だけでなく、横軸・系列の元の範囲と置き場所まで読む。
                # 条件付き書式も読む（撃った後に、何がどこに付いているかを値で確かめられるように）
                "conditionalFormats(ranges,booleanRule(condition(type,values(userEnteredValue)),"
                "format(textFormat(foregroundColor,bold),backgroundColor)),gradientRule(minpoint(color),maxpoint(color))),"
                "charts(chartId,position(overlayPosition(anchorCell)),"
                "spec(title,basicChart(chartType,domains(domain(sourceRange(sources))),series(series(sourceRange(sources)))),"
                "pieChart(legendPosition,domain(sourceRange(sources)),series(sourceRange(sources))))))"
            )
            meta_resp = self._call(st, "GET", SHEETS + sid, params={"fields": meta_fields})
            sheets_meta = meta_resp.get("sheets") or []
            if not sheets_meta or len(sheets_meta) >= 16:
                raise Skip("シート数制限")

            req_sheet = str(sheet or "").strip()
            if req_sheet:
                sh_meta = next((s for s in sheets_meta if (s.get("properties") or {}).get("title") == req_sheet), None)
                if not sh_meta:
                    raise Skip("シートが見つからない")
            else:
                sh_meta = sheets_meta[0]

            sh_props = sh_meta.get("properties") or {}
            sh_name = sh_props.get("title") or ""
            gp = sh_props.get("gridProperties") or {}
            grid_r = int(gp.get("rowCount") or 1000)
            grid_c = int(gp.get("columnCount") or 26)
            max_r = min(max(grid_r, 1), 2000)
            max_c = min(max(grid_c, 1), 60)
            if parsed_range and (parsed_range[2] > max_r or parsed_range[3] > max_c):
                raise Skip("範囲が上限超え")

            detail_fields = _UNIFIED_SHEET_FIELDS
            target_range = f"{q(sh_name)}!A1:{col_letter(max_c)}{max_r}"
            other_names = [
                (s.get("properties") or {}).get("title") or ""
                for s in sheets_meta
                if (s.get("properties") or {}).get("title") != sh_name
            ]

            def _fetch_detail():
                return self._call(st, "GET", SHEETS + sid, params=[("ranges", target_range), ("fields", detail_fields)])

            def _fetch_others():
                return self._call(
                    st,
                    "GET",
                    SHEETS + sid + "/values:batchGet",
                    params=[("ranges", q(n)) for n in other_names] + [("valueRenderOption", "UNFORMATTED_VALUE")],
                )

            if other_names:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=2) as ex:
                    f1 = ex.submit(_fetch_detail)
                    f2 = ex.submit(_fetch_others)
                    detail_resp = f1.result()
                    others_resp = f2.result()
            else:
                detail_resp = _fetch_detail()
                others_resp = None

            d_sh = (detail_resp.get("sheets") or [{}])[0]
            grid_data = (d_sh.get("data") or [{}])[0]
            row_data = grid_data.get("rowData") or []
            last_r, last_c = _measure_row_data(row_data)
            if (last_r >= 2000 and grid_r > 2000) or (last_c >= 60 and grid_c > 60):
                raise Skip("データが大きすぎる")

            other_dims = {}
            if others_resp:
                vrs = others_resp.get("valueRanges") or []
                for idx, o_name in enumerate(other_names):
                    vals = vrs[idx].get("values") or [] if idx < len(vrs) else []
                    o_r = len(vals)
                    o_c = max((len(r) for r in vals), default=0)
                    other_dims[o_name] = (o_r, o_c)

            sheets_out = []
            for s in sheets_meta:
                nm = (s.get("properties") or {}).get("title") or ""
                if nm == sh_name:
                    sheets_out.append({"name": nm, "rows": last_r, "cols": last_c})
                else:
                    o_r, o_c = other_dims.get(nm, (0, 0))
                    sheets_out.append({"name": nm, "rows": o_r, "cols": o_c})

            title = (meta_resp.get("properties") or {}).get("title") or tgt.get("name") or ""
            url = meta_resp.get("spreadsheetUrl") or f"https://docs.google.com/spreadsheets/d/{sid}/edit"
            out = {
                "ok": True,
                "target": {"id": sid, "name": title, "kind": "sheet", "url": url, "sheet": sh_name},
                "sheets": sheets_out,
                "direct": True,
            }
            tb = _find_table_direct(row_data, merges=d_sh.get("merges") or [])
            if tb:
                out["table"] = tb
            side = _build_side_direct(meta_resp, sh_meta, grid_data)
            if side:
                out["side"] = side
            if parsed_range:
                rr1, cc1, rr2, cc2 = parsed_range
                out_vals, out_forms = _extract_range_direct(row_data, rr1, cc1, rr2, cc2)
                out["range"] = range_str
                out["values"] = out_vals
                out["formulas"] = out_forms
            return out
        except (Skip, DirectError) as e:
            st["direct_last_look_skip"] = str(e)[:200]
            return None
        except Exception as e:
            st["direct_last_look_skip"] = f"{type(e).__name__}: {e}"[:200]
            return None


_CHART_NAMES = {
    "COLUMN": "縦棒",
    "BAR": "横棒",
    "LINE": "折れ線",
    "PIE": "円",
    "AREA": "面",
    "SCATTER": "散布図",
    "COMBO": "複合",
    "STEPPED_AREA": "階段面",
}


def _grid_a1(g):
    if not g:
        return ""
    r0 = g.get("startRowIndex") or 0
    c0 = g.get("startColumnIndex") or 0
    if all(g.get(k) is None for k in ("startRowIndex", "endRowIndex", "startColumnIndex", "endColumnIndex")):
        return "シート全体"
    a = col_letter(c0 + 1) + str(r0 + 1)
    r1 = g.get("endRowIndex")
    c1 = g.get("endColumnIndex")
    if r1 is None and c1 is None:
        return a
    if (r1 is None or r1 == r0 + 1) and (c1 is None or c1 == c0 + 1):
        return a
    return a + ":" + (col_letter(c1) if c1 is not None else "") + (str(r1) if r1 is not None else "")


def _num_runs(idx0):
    out, s, prev = [], -1, -2
    for i in idx0:
        if i == prev + 1:
            prev = i
            continue
        if s >= 0:
            out.append(str(s + 1) if s == prev else f"{s + 1}-{prev + 1}")
        s = prev = i
    if s >= 0:
        out.append(str(s + 1) if s == prev else f"{s + 1}-{prev + 1}")
    return out


def _col_runs(idx0):
    return [re.sub(r"\d+", lambda m: col_letter(int(m.group(0))), x) for x in _num_runs(idx0)]


def _cap_list(arr, n):
    return arr[:n] + [f"ほか {len(arr) - n}"] if len(arr) > n else list(arr)


def _validation_label(v):
    c = (v or {}).get("condition") or {}
    vals = [x.get("userEnteredValue") or "" for x in (c.get("values") or [])]
    ctype = str(c.get("type") or "")
    if ctype == "ONE_OF_LIST":
        return "プルダウン（" + "/".join(vals[:4]) + ("…" if len(vals) > 4 else "") + "）"
    if ctype == "ONE_OF_RANGE":
        return "プルダウン（範囲 " + re.sub(r"^=", "", str(vals[0] if vals else "")) + "）"
    if ctype == "BOOLEAN":
        return "チェックボックス"
    if ctype.startswith("NUMBER_"):
        return "数値の入力規則"
    if ctype.startswith("DATE_"):
        return "日付の入力規則"
    return ctype or "入力規則"


def _cell_is_blank(cell):
    if not isinstance(cell, dict) or not cell:
        return True
    fv = cell.get("formattedValue")
    if fv is not None and str(fv).strip() != "":
        return False
    ev = cell.get("effectiveValue") or {}
    if not ev:
        return True
    for k in ("stringValue", "numberValue", "boolValue", "errorValue"):
        if k in ev:
            if k == "stringValue" and str(ev[k]).strip() == "":
                return True
            return False
    return True


def _cell_text(cell):
    if not isinstance(cell, dict):
        return ""
    if cell.get("formattedValue") is not None:
        return str(cell["formattedValue"])
    ev = cell.get("effectiveValue") or {}
    for k in ("stringValue", "numberValue", "boolValue"):
        if k in ev:
            x = ev[k]
            if k == "numberValue" and isinstance(x, float) and x.is_integer():
                x = int(x)
            return str(x)
    return ""


def _cell_is_number(cell):
    if not isinstance(cell, dict):
        return False
    ev = cell.get("effectiveValue") or {}
    if ev.get("numberValue") is None:
        return False
    nf_type = (((cell.get("effectiveFormat") or {}).get("numberFormat") or {}).get("type") or "").upper()
    return nf_type not in ("DATE", "DATE_TIME", "TIME")


def _measure_row_data(row_data):
    last_r, last_c = 0, 0
    for r_idx, row in enumerate(row_data, 1):
        vals = (row or {}).get("values") or []
        row_last_c = 0
        for c_idx, cell in enumerate(vals, 1):
            if not _cell_is_blank(cell):
                row_last_c = c_idx
        if row_last_c > 0:
            last_r = r_idx
            if row_last_c > last_c:
                last_c = row_last_c
    return last_r, last_c


def _find_table_direct(row_data, merges=None):
    if not row_data:
        return None
    grid_rows = [(r or {}).get("values") or [] for r in row_data]
    lr, lc = _measure_row_data(row_data)
    if lr < 1 or lc < 1:
        return None

    def _non_empty_count(row_cells):
        return sum(1 for cell in row_cells if not _cell_is_blank(cell))

    def _cell_at(r0, c0):
        row = grid_rows[r0] if r0 < len(grid_rows) else []
        return row[c0] if c0 < len(row) else {}

    norm_merges = []
    for m in (merges or []):
        r1 = m.get("startRowIndex", 0)
        c1 = m.get("startColumnIndex", 0)
        r2 = m.get("endRowIndex", r1 + 1) - 1
        c2 = m.get("endColumnIndex", c1 + 1) - 1
        if r2 >= r1 and c2 >= c1:
            norm_merges.append((r1, c1, r2, c2))

    def _has_row_merge(r0):
        for r1, c1, r2, c2 in norm_merges:
            if (r1 == r0 and r2 == r0 and c2 > c1) or (r1 == r0 and r2 == r0 + 1):
                return True
        return False

    def _find_merge_at(r0, c0):
        for m in norm_merges:
            if m[0] <= r0 <= m[2] and m[1] <= c0 <= m[3]:
                return m
        return None

    h = -1
    for r in range(lr):
        if _non_empty_count(grid_rows[r]) >= 2:
            h = r
            break
    for _ in range(10):
        if h < 0 or _has_row_merge(h):
            break
        nx = h + 1
        while nx < lr and _non_empty_count(grid_rows[nx]) == 0:
            nx += 1
        if nx < lr and _non_empty_count(grid_rows[nx]) >= 2 * _non_empty_count(grid_rows[h]):
            h = nx
        else:
            break
    if h < 0:
        return None

    hdr = grid_rows[h]
    fc, lcol = -1, -1
    for c in range(len(hdr)):
        if not _cell_is_blank(hdr[c]):
            if fc < 0:
                fc = c
            lcol = c
    for r1, c1, r2, c2 in norm_merges:
        if r1 == h and r2 == h and c2 > c1 and not _cell_is_blank(_cell_at(h, c1)):
            if fc < 0 or c1 < fc:
                fc = c1
            if c2 > lcol:
                lcol = c2
    if fc < 0:
        return None

    # 2 段見出しの検出（結合された上段＋下段、または相補的な 2 行見出し）
    header_rows = 1
    if h + 2 < lr:
        sub_non_empty, sub_num_cnt, sub_first = 0, 0, ""
        for sc in range(lc):
            c_obj = _cell_at(h + 1, sc)
            if not _cell_is_blank(c_obj):
                sub_non_empty += 1
                if not sub_first:
                    sub_first = _cell_text(c_obj).strip()
                ev = (c_obj or {}).get("effectiveValue") or {}
                if ev.get("numberValue") is not None:
                    sub_num_cnt += 1
        sub_is_total = bool(re.match(r"^(合計|総計|小計|計|total|sum)", sub_first, re.I))
        if sub_non_empty > 0 and not sub_is_total:
            horiz_match, vert_match = False, False
            for r1, c1, r2, c2 in norm_merges:
                if r1 == h and r2 == h and c2 > c1 and not _cell_is_blank(_cell_at(h, c1)):
                    sub_under = sum(1 for cc3 in range(c1, c2 + 1) if not _cell_is_blank(_cell_at(h + 1, cc3)))
                    if sub_under >= 2:
                        horiz_match = True
                        break
                if r1 == h and r2 == h + 1 and not _cell_is_blank(_cell_at(h, c1)):
                    vert_match = True
            unmerged_two_tier = False
            if not horiz_match and not vert_match and sub_num_cnt == 0:
                top_gap_filled = sum(
                    1 for cc4 in range(fc, lcol + 1)
                    if _cell_is_blank(_cell_at(h, cc4)) and not _cell_is_blank(_cell_at(h + 1, cc4))
                )
                if top_gap_filled >= 1:
                    unmerged_two_tier = True
            if horiz_match or (vert_match and sub_num_cnt == 0) or unmerged_two_tier:
                header_rows = 2
                for cc5 in range(lc):
                    if not _cell_is_blank(_cell_at(h + 1, cc5)):
                        if fc < 0 or cc5 < fc:
                            fc = cc5
                        if cc5 > lcol:
                            lcol = cc5

    header_names = []
    if header_rows == 2:
        last_top = ""
        for hc in range(fc, lcol + 1):
            m_top = _find_merge_at(h, hc)
            m_sub = _find_merge_at(h + 1, hc)
            top_cell = _cell_at(m_top[0], m_top[1]) if m_top else _cell_at(h, hc)
            top_str = "" if _cell_is_blank(top_cell) else _cell_text(top_cell).strip()
            same_vert = bool(m_top and m_sub and m_top == m_sub)
            sub_cell = {} if same_vert else _cell_at(h + 1, hc)
            sub_str = "" if _cell_is_blank(sub_cell) else _cell_text(sub_cell).strip()
            if top_str:
                last_top = top_str
            elif not m_top and sub_str and last_top:
                top_str = last_top
            if top_str and sub_str and top_str != sub_str:
                header_names.append(f"{top_str}・{sub_str}")
            else:
                header_names.append(top_str or sub_str or "")
    else:
        for hc in range(fc, lcol + 1):
            c_obj = _cell_at(h, hc)
            header_names.append("" if _cell_is_blank(c_obj) else _cell_text(c_obj))

    data_start0 = h + header_rows
    last = data_start0 - 1
    for r2 in range(data_start0, lr):
        if any(not _cell_is_blank(_cell_at(r2, cc)) for cc in range(fc, lcol + 1)):
            last = r2

    header_row = h + 1
    first_col = fc + 1
    last_col = lcol + 1
    first_data = data_start0 + 1
    last_data = last + 1
    total_row = None

    # 合計行・末尾集計ブロック：最終行から上に向かって連続する 合計/小計/消費税 等を明細から除外する（workspace_engine.gs findTable_ と同じ型）
    footer_end = last
    while footer_end >= data_start0 + 1:
        first_txt = ""
        for fcx in range(fc, lcol + 1):
            c_obj = _cell_at(footer_end, fcx)
            if not _cell_is_blank(c_obj):
                first_txt = _cell_text(c_obj)
                break
        if not _FOOTER_LABEL_RE.match(first_txt.strip()):
            break
        if total_row is None:
            total_row = footer_end + 1
        last_data = footer_end
        footer_end -= 1

    columns = []
    for idx, ci in enumerate(range(first_col, last_col + 1)):
        name = header_names[idx]
        n_num, tot = 0, 0
        for rr in range(first_data, last_data + 1):
            c_obj = _cell_at(rr - 1, ci - 1)
            if _cell_is_blank(c_obj):
                continue
            tot += 1
            if _cell_is_number(c_obj):
                n_num += 1
        columns.append({
            "col": col_letter(ci),
            "name": name,
            "number": (tot > 0 and n_num / tot > 0.5),
        })

    out = {
        "header_row": header_row,
        "first_col": col_letter(first_col),
        "last_col": col_letter(last_col),
        "data": f"{first_data}-{last_data}",
        "total_row": total_row,
        "columns": columns,
    }
    if header_rows > 1:
        out["header_rows"] = header_rows
    return out


def _build_side_direct(meta_resp, sh_meta, grid_data):
    lines = []
    row_data = (grid_data or {}).get("rowData") or []
    if row_data:
        by_sig = {}
        for r_idx, row in enumerate(row_data):
            for c_idx, cell in enumerate((row or {}).get("values") or []):
                dv = (cell or {}).get("dataValidation")
                if dv:
                    k = _validation_label(dv)
                    by_sig.setdefault(k, []).append((r_idx, c_idx))
        vparts = []
        for k, coords in by_sig.items():
            cols = {}
            for rc in coords:
                cols.setdefault(rc[1], []).append(rc[0])
            runs_by_key = {}
            for c in sorted(cols.keys()):
                for rr in _num_runs(cols[c]):
                    m = rr.split("-")
                    runs_by_key.setdefault(rr, {"r": m, "cols": []})["cols"].append(c)
            for o in runs_by_key.values():
                cs = o["cols"]
                st_c = pv_c = cs[0]
                for i in range(1, len(cs) + 1):
                    if i < len(cs) and cs[i] == pv_c + 1:
                        pv_c = cs[i]
                        continue
                    a_cell = col_letter(st_c + 1) + o["r"][0]
                    b_cell = col_letter(pv_c + 1) + (o["r"][1] if len(o["r"]) > 1 else o["r"][0])
                    vparts.append((a_cell if a_cell == b_cell else f"{a_cell}:{b_cell}") + f" {k}")
                    if i < len(cs):
                        st_c = pv_c = cs[i]
        if vparts:
            lines.append("入力規則: " + "、".join(_cap_list(vparts, 4)))

    banded = (sh_meta or {}).get("bandedRanges") or []
    if banded:
        lines.append("交互の色: " + "、".join(_cap_list([_grid_a1(b.get("range")) for b in banded], 3)))

    prot = [
        _grid_a1(p.get("range")) + ("（警告のみ）" if p.get("warningOnly") else "")
        for p in ((sh_meta or {}).get("protectedRanges") or [])
    ]
    if prot:
        lines.append("保護: " + "、".join(_cap_list(prot, 3)))

    bf = (sh_meta or {}).get("basicFilter")
    if bf:
        cr = [col_letter(int(k) + 1) for k in (bf.get("criteria") or {}).keys()]
        lines.append("フィルタ: " + _grid_a1(bf.get("range")) + (f"（{'・'.join(cr)} 列で絞り込み中）" if cr else ""))

    if grid_data:
        row_meta = grid_data.get("rowMetadata") or []
        hr = [i for i, m in enumerate(row_meta) if m and m.get("hiddenByUser")]
        hc = [i for i, m in enumerate(grid_data.get("columnMetadata") or []) if m and m.get("hiddenByUser")]
        hp = []
        if hr:
            hp.append("隠した行: " + "、".join(_cap_list(_num_runs(hr), 4)))
        if hc:
            hp.append("隠した列: " + "、".join(_cap_list(_col_runs(hc), 4)))
        if hp:
            lines.append(" ／ ".join(hp))
        filt_hidden = [i + 1 for i, m in enumerate(row_meta) if (m or {}).get("hiddenByFilter")]
        if filt_hidden:
            # 表のデータ行範囲が分かれば表示中の行番号を出す
            tb_f = None
            try:
                tb_f = _find_table_direct((grid_data or {}).get("rowData") or [])
            except Exception:
                tb_f = None
            if tb_f and tb_f.get("data"):
                d_parts = str(tb_f["data"]).split("-")
                if len(d_parts) == 2:
                    r_d1, r_d2 = int(d_parts[0]), int(d_parts[1])
                    shown_data = [r for r in range(r_d1, r_d2 + 1) if r not in filt_hidden]
                    lines.append(
                        f"絞り込み表示中: {'・'.join(str(r) for r in shown_data[:10])}行目"
                        + (f" ほか{len(shown_data) - 10}件" if len(shown_data) > 10 else "")
                        + f"（全{r_d2 - r_d1 + 1}件中 {len(shown_data)}件）"
                    )

    gp = []
    for g in (sh_meta or {}).get("rowGroups") or []:
        rng = g.get("range") or {}
        gp.append(
            f"行 {(rng.get('startIndex') or 0) + 1}-{rng.get('endIndex')}（深さ{g.get('depth')}"
            + ("・畳んである" if g.get("collapsed") else "")
            + "）"
        )
    for g in (sh_meta or {}).get("columnGroups") or []:
        rng = g.get("range") or {}
        gp.append(
            f"列 {col_letter((rng.get('startIndex') or 0) + 1)}-{col_letter(rng.get('endIndex'))}（深さ{g.get('depth')}"
            + ("・畳んである" if g.get("collapsed") else "")
            + "）"
        )
    if gp:
        lines.append("グループ: " + "、".join(_cap_list(gp, 3)))

    nm = [f"{n.get('name')}={_grid_a1(n.get('range'))}" for n in ((meta_resp or {}).get("namedRanges") or [])]
    if nm:
        lines.append("名前付き範囲: " + "、".join(_cap_list(nm, 4)))

    id2name = {(s.get("properties") or {}).get("sheetId"): (s.get("properties") or {}).get("title") or ""
               for s in ((meta_resp or {}).get("sheets") or [])}
    my_name = ((sh_meta or {}).get("properties") or {}).get("title") or ""

    gprops = ((sh_meta or {}).get("properties") or {}).get("gridProperties") or {}
    fr, fc = int(gprops.get("frozenRowCount") or 0), int(gprops.get("frozenColumnCount") or 0)
    if fr or fc:
        lines.append("固定: " + "・".join(([f"上 {fr} 行"] if fr else []) + ([f"左 {fc} 列"] if fc else [])))

    cfs = []
    for cf in (sh_meta or {}).get("conditionalFormats") or []:
        rngs = "・".join(_grid_a1(r) for r in (cf.get("ranges") or [])[:2])
        br = cf.get("booleanRule")
        if br:
            cond = br.get("condition") or {}
            vals = [str(v.get("userEnteredValue") or "") for v in (cond.get("values") or [])]
            ctype = str(cond.get("type") or "")
            what = ("式 " + vals[0]) if ctype == "CUSTOM_FORMULA" and vals else (ctype + (" " + "・".join(vals) if vals else ""))
            fmt = br.get("format") or {}
            look = []
            tf = fmt.get("textFormat") or {}
            if tf.get("foregroundColor"):
                look.append("文字色 " + _color_hex(tf["foregroundColor"]))
            if tf.get("bold"):
                look.append("太字")
            if fmt.get("backgroundColor"):
                look.append("塗り " + _color_hex(fmt["backgroundColor"]))
            cfs.append(f"{rngs} {what} → {'・'.join(look) or '書式'}")
        elif cf.get("gradientRule"):
            cfs.append(f"{rngs} 色の段階（カラースケール）")
    if cfs:
        lines.append("条件付き書式: " + "、".join(_cap_list(cfs, 4)))

    ch = []
    for c in (sh_meta or {}).get("charts") or []:
        s = c.get("spec") or {}
        bc = s.get("basicChart") or {}
        pc = s.get("pieChart") or {}
        ty = bc.get("chartType") or ("PIE" if pc else "")
        if bc:
            dom = [_src_a1(d.get("domain"), id2name, my_name) for d in (bc.get("domains") or [])]
            ser = [_src_a1(x.get("series"), id2name, my_name) for x in (bc.get("series") or [])]
        else:
            dom = [_src_a1(pc.get("domain"), id2name, my_name)] if pc.get("domain") else []
            ser = [_src_a1(pc.get("series"), id2name, my_name)] if pc.get("series") else []
        parts = []
        if dom:
            parts.append("横軸 " + "・".join(x for x in dom if x))
        if ser:
            parts.append(f"系列 {len(ser)} 本 " + "・".join(x for x in ser if x))
        anc = ((c.get("position") or {}).get("overlayPosition") or {}).get("anchorCell") or {}
        if anc:
            parts.append("置き場所 " + col_letter(int(anc.get("columnIndex") or 0) + 1) + str(int(anc.get("rowIndex") or 0) + 1))
        ch.append((_CHART_NAMES.get(ty) or ty or "グラフ") + (f"「{s.get('title')}」" if s.get("title") else "")
                  + (f"（{'／'.join(parts)}）" if parts else ""))
    if ch:
        lines.append("グラフ: " + "、".join(_cap_list(ch, 4)))
    return lines


def _src_a1(chart_data, id2name, my_name):
    """グラフの横軸・系列の元（ChartData.sourceRange.sources）を「シート!A1:A6」に。今のシートなら名前を省く"""
    out = []
    for g in (((chart_data or {}).get("sourceRange") or {}).get("sources") or []):
        nm = id2name.get(g.get("sheetId"), "")
        a1 = _grid_a1(g)
        out.append(a1 if (not nm or nm == my_name) else f"{nm}!{a1}")
    return ",".join(out)


def _color_hex(c):
    try:
        return "#" + "".join(f"{int(round(float(c.get(k) or 0) * 255)):02X}" for k in ("red", "green", "blue"))
    except Exception:
        return "色"


def _extract_range_direct(row_data, rr1, cc1, rr2, cc2):
    out_vals, out_forms = [], []
    for r in range(rr1 - 1, rr2):
        row_cells = (row_data[r].get("values") or []) if r < len(row_data) else []
        v_row, f_row = [], []
        for c in range(cc1 - 1, cc2):
            cell = row_cells[c] if c < len(row_cells) else {}
            v_row.append(str(cell.get("formattedValue") or "") if isinstance(cell, dict) else "")
            uev = (cell.get("userEnteredValue") or {}) if isinstance(cell, dict) else {}
            f_row.append(str(uev.get("formulaValue") or ""))
        out_vals.append(v_row)
        out_forms.append(f_row)
    return out_vals, out_forms


def fetch_sheet_snapshot_light(mgr, st, sid, sheet_name, range_str="A1:Z60"):
    """気づき分析・確認用に 1 シートの値・数式・表構造を軽量（1 リクエスト）で取得する。"""
    if not sid or not sheet_name or st.get("direct_off"):
        return None
    try:
        runner = DirectRunner(mgr)
        fields = _FULL_FIELDS     # 直の道の撃つ前の読みと同じ欄（撃つ前にもう一度読まずに使い回す）
        rng = f"{q(sheet_name)}!{range_str}"
        resp = runner._call(st, "GET", SHEETS + sid, params=[("ranges", rng), ("fields", fields)])
        d_sh = (resp.get("sheets") or [{}])[0]
        grid_data = (d_sh.get("data") or [{}])[0]
        row_data = grid_data.get("rowData") or []
        tb = _find_table_direct(row_data, merges=d_sh.get("merges") or [])
        if not tb:
            return None
        snap = Snapshot(resp)
        return {"snap": snap, "table": tb, "sheet": sheet_name}
    except Exception:
        return None


def snapshot_cell_map(snap, sheet_name):
    """Snapshot の指定シートから {(r, c): formatted_text} 辞書を取り出す。"""
    if not snap or not sheet_name:
        return {}
    try:
        ent = snap.sheet(sheet_name)
    except Exception:
        return {}
    out = {}
    for (r, c), cell in (ent.get("cells") or {}).items():
        txt = Snapshot.display_text(cell)
        if txt != "":
            out[(r, c)] = txt
    return out


def snapshot_to_grids(snap, sheet_name, tb=None):
    """Snapshot の指定シートから (values_grid, formulas_grid, cell_map) を生成する。"""
    if not snap or not sheet_name:
        return [], [], {}
    try:
        ent = snap.sheet(sheet_name)
    except Exception:
        return [], [], {}
    cells = ent.get("cells") or {}
    if not cells:
        return [], [], {}
    max_r = max((r for r, _ in cells.keys()), default=0)
    max_c = max((c for _, c in cells.keys()), default=0)
    if tb and tb.get("total_row"):
        max_r = max(max_r, int(tb["total_row"]))
    v_grid, f_grid, cmap = [], [], {}
    for r in range(1, max_r + 1):
        v_row, f_row = [], []
        for c in range(1, max_c + 1):
            cell = cells.get((r, c)) or {}
            ev = cell.get("effectiveValue") or {}
            if "numberValue" in ev and not (
                (((cell.get("effectiveFormat") or {}).get("numberFormat") or {}).get("type") or "").upper()
                in ("DATE", "DATE_TIME", "TIME")
            ):
                v_row.append(ev["numberValue"])
            else:
                fv = cell.get("formattedValue")
                if fv is not None:
                    v_row.append(str(fv))
                elif "stringValue" in ev:
                    v_row.append(str(ev["stringValue"]))
                elif "numberValue" in ev:
                    v_row.append(ev["numberValue"])
                else:
                    v_row.append("")
            uv = (cell.get("userEnteredValue") or {}).get("formulaValue") or ""
            f_row.append(str(uv))
            txt = Snapshot.display_text(cell)
            if txt != "":
                cmap[(r, c)] = txt
        v_grid.append(v_row)
        f_grid.append(f_row)
    return v_grid, f_grid, cmap


def _diag_payload(resp):
    snap = Snapshot(resp)
    out = []
    for d_sh in resp.get("sheets") or []:
        nm = (d_sh.get("properties") or {}).get("title") or ""
        grid_data = (d_sh.get("data") or [{}])[0]
        row_data = grid_data.get("rowData") or []
        tb = _find_table_direct(row_data, merges=d_sh.get("merges") or [])
        v_grid, f_grid, _ = snapshot_to_grids(snap, nm, tb)
        side = ["フィルタ"] if d_sh.get("basicFilter") else []
        out.append({"sheet": nm, "table": tb, "values": v_grid, "formulas": f_grid, "side": side})
    return out


def prefetch_book_after(mgr, st, sid, sheet_names, cur_sheet, range_str="A1:Z60"):
    """撃った後、今のシートの読み（気づき・前→後）とブック健診の読みを 1 回の GET にまとめる。
    今のシート分は fetch_sheet_snapshot_light と同じ鍵で覚えに入れ、健診は _diag_pref から取る（Sheets API の 1 分 60 回の上限）"""
    memo = getattr(mgr, "_look_memo", None)
    names = [n for n in (sheet_names or [])[:15] if n]
    if not sid or st.get("direct_off") or not isinstance(memo, dict) or not names or cur_sheet not in names:
        return False
    try:
        runner = DirectRunner(mgr)
        params = [("ranges", f"{q(nm)}!{range_str}") for nm in names] + [("fields", _FULL_FIELDS)]
        resp = runner._call(st, "GET", SHEETS + sid, params=params)
        now = time.time()
        for d_sh in resp.get("sheets") or []:
            nm = (d_sh.get("properties") or {}).get("title") or ""
            one = {"spreadsheetId": resp.get("spreadsheetId"), "sheets": [d_sh]}
            key = _memo_key(SHEETS + sid, [("ranges", f"{q(nm)}!{range_str}"), ("fields", _FULL_FIELDS)])
            memo[key] = (now, copy.deepcopy(one))
        mgr._diag_pref = (sid, tuple(names), now, _diag_payload(resp))
        return True
    except Exception:
        return False


def fetch_workbook_payload_for_diagnosis(mgr, st, sid, sheet_names=None, range_str="A1:Z60"):
    """全シートの表・値・数式を 1 リクエストで軽量取得し、ブック健診用のペイロードを返す。"""
    if not sid or st.get("direct_off"):
        return []
    pref = getattr(mgr, "_diag_pref", None)
    if pref and pref[0] == sid and pref[1] == tuple((sheet_names or [])[:15]) and time.time() - pref[2] < 20:
        return pref[3]
    try:
        runner = DirectRunner(mgr)
        fields = (
            "sheets(properties(sheetId,title),basicFilter,merges,"
            "data(startRow,startColumn,rowData(values(formattedValue,effectiveValue,userEnteredValue,"
            "effectiveFormat(numberFormat(type))))))"
        )
        params = [("fields", fields)]
        if sheet_names:
            for nm in sheet_names[:15]:
                params.append(("ranges", f"{q(nm)}!{range_str}"))
        else:
            params.append(("includeGridData", "true"))
        resp = runner._call(st, "GET", SHEETS + sid, params=params)
        return _diag_payload(resp)
    except Exception:
        return []


# ------------------------------------------------------------ 式の木（Excel マネージャーの trace の写し・11/27）
_TRACE_STR_RE = re.compile(r'"(?:[^"]|"")*"')
_TRACE_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(?:(?:'((?:[^']|'')+)'|([^\s'!(),=+\-*/&^<>:;{}\"]+))!)?"
    r"(\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?)(?![\w(])")


def _trace_refs(formula, cur_sheet):
    """式の中の参照を [(シート, 'A1' か 'A1:B9')] に（文字列の中は見ない・同じ物は 1 回）"""
    body = _TRACE_STR_RE.sub('""', str(formula or ""))
    out = []
    for m in _TRACE_REF_RE.finditer(body):
        sh = (m.group(1) or "").replace("''", "'") or m.group(2) or cur_sheet
        a1 = m.group(3).replace("$", "").upper()
        if (sh, a1) not in out:
            out.append((sh, a1))
    return out


def trace(mgr, st, sid, sheet, cell, depth=3, max_nodes=40):
    """セルの式がどこから来ているかを、シートをまたいで木で返す（行のリスト）。
    1 セルは値と式、範囲は大きさ・式の数・数の和を出し、範囲の中の式は 3 つまで辿る。"""
    runner = DirectRunner(mgr)
    runner._token(st)
    cache = {}

    def grab(sh, a1):
        key = (sh, a1)
        if key not in cache:
            rng = f"{q(sh)}!{a1}"
            res = {}
            for opt in ("FORMULA", "FORMATTED_VALUE", "UNFORMATTED_VALUE"):
                r = runner._call(st, "GET", SHEETS + sid + "/values:batchGet",
                                 params=[("ranges", rng), ("valueRenderOption", opt)])
                res[opt] = ((r.get("valueRanges") or [{}])[0].get("values")) or []
            cache[key] = res
        return cache[key]

    lines, seen, count = [], set(), [0]

    def cell_line(sh, a1, level):
        if count[0] >= max_nodes:
            return
        count[0] += 1
        ind = "  " * level
        if (sh, a1) in seen:
            lines.append(f"{ind}{sh}!{a1}（上に出た）")
            return
        seen.add((sh, a1))
        g = grab(sh, a1)
        f = str((g["FORMULA"][0][0] if g["FORMULA"] and g["FORMULA"][0] else "") or "")
        v = str((g["FORMATTED_VALUE"][0][0] if g["FORMATTED_VALUE"] and g["FORMATTED_VALUE"][0] else "") or "")
        lines.append(f"{ind}{sh}!{a1} = {v or '(空)'}" + (f"   式 {f}" if f.startswith("=") else ""))
        if not f.startswith("=") or level >= depth:
            return
        for rsh, ra1 in _trace_refs(f, sh):
            if ":" not in ra1:
                cell_line(rsh, ra1, level + 1)
                continue
            if count[0] >= max_nodes:
                return
            count[0] += 1
            g2 = grab(rsh, ra1)
            r1, c1, _r2, _c2 = parse_a1(ra1)
            n = sum(len(r) for r in g2["UNFORMATTED_VALUE"])
            fcells = []
            for i, row in enumerate(g2["FORMULA"]):
                for j, x in enumerate(row):
                    if str(x).startswith("="):
                        fcells.append(f"{col_letter(c1 + j)}{r1 + i}")
            nums = [x for row in g2["UNFORMATTED_VALUE"] for x in row if isinstance(x, (int, float)) and not isinstance(x, bool)]
            texts = [x for row in g2["UNFORMATTED_VALUE"] for x in row if isinstance(x, str) and x.strip()]
            lines.append(f"{'  ' * (level + 1)}{rsh}!{ra1}（値 {n} 個・数 {len(nums)} 個の和 {sum(nums):,.0f}"
                         + (f"・文字 {len(texts)} 個（例 {texts[0]}）" if texts else "")
                         + (f"・式 {len(fcells)} 個" if fcells else "") + "）")
            for fa in fcells[:3]:
                cell_line(rsh, fa, level + 2)
    cell_line(sheet, cell, 0)
    if count[0] >= max_nodes:
        lines.append(f"（{max_nodes} か所で打ち切り）")
    return lines


# ---------------------------------------------------------------- 値を書く棚の組み替え（直の道に乗せる）
# エンジン（workspace_engine.gs ＋ ws_shelves）の棚と同じ結果になる「普通の場合」だけを write（値と式）＋ format ＋ fmt.copy に組み替える。
# 日付・人の判断が要る物は組み替えず None を返す（エンジンの道へ）。計算列の差し込み（2 段見出しの組の中・at の位置）は
# _lower_col_inserts が差し込みごと 1 つの _raw にまとめる（ほかの手と混ざった頼みはエンジンの道へ）。
# 棚の振る舞いを変えたら、ここも同じに直す（sheet_filter.gs の seiri・sheet_range.gs の phone.fix・sheet_formula.gs の calc.tax/calc.col・sheet_make.gs の total）
# 写した時の、エンジンの棚の本体の指紋（sha1 の頭 12 字）。エンジンの棚を書き換えると指紋が変わり、
# その棚は組み替えず（直の道に乗せず）エンジンの道で撃つ＝2 か所の食い違いで結果が変わることはない。
# ws-check がずれを知らせる。ここの写しを同じに直したら、gas('ws-check') が出す新しい指紋に書き換える
# 指紋は棚の本体＋その棚が呼ぶ共通部品（呼び先の呼び先まで）から取る（_shelf_pin）
LOWER_PINS = {"seiri": "cc7fb121294b", "phone.fix": "8cc4bcdf8ab9", "calc.tax": "64256feeb0cc",
              "calc.col": "0a776c455cdd", "total": "8e36f5d1eb37", "cf.add": "8d85bbfaf4d8",
              "sort": "efb17dc05600", "filter.extract": "4b8ad75c7a4a", "summary": "5c560bb6eed7", "chart.new": "29ed15d1aedc"}


# 指紋に入れない共通部品（返事の文を足すだけで、セルの結果を変えない）
_PIN_SKIP_FUNCS = {"chg_", "note_"}
_FUNC_INDEX = {}


def _js_func_spans(text):
    """JS の本文から、先頭の段の function 名前(…) { … } を {名前: 本文} で返す（文字列・注釈・正規表現の中の括弧は数えない）"""
    out = {}
    for m in re.finditer(r"(?m)^function\s+([A-Za-z_$][\w$]*)\s*\(", text):
        i = text.find("{", m.end())
        if i < 0:
            continue
        depth, j, n = 0, i, len(text)
        prev_sig = "("
        while j < n:
            ch = text[j]
            if ch in "\"'`":
                k = j + 1
                while k < n and text[k] != ch:
                    k += 2 if text[k] == "\\" else 1
                j = k + 1
                prev_sig = "a"
                continue
            if ch == "/" and j + 1 < n and text[j + 1] == "/":
                j = text.find("\n", j)
                j = n if j < 0 else j
                continue
            if ch == "/" and j + 1 < n and text[j + 1] == "*":
                k = text.find("*/", j + 2)
                j = n if k < 0 else k + 2
                continue
            if ch == "/" and prev_sig in "(,=:[!&|?{};+-*%<>~^":
                k, in_cls = j + 1, False      # 正規表現のかたまり
                while k < n and text[k] != "\n":
                    c2 = text[k]
                    if c2 == "\\":
                        k += 2
                        continue
                    if c2 == "[":
                        in_cls = True
                    elif c2 == "]":
                        in_cls = False
                    elif c2 == "/" and not in_cls:
                        break
                    k += 1
                j = k + 1
                prev_sig = "a"
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    out[m.group(1)] = text[m.start():j + 1]
                    break
            if not ch.isspace():
                prev_sig = ch if not (ch.isalnum() or ch in "_$") else "a"
            j += 1
    return out


def _func_index():
    """エンジンの全ファイル（共通部＋棚）の共通部品の本文。ファイルが変わったら作り直す"""
    import gas_workspace
    texts, fhash, _ = gas_workspace._engine_bundle()
    if _FUNC_INDEX.get("hash") != fhash:
        idx = {}
        for nm, text in texts:
            if nm in ("Catalog", "ApiTypes"):
                continue
            idx.update(_js_func_spans(text))
        _FUNC_INDEX.clear()
        _FUNC_INDEX.update({"hash": fhash, "idx": idx})
    return _FUNC_INDEX["idx"]


def _shelf_pin(name):
    """棚の本体と、その棚が呼ぶ共通部品（tidyRange_・parseDateText_ など。呼び先の呼び先も・別の棚を呼ぶならその棚も）の指紋。
    共通部品だけを書き換えても指紋が変わる＝直の道の写しが古くなったことを見落とさない（12/3）"""
    import hashlib
    import gas_workspace
    cat = gas_workspace.CATALOG.by_name
    body = (cat.get(name) or {}).get("body") or ""
    idx = _func_index()
    memo = _FUNC_INDEX.setdefault("pins", {})
    if name in memo:
        return memo[name]
    seen_f, seen_s, parts = set(), {name}, [body]
    todo = [body]
    while todo:
        src = todo.pop()
        for sn in re.findall(r"SHELF\[\s*'([^']+)'\s*\]", src):
            if sn not in seen_s and sn in cat:
                seen_s.add(sn)
                parts.append("SHELF:" + sn + "\n" + cat[sn]["body"])
                todo.append(cat[sn]["body"])
        for fn in re.findall(r"(?<![\w$.])([A-Za-z][\w$]*_)\s*\(", src):
            if fn in seen_f or fn in _PIN_SKIP_FUNCS or fn not in idx:
                continue
            seen_f.add(fn)
            todo.append(idx[fn])
    parts += [idx[fn] for fn in sorted(seen_f)]
    memo[name] = hashlib.sha1("\n\u0000".join(parts).encode("utf-8")).hexdigest()[:12]
    return memo[name]


def lower_pin_ok(name):
    try:
        return LOWER_PINS.get(name) == _shelf_pin(name)
    except Exception:
        return False


def lower_pin_problems():
    """ws-check 用: 直の道の写しが、今のエンジンの棚と違う物"""
    out = []
    for n, pin in LOWER_PINS.items():
        now = _shelf_pin(n)
        if now != pin:
            out.append(f"直の道の写し（gas_ws_direct.lower_ops / cf.add）の対の棚「{n}」か、その棚が呼ぶ共通部品が書き換わっています（指紋 {pin} → {now}）。"
                       f"今は {n} をエンジンの道で撃っています。写しを同じに直してから LOWER_PINS を {now} に")
    return out


_FULL_FIELDS = ("sheets(properties(sheetId,title,index,hidden,tabColorStyle,gridProperties(frozenRowCount,frozenColumnCount,hideGridlines)),"
                "basicFilter,merges,conditionalFormats,bandedRanges,data(startRow,startColumn,rowData(values(userEnteredFormat,"
                "effectiveFormat(backgroundColorStyle,backgroundColor,textFormat,horizontalAlignment,verticalAlignment,wrapStrategy,numberFormat),"
                "userEnteredValue,note,dataValidation,effectiveValue(errorValue,numberValue,stringValue,boolValue),formattedValue)),"
                "columnMetadata(pixelSize,hiddenByUser),rowMetadata(pixelSize,hiddenByUser)))")

_UNIFIED_SHEET_FIELDS = (
    "properties(title,locale,timeZone,defaultFormat),"
    "sheets(properties(sheetId,title,index,hidden,tabColorStyle,"
    "gridProperties(rowCount,columnCount,frozenRowCount,frozenColumnCount,hideGridlines)),"
    "basicFilter,merges,conditionalFormats,bandedRanges,"
    "data(startRow,startColumn,"
    "rowMetadata(pixelSize,hiddenByUser,hiddenByFilter),columnMetadata(pixelSize,hiddenByUser),"
    "rowData(values(userEnteredFormat,"
    "effectiveFormat(backgroundColorStyle,backgroundColor,textFormat,horizontalAlignment,verticalAlignment,wrapStrategy,numberFormat),"
    "userEnteredValue,note,dataValidation,effectiveValue,formattedValue,textFormatRuns))))"
)

_LOW_NUM_FMT = "#,##0"
_LOW_CODE_HEAD = re.compile(r"(?:郵便|〒|電話|携帯|TEL|FAX|社員番号|社員ID|会員番号|会員ID|顧客番号|顧客ID|管理番号|注文番号|伝票番号|口座番号|商品コード|コード|品番|型番)", re.I)
_LOW_NUM_RE = re.compile(r"^-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?$")
_LOW_AUTO_PARSE = re.compile(r"^[=+\-@]|^\s*[-+]?[\d０-９][\d０-９,，.．/／:：\-－年月日%％\s]*$|^(true|false)$", re.I)
_LOW_NO_SUM_HEAD = re.compile(r"(?:単価|価格|率|％|%|平均|割合|年齢|日付|年月)")


def _zen2han(s):
    return re.sub(r"[！-～]", lambda m: chr(ord(m.group(0)) - 0xFEE0), s).replace("　", " ")


def _low_phone(raw):
    """phone.fix の fmtPhone と同じ"""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and float(raw).is_integer() and raw > 0:
        s = str(int(raw))
        if len(s) in (9, 10):
            s = "0" + s
    elif isinstance(raw, str):
        s = raw.strip()
    else:
        return None
    if not s:
        return None
    h = re.sub(r"[０-９]", lambda m: chr(ord(m.group(0)) - 0xFEE0), s)
    h = re.sub(r"[－ー―‐−]", "-", h).replace("（", "(").replace("）", ")").replace("　", " ")
    d = re.sub(r"[^\d]", "", h)
    if len(d) < 10 or len(d) > 11 or d[0] != "0":
        return None
    if len(d) == 11:
        if d.startswith("0800"):
            return f"{d[:4]}-{d[4:7]}-{d[7:]}"
        return f"{d[:3]}-{d[3:7]}-{d[7:]}"
    if d.startswith("0120"):
        return f"{d[:4]}-{d[4:7]}-{d[7:]}"
    if re.match(r"^0[36]", d):
        return f"{d[:2]}-{d[2:6]}-{d[6:]}"
    grp = [x for x in re.split(r"[\s\-]+", re.sub(r"[()]", " ", h).strip()) if re.fullmatch(r"\d+", x)]
    if len(grp) == 3 and "".join(grp) == d and 2 <= len(grp[0]) <= 5 and len(grp[2]) == 4:
        return "-".join(grp)
    return f"{d[:3]}-{d[3:6]}-{d[6:]}"


def _low_serial_date(n):
    from datetime import date, timedelta
    try:
        return date(1899, 12, 30) + timedelta(days=int(float(n)))
    except Exception:
        return None


def _low_cmp_date(val, is_date_num, fy):
    """セルの値・比べる値を日付に（エンジンの parseCmpDate_）。日付でなければ None"""
    from datetime import date
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return _low_serial_date(val) if is_date_num else None
    if not isinstance(val, str) or not val.strip():
        return None
    import gas_ws_ask
    d = gas_ws_ask._parse_cmp_date_str(val)
    if not d:
        return None
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", d)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.fullmatch(r"(\d{2})/(\d{2})", d)
    try:
        return date(int(fy), int(m.group(1)), int(m.group(2))) if m else None
    except ValueError:
        return None


def _low_match(cv, is_date_num, when, target, fy):
    """エンジンの matchRowCond_ と同じ"""
    w = str(when or "").lower()
    if w == "not_blank":
        w = "notblank"
    blank = cv in (None, "")
    if w == "blank":
        return blank
    if w == "notblank":
        return not blank
    ts = "" if target is None else str(target)
    cs = "" if blank else (str(int(cv)) if isinstance(cv, float) and cv.is_integer() else str(cv))
    if w == "contains":
        return ts in cs
    if w == "between":
        if ".." not in ts or blank:
            return False
        a0, b0 = ts.split("..", 1)
        d1, d2 = _low_cmp_date(a0, False, fy), _low_cmp_date(b0, False, fy)
        if not d1 or not d2:
            return False
        lo, hi = min(d1, d2), max(d1, d2)
        c = _low_cmp_date(cv, is_date_num, fy)
        return bool(c and lo <= c <= hi)
    tn = ts.replace(",", "").strip()
    is_tn = bool(re.fullmatch(r"-?\d+(?:\.\d+)?", tn))
    td = _low_cmp_date(ts, False, fy) if not is_tn else None
    if td:
        if blank:
            return False
        c = _low_cmp_date(cv, is_date_num, fy)
        if not c:
            return w == "ne"
        return {"gt": c > td, "ge": c >= td, "lt": c < td, "le": c <= td, "ne": c != td}.get(w, c == td)
    if w == "ne":
        if re.fullmatch(r"-?[\d,]+(\.\d+)?", ts.strip()) and isinstance(cv, (int, float)) and not isinstance(cv, bool):
            return cv != float(ts.replace(",", ""))
        return cs != ts
    if w in ("gt", "ge", "lt", "le"):
        try:
            c = float(cv) if isinstance(cv, (int, float)) and not isinstance(cv, bool) else float(str(cv).replace(",", ""))
            t = float(ts.replace(",", ""))
        except (TypeError, ValueError):
            return False
        return {"gt": c > t, "ge": c >= t, "lt": c < t, "le": c <= t}[w]
    return None      # eq などのほかの型はこの写しでは決めない（呼んだ側がエンジンの道へ）


# ---------------------------------------------------------------- 列の差し込み（計算列を表の中へ入れる）
# エンジンの excludeInsertedColsFromFormula_（workspace_engine.gs）の写し。列を差し込むと Sheets は
# 差し込んだ所をまたぐ範囲（=SUM(B5:H5) など）を広げるので、新しい列を範囲から外す（=SUM(B5:D5,F5:H5)）
_SPLIT_AGG = {"SUM", "AVERAGE", "AVERAGEA", "COUNT", "COUNTA", "MIN", "MINA", "MAX", "MAXA", "MEDIAN", "PRODUCT",
              "STDEV", "STDEV.S", "STDEV.P", "STDEVA", "STDEVP", "STDEVPA", "VAR", "VAR.S", "VAR.P", "VARA", "VARP", "VARPA",
              "SUMSQ", "SUBTOTAL"}
_INS_RANGE_RE = re.compile(r"((?:'(?:[^']|'')+'|[A-Za-z0-9_\u0080-￿]+)!)?(\$?)([A-Za-z]{1,3})(\$?)(\d*):(\$?)([A-Za-z]{1,3})(\$?)(\d*)(?![A-Za-z0-9_!($])")


def _unquote_prefix(pref):
    s = pref[:-1]
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    return s


def exclude_inserted_cols(formula, at, count, target_sheet, same_sheet):
    """列 at から count 列を差し込んだ後の式から、新しい列を外す。戻り値 (式, 変えたか)"""
    f = str(formula or "")
    if not f.startswith("=") or ":" not in f:
        return f, False
    ins_s, ins_e = at, at + (count or 1) - 1
    stack, out, changed = [], [], False
    i, n = 0, len(f)
    while i < n:
        ch = f[i]
        if ch == '"':
            j = i + 1
            while j < n:
                if f[j] == '"':
                    if j + 1 < n and f[j + 1] == '"':
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(f[i:j])
            i = j
            continue
        prev = f[i - 1] if i > 0 else ""
        if (not prev or not re.match(r"[A-Za-z0-9_$'!]", prev)) and (ch in "'$" or re.match(r"[A-Za-z0-9_\u0080-￿]", ch)):
            m = _INS_RANGE_RE.match(f, i)
            if m and bool(m.group(5)) == bool(m.group(9)):
                pref = m.group(1) or ""
                same = (_unquote_prefix(pref) == str(target_sheet or "")) if pref else bool(same_sheet)
                if same:
                    c1, c2 = col_num(m.group(3)), col_num(m.group(7))
                    lo, hi = min(c1, c2), max(c1, c2)
                    if lo <= ins_e and hi >= ins_s:
                        top = stack[-1] if stack else None
                        can_fn = bool(top and top[0] in _SPLIT_AGG and (top[0] != "SUBTOTAL" or top[1] >= 1))
                        prev_nw = f[:i].rstrip()[-1:]
                        next_nw = f[m.end():].lstrip()[:1]
                        if can_fn and prev_nw in ("(", ",") and next_nw in (",", ")"):
                            d1, dr1, r1, d2, dr2, r2 = m.group(2), m.group(4), m.group(5), m.group(6), m.group(8), m.group(9)

                            def seg(a, b):
                                if r1 and r1 == r2 and a == b:
                                    return pref + d1 + col_letter(a) + dr1 + r1
                                return pref + d1 + col_letter(a) + dr1 + r1 + ":" + d2 + col_letter(b) + dr2 + r2
                            segs = ([seg(lo, ins_s - 1)] if lo < ins_s else []) + ([seg(ins_e + 1, hi)] if hi > ins_e else [])
                            if segs:
                                out.append(",".join(segs))
                                changed = True
                                i = m.end()
                                continue
                out.append(m.group(0))
                i = m.end()
                continue
        if ch == "'":
            j = i + 1
            while j < n:
                if f[j] == "'":
                    if j + 1 < n and f[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(f[i:j])
            i = j
            continue
        if ch == "(":
            fm = re.search(r"([A-Za-z_][A-Za-z0-9_.]*)$", f[:i].rstrip())
            stack.append([fm.group(1).upper() if fm else "", 0])
        elif ch == ")":
            if stack:
                stack.pop()
        elif ch == "," and stack:
            stack[-1][1] += 1
        out.append(ch)
        i += 1
    return "".join(out), changed


_NO_INS = object()
_LOW_DATE_HEAD = re.compile(r"日付|日$|時刻|時間|開始|終了|出勤|退勤|納期|期限")


def _lower_col_inserts(ops, light, sheet):
    """列の差し込みが要る計算列（2 段見出しの組の中へ入れる小計・at で表の中の位置を指した列）を、
    差し込み（insertDimension）＋見出し＋式を 1 つの _raw にまとめて直の道に乗せる（エンジンの calc.col と同じ結果）。
    差し込みが要る手が無ければ _NO_INS、乗せられなければ None、乗せたら (ops, said)"""
    tb = light["table"]
    hrs = int(tb.get("header_rows") or 1)
    m = re.fullmatch(r"(\d+)-(\d+)", str(tb.get("data") or ""))
    if not m:
        return _NO_INS
    r_a, r_b = int(m.group(1)), int(m.group(2))
    hr = int(tb["header_row"])
    hb = hr + hrs - 1
    tot = int(tb.get("total_row") or 0)
    end_r = max(r_b, tot)
    name2c = {str(c.get("name") or "").strip(): col_num(c["col"]) for c in tb.get("columns") or [] if c.get("col")}
    first_c, last_c = col_num(tb["first_col"]), col_num(tb["last_col"])

    def norm(op):
        nm = str(op.get("name") or "").strip()
        ex = str(op.get("expr") or "").strip().replace("×", "*").replace("÷", "/").replace("＋", "+")
        return nm, re.sub(r"[ー−]", "-", ex)

    def names_in(expr, n2c):
        refs, rest = [], expr
        for h in sorted([h for h in n2c if h], key=len, reverse=True):
            if h in rest:
                refs.append(h)
                rest = rest.replace(h, " ")
        return refs, rest

    def place(op, n2c, lc):
        """差し込む所。要らなければ None"""
        if not isinstance(op, dict) or op.get("shelf") != "calc.col":
            return None
        nm, ex = norm(op)
        if not nm or not ex:
            return None
        if op.get("at"):
            at_s = str(op["at"]).strip()
            atc = n2c.get(at_s) or (col_num(re.sub(r"列$", "", at_s)) if re.fullmatch(r"[A-Za-z]{1,3}列?", at_s) else 0)
            if not atc or atc > lc:
                return None
            if next((h for h, c in n2c.items() if c == atc), None) == nm:
                return None      # 同じ名前の列を式にそろえる（差し込まない）
            if hrs >= 2:
                # 2 段見出しの親の結合の中を指した＝その組の子の列として入れる（上の段の結合を広げ、下の段に名前）
                for m_ in merges:
                    if m_[0] == hr and m_[2] == hr and m_[1] <= atc - 1 and m_[3] >= atc:
                        p = next((h.split("・", 1)[0] for h, c in n2c.items() if c == m_[1] and "・" in h), "")
                        if not p:
                            return None
                        return {"kind": "group", "parent": p, "gf": m_[1], "gl": m_[3], "at": atc}
            return {"kind": "at", "at": atc}
        if hrs >= 2:
            refs, _ = names_in(ex, n2c)
            if len(refs) >= 2 and all("・" in h for h in refs) and len({h.split("・", 1)[0] for h in refs}) == 1:
                p = refs[0].split("・", 1)[0]
                gcs = [c for h, c in n2c.items() if h.startswith(p + "・")]
                if gcs:
                    return {"kind": "group", "parent": p, "gf": min(gcs), "gl": max(gcs), "at": max(gcs) + 1}
        return None

    try:
        ent = light["snap"].sheet(sheet)
    except Exception:
        return _NO_INS
    cells = ent.get("cells") or {}
    sid = ent["props"]["sheetId"]
    merges = [[mg["startRowIndex"] + 1, mg["startColumnIndex"] + 1, mg["endRowIndex"], mg["endColumnIndex"]] for mg in ent.get("merges") or []]
    first = [place(o, name2c, last_c) for o in ops]
    if not any(first):
        return _NO_INS
    if not all(first) or hrs > 2 or not lower_pin_ok("calc.col"):
        return None
    if end_r >= 60 or last_c + len(ops) > 26:
        return None      # 先撃ちの読み（A1:Z60）に表が収まっていない＝エンジンの道で
    hist = []           # 差し込んだ列（その時の座標）

    def orig_of(c):
        for p in reversed(hist):
            if c == p:
                return None
            if c > p:
                c -= 1
        return c

    def ocell(r, c):
        oc = orig_of(c)
        return (cells.get((r, oc)) or {}) if oc else {}

    def restore_rows(r1, r2, c1, c2):
        return {"updateCells": {"range": grid(sid, r1, c1, r2, c2), "fields": "userEnteredValue,userEnteredFormat",
                                "rows": [{"values": [{k: v for k, v in (("userEnteredValue", ocell(r, c).get("userEnteredValue")),
                                                                         ("userEnteredFormat", clean_format(ocell(r, c).get("userEnteredFormat")))) if v}
                                                     for c in range(c1, c2 + 1)]} for r in range(r1, r2 + 1)]}}

    def paste_fmt(r1, c1, r2, c2, tr1, tc1, tr2, tc2):
        return {"copyPaste": {"source": grid(sid, r1, c1, r2, c2), "destination": grid(sid, tr1, tc1, tr2, tc2),
                              "pasteType": "PASTE_FORMAT", "pasteOrientation": "NORMAL"}}

    def put_text(r, c, text):
        return {"updateCells": {"range": grid(sid, r, c, r, c), "fields": "userEnteredValue,userEnteredFormat.horizontalAlignment",
                                "rows": [{"values": [{"userEnteredValue": {"stringValue": text}, "userEnteredFormat": {"horizontalAlignment": "CENTER"}}]}]}}

    reqs, undo_parts, said_at, new_cols, tb_cols = [], [], [], [], [dict(c) for c in tb.get("columns") or []]
    for op in ops:
        nm, ex = norm(op)
        pl = place(op, name2c, last_c)
        if not pl:
            return None
        refs, rest = names_in(ex, name2c)
        if not refs or not re.fullmatch(r"[\s\d.+\-*/()]*", rest):
            return None      # 関数・列記号・文字のある式はエンジンの道で
        for h in refs:       # 日付・時刻の列を使う式はエンジンの道で
            nf = (((ocell(r_a, name2c[h]).get("effectiveFormat") or {}).get("numberFormat")) or {}).get("type")
            if nf in ("DATE", "TIME", "DATE_TIME") or _LOW_DATE_HEAD.search(h):
                return None
        a = pl["at"]
        grp = pl["kind"] == "group"
        do_ins = a <= last_c
        if grp:
            gf, gl, parent = pl["gf"], pl["gl"], pl["parent"]
            # 親の上の段の結合が、組の外へはみ出していない（はみ出していれば形が分からないのでエンジンの道で）
            if any(m_[0] <= hr <= m_[2] and m_[1] <= gl and m_[3] >= gf and (m_[1] < gf or m_[3] > gl or m_[2] > hr) for m_ in merges):
                return None
            if not do_ins and any(m_[0] <= end_r and m_[2] >= hr and m_[1] <= a <= m_[3] for m_ in merges):
                return None
            u_head = [{"unmergeCells": {"range": grid(sid, hr, gf, hr, gl)}}, restore_rows(hr, hr, gf, gl)]
            u_head += [{"mergeCells": {"range": grid(sid, m_[0], m_[1], m_[2], m_[3]), "mergeType": "MERGE_ALL"}}
                       for m_ in merges if m_[0] == hr and m_[2] == hr and gf <= m_[1] and m_[3] <= gl and m_[3] > m_[1]]
        else:
            if a <= first_c or any(m_[0] <= hb and m_[2] >= hr and m_[1] <= a - 1 and m_[3] >= a for m_ in merges):
                return None      # 先頭への差し込み・見出しの結合の中への差し込みはエンジンの道で
            u_head = []
        if do_ins:
            u = [{"deleteDimension": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": a - 1, "endIndex": a}}}] + u_head
            reqs.append({"insertDimension": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": a - 1, "endIndex": a},
                                             "inheritFromBefore": True}})
            hist.append(a)
            name2c = {h: (c + 1 if c >= a else c) for h, c in name2c.items()}
            for m_ in merges:
                if m_[1] >= a:
                    m_[1] += 1
                    m_[3] += 1
                elif m_[3] >= a:
                    m_[3] += 1
            new_cols = [c + 1 if c >= a else c for c in new_cols]
            for c_ in tb_cols:
                if col_num(c_["col"]) >= a:
                    c_["col"] = col_letter(col_num(c_["col"]) + 1)
        else:
            u = [{"unmergeCells": {"range": grid(sid, hr, gf, hr, a)}}, restore_rows(hr, end_r, a, a)] + u_head
        undo_parts.append(u)
        last_c += 1
        L = col_letter(a)
        # 見出し
        if grp:
            sub = nm[len(parent) + 1:].strip() if nm.startswith(parent + "・") else (nm[len(parent):].strip() if nm.startswith(parent) and len(nm) > len(parent) else nm)
            sub = sub or nm
            span_e = gl + 1      # 組の末尾の右隣へ足しても、組の中へ差し込んでも、親の結合は 1 列広がる
            reqs += [{"unmergeCells": {"range": grid(sid, hr, gf, hr, span_e)}},
                     paste_fmt(hr, gf, hr, gf, hr, a, hr, a),
                     put_text(hr, gf, parent),
                     {"mergeCells": {"range": grid(sid, hr, gf, hr, span_e), "mergeType": "MERGE_ALL"}},
                     paste_fmt(hr + 1, a - 1, hr + 1, a - 1, hr + 1, a, hr + 1, a),
                     put_text(hr + 1, a, sub)]
            col_name, tmpl = parent + "・" + sub, a - 1
            name2c[col_name] = a
        else:
            reqs += [paste_fmt(hr, first_c, hb, first_c, hr, a, hb, a),
                     {"unmergeCells": {"range": grid(sid, hr, a, hb, a)}},
                     put_text(hr, a, nm)]
            if hrs > 1:
                reqs.append({"mergeCells": {"range": grid(sid, hr, a, hb, a), "mergeType": "MERGE_ALL"}})
            col_name, tmpl = nm, a - 1
            name2c[nm] = a
        # 明細の式（書式は組の末尾／左隣から）
        hs = sorted([h for h in refs], key=len, reverse=True)

        def mk(r, ex=ex, hs=hs, n2c=dict(name2c)):
            f = ex
            for h in hs:
                f = f.replace(h, f"{col_letter(n2c[h])}{r}")
            return "=" + f
        reqs.append(paste_fmt(r_a, tmpl, r_b, tmpl, r_a, a, r_b, a))
        reqs.append({"updateCells": {"range": grid(sid, r_a, a, r_b, a), "fields": "userEnteredValue",
                                     "rows": [{"values": [{"userEnteredValue": {"formulaValue": mk(r)}}]} for r in range(r_a, r_b + 1)]}})
        pct = bool(re.search(r"率|割合|％|%", nm))
        pct_fmt = {"repeatCell": {"cell": {"userEnteredFormat": {"numberFormat": {"type": "PERCENT", "pattern": "0.0%"}}}, "fields": "userEnteredFormat.numberFormat"}}
        if pct:
            reqs.append(dict(pct_fmt, repeatCell=dict(pct_fmt["repeatCell"], range=grid(sid, r_a, a, r_b, a))))
        if tot:
            reqs.append(paste_fmt(tot, tmpl, tot, tmpl, tot, a, tot, a))
            rate_e = pct or re.search(r"比|単価|平均", nm) or re.search(r"/\s*[A-Z]{1,3}(?![0-9.])", mk(r_a))
            tf = mk(tot) if rate_e else f"=SUM({L}{r_a}:{L}{r_b})"
            reqs.append({"updateCells": {"range": grid(sid, tot, a, tot, a), "fields": "userEnteredValue",
                                         "rows": [{"values": [{"userEnteredValue": {"formulaValue": tf}}]}]}})
            if pct:
                reqs.append(dict(pct_fmt, repeatCell=dict(pct_fmt["repeatCell"], range=grid(sid, tot, a, tot, a))))
        new_cols.append(a)
        said_at.append(nm)
        tb_cols.append({"col": L, "name": col_name, "number": True})
    # 差し込んだ列の最後の座標（後の差し込みで右へずれた分も）
    fin = []
    for k, p in enumerate(hist):
        for p2 in hist[k + 1:]:
            if p2 <= p:
                p += 1
        fin.append(p)
    undo = [x for u in reversed(undo_parts) for x in u]
    tb_after = dict(tb, last_col=col_letter(last_c), columns=sorted(tb_cols, key=lambda c_: col_num(c_["col"])))
    said = [f"{sheet}!{col_letter(c)}列 計算列「{nm}」を追加" for c, nm in zip(new_cols, said_at)]
    raw = {"shelf": "_raw", "requests": reqs, "undo": undo, "touch": [(sheet, hr, first_c, end_r, last_c)],
           "said": " ／ ".join(said), "_shape": True, "_tb_after": tb_after,
           "_fix_ins": {"sheet": sheet, "ins": fin, "new": list(new_cols)}}
    return [raw], said


def lower_ops(ops, light, sheet, sheet_names=None, light_of=None, ok=False):
    """ops を直の道で撃てる形に組み替える。戻り値 (新しい ops, 直した所の文[]) か None（組み替えない）"""
    if not light or not light.get("table") or not ops:
        return None
    ins = _lower_col_inserts(ops, light, sheet)
    if ins is not _NO_INS:
        lower_ops.last_notes = []
        return ins
    tb = light["table"]
    hrs = int(tb.get("header_rows") or 1)       # 2 段見出しは、新しい列の見出しを 2 段ぶん縦に結合する（エンジンの copyHeaderStyle_ と同じ）
    m = re.fullmatch(r"(\d+)-(\d+)", str(tb.get("data") or ""))
    if not m:
        return None
    r_a, r_b = int(m.group(1)), int(m.group(2))
    hr = int(tb["header_row"])
    tot = int(tb.get("total_row") or 0)
    cells = (light["snap"].sheet(sheet).get("cells")) or {}
    cols = tb.get("columns") or []
    name2c = {str(c.get("name") or "").strip(): col_num(c["col"]) for c in cols if c.get("col")}
    first_c, last_c = col_num(tb["first_col"]), col_num(tb["last_col"])
    writes, fmts, copies, said, sorts = {}, [], [], [], []
    news, new_writes, notes = [], [], []          # 新しいシート（抽出・集計）とグラフ
    names_now = list(sheet_names or [])
    mem = {}                                       # 作ったシートの中身（続く手の元になる）
    conv = []                                      # 日付の比べを式に組み替えた印（書く物が無くても直の道へ）
    passthru = []                                  # 見た目だけの手（書式・条件付き書式・入力規則等）＝組み替えずに、そのまま直の道で撃つ

    def cell(r, c):
        return cells.get((r, c)) or {}

    def formula(r, c):
        return str(((cell(r, c).get("userEnteredValue")) or {}).get("formulaValue") or "")

    def raw(r, c):
        uv = cell(r, c).get("userEnteredValue") or {}
        if "stringValue" in uv:
            return uv["stringValue"]
        if "numberValue" in uv:
            return uv["numberValue"]
        return None

    def col_of(name):
        k = str(name or "").strip()
        if k in name2c:
            return name2c[k]
        if re.fullmatch(r"[A-Z]{1,3}", k):
            return col_num(k)
        return None

    def put(r, c, v):
        k = f"{col_letter(c)}{r}"
        if k in writes:
            raise Skip("同じセルを 2 回書く")
        writes[k] = v

    def ev(r, c, depth=0):
        """今の値（この呼び出しで直した値・式を先に）。式は、直した値で計算し直せる形（同じ行の四則）だけ自分で計算する"""
        k = f"{col_letter(c)}{r}"
        f = writes[k] if k in writes and isinstance(writes[k], str) and writes[k].startswith("=") else None
        if k in writes and f is None:
            return writes[k]
        if f is None:
            f = formula(r, c) or None
            if f and writes and depth == 0 or (f and depth > 0):
                pass
            elif not f:
                e = cell(r, c).get("effectiveValue") or {}
                for kk in ("stringValue", "numberValue", "boolValue"):
                    if kk in e:
                        return e[kk]
                return None
            else:
                e = cell(r, c).get("effectiveValue") or {}
                if "errorValue" in e:
                    return cell(r, c).get("formattedValue")
                for kk in ("stringValue", "numberValue", "boolValue"):
                    if kk in e:
                        return e[kk]
                return None
        # 式を計算し直す（=E10*F10 のような同じシートの四則だけ。ほかの式で直した値に関わる物はエンジンの道へ）
        body = f[1:]
        if not re.fullmatch(r"[A-Z]{1,3}\d+(?:\s*[-+*/]\s*(?:[A-Z]{1,3}\d+|\d+(?:\.\d+)?))*", body.strip()) or depth > 3:
            if not writes:
                e = cell(r, c).get("effectiveValue") or {}
                for kk in ("stringValue", "numberValue", "boolValue"):
                    if kk in e:
                        return e[kk]
                return cell(r, c).get("formattedValue")
            raise Skip("直した値に関わる式を計算し直せない")
        def ref(m):
            rr, cc = int(m.group(2)), col_num(m.group(1))
            v = ev(rr, cc, depth + 1)
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise Skip("数でない値の計算")
            return repr(float(v))
        expr = re.sub(r"([A-Z]{1,3})(\d+)", ref, body)
        try:
            val = eval(expr, {"__builtins__": {}}, {})
        except ZeroDivisionError:
            return "#DIV/0!"
        return int(val) if float(val).is_integer() else val

    def src_table(name):
        """元の表: 今のシートか、この呼び出しで作ったシート"""
        if name in (None, "", sheet):
            return {"name": sheet, "hr": hr, "ra": r_a, "rb": r_b, "fc": first_c, "lc": last_c,
                    "names": {c: h for h, c in name2c.items()}, "get": ev,
                    "isdate": lambda r, c: (((cell(r, c).get("effectiveFormat") or {}).get("numberFormat")) or {}).get("type") in ("DATE", "DATE_TIME"),
                    "fmt": lambda c: (((cell(r_a, c).get("userEnteredFormat") or {}).get("numberFormat")) or {})}
        if name in mem:
            return mem[name]
        raise Skip("ほかのシートの表")

    def uniq_id():
        import random
        return random.randint(10 ** 8, 2 ** 31 - 1)

    def tidy_reqs(sid, nrow, ncol, total, num_cols, rows_text):
        bd = {"style": "SOLID", "color": rgb("#9E9E9E")}
        last = nrow
        out = [
            {"updateBorders": {"range": grid(sid, 1, 1, last, ncol), "top": bd, "bottom": bd, "left": bd, "right": bd, "innerHorizontal": bd, "innerVertical": bd}},
            {"repeatCell": {"range": grid(sid, 1, 1, last, ncol), "cell": {"userEnteredFormat": {"verticalAlignment": "MIDDLE"}}, "fields": "userEnteredFormat.verticalAlignment"}},
            {"repeatCell": {"range": grid(sid, 1, 1, 1, ncol), "cell": {"userEnteredFormat": {"backgroundColor": rgb("#1F4E79"), "textFormat": {"bold": True, "foregroundColor": rgb("#FFFFFF")},
                                                                                     "horizontalAlignment": "CENTER", "wrapStrategy": "WRAP"}},
                            "fields": "userEnteredFormat(backgroundColor,textFormat(bold,foregroundColor),horizontalAlignment,wrapStrategy)"}},
        ]
        for c in num_cols:
            out.append({"repeatCell": {"range": grid(sid, 2, c, last, c), "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}, "horizontalAlignment": "RIGHT"}},
                                       "fields": "userEnteredFormat(numberFormat,horizontalAlignment)"}})
        if total:
            out.append({"repeatCell": {"range": grid(sid, last, 1, last, ncol), "cell": {"userEnteredFormat": {"backgroundColor": rgb("#F2F2F2"), "textFormat": {"bold": True}}},
                                       "fields": "userEnteredFormat(backgroundColor,textFormat(bold))"}})
            out.append({"updateBorders": {"range": grid(sid, last, 1, last, ncol), "top": {"style": "DOUBLE", "color": rgb("#595959")}}})
        dims = [(0, 1, 28)] + ([(1, last - 1 if total else last, 24)] if last > 1 else []) + ([(last - 1, last, 26)] if total else [])
        for a0, b0, px in dims:
            if b0 > a0:
                out.append({"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": a0, "endIndex": b0}, "properties": {"pixelSize": px}, "fields": "pixelSize"}})
        for c in range(1, ncol + 1):
            mx = max((sum(2 if ord(ch) > 255 else 1 for ch in str(row[c - 1])) for row in rows_text if c - 1 < len(row)), default=0)
            out.append({"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": c - 1, "endIndex": c},
                                                      "properties": {"pixelSize": max(50, min(360, mx * 7 + 18))}, "fields": "pixelSize"}})
        out.append({"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1}}, "fields": "gridProperties.frozenRowCount"}})
        return out

    def numtxt(v):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return f"{int(v):,}" if float(v).is_integer() else f"{v:,.2f}"
        return str(v if v is not None else "")

    cur_sid = light["snap"].sheet(sheet)["props"]["sheetId"]

    def add_header(at, name):
        """新しい列の見出し: 左端の列の見出しの書式を写し、上の段に名前・中央寄せ。2 段なら縦に結合（戻しは結合を外す）"""
        hb = hr + hrs - 1
        copies.append({"shelf": "fmt.copy", "from": f"{col_letter(first_c)}{hr}:{col_letter(first_c)}{hb}", "to": f"{col_letter(at)}{hr}:{col_letter(at)}{hb}"})
        put(hr, at, name)
        reqs = [{"repeatCell": {"range": grid(cur_sid, hr, at, hb, at), "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                                "fields": "userEnteredFormat.horizontalAlignment"}}]
        und = []
        if hrs > 1:
            reqs.append({"mergeCells": {"range": grid(cur_sid, hr, at, hb, at), "mergeType": "MERGE_ALL"}})
            und.append({"unmergeCells": {"range": grid(cur_sid, hr, at, hb, at)}})
        news.append({"shelf": "_raw", "requests": reqs, "undo": und, "touch": [(sheet, hr, at, hb, at)]})

    next_col = last_c + 1
    for op in ops:
        if not isinstance(op, dict) or (op.get("sheet") and op.get("sheet") != sheet and op.get("sheet") not in mem):
            return None
        s = op.get("shelf")
        if s in LOWER_PINS and not lower_pin_ok(s):
            return None      # エンジンの棚が書き換わった＝この写しは古い。エンジンの道で撃つ（ws-check が知らせる）
        try:
            if s == "filter.extract":
                if not lower_pin_ok(s) or not op.get("col"):
                    return None
                tgt_v = op["value"] if op.get("value") is not None else op.get("equals")
                if tgt_v is None and str(op.get("when") or "").lower() not in ("blank", "notblank", "not_blank"):
                    return None
                into = str(op.get("into") or "抽出").strip()
                if not sheet_names:
                    return None
                T = src_table(op.get("sheet"))
                ci = next((c for c, h in T["names"].items() if h == str(op["col"]).strip()), None) or col_of(op["col"])
                if not ci:
                    return None
                when = str(op.get("when") or "eq").lower()
                isd = T.get("isdate") or (lambda r, c: False)
                fy = next((_low_serial_date(T["get"](r, ci)).year for r in range(T["ra"], T["rb"] + 1)
                           if isd(r, ci) and isinstance(T["get"](r, ci), (int, float))), None)
                if fy is None:
                    fy = next((_low_cmp_date(T["get"](r, ci), False, 2000).year for r in range(T["ra"], T["rb"] + 1)
                               if isinstance(T["get"](r, ci), str) and re.match(r"^\s*\d{4}", T["get"](r, ci)) and _low_cmp_date(T["get"](r, ci), False, 2000)), None)
                if fy is None:
                    from datetime import date as _d
                    fy = _d.today().year
                hdr = [T["names"].get(c, "") for c in range(T["fc"], T["lc"] + 1)]
                rows = []
                for r in range(T["ra"], T["rb"] + 1):
                    v = T["get"](r, ci)
                    if when == "eq" and not _low_cmp_date(str(tgt_v), False, fy):
                        cs = "" if v in (None, "") else (str(int(v)) if isinstance(v, float) and v.is_integer() else str(v))
                        hit = cs == str(tgt_v)
                    else:
                        hit = _low_match(v, isd(r, ci), when, tgt_v, fy)
                        if hit is None:
                            return None
                    if hit:
                        rows.append([T["get"](r, c) for c in range(T["fc"], T["lc"] + 1)])
                if not rows:
                    return None
                ncol = len(hdr)
                if into in names_now:
                    # 既にあるシート: 値だけ消して書く（書式は残す＝エンジンの clearContents と同じ）。戻しは書く前の値
                    if not light_of:
                        return None
                    L2 = light_of(into)
                    if not L2:
                        return None
                    ent2 = L2["snap"].sheet(into)
                    sid_n = ent2["props"]["sheetId"]
                    used = [k for k, c0 in (ent2.get("cells") or {}).items() if (c0.get("userEnteredValue") or {})]
                    mr = max([k[0] for k in used] + [len(rows) + 1])
                    mc = max([k[1] for k in used] + [ncol])
                    if mr >= 60 or mc >= 26:
                        return None      # 読んだ範囲（A1:Z60）を越えるシートはエンジンの道で
                    old_rows = [{"values": [{"userEnteredValue": ((ent2["cells"].get((r, c)) or {}).get("userEnteredValue"))} if ((ent2["cells"].get((r, c)) or {}).get("userEnteredValue")) else {}
                                            for c in range(1, mc + 1)]} for r in range(1, mr + 1)]
                    news.append({"shelf": "_raw", "requests": [{"updateCells": {"range": grid(sid_n, 1, 1, mr, mc), "fields": "userEnteredValue"}}],
                                 "undo": [{"updateCells": {"start": {"sheetId": sid_n, "rowIndex": 0, "columnIndex": 0}, "rows": old_rows, "fields": "userEnteredValue"}}],
                                 "touch": [(into, 1, 1, mr, mc)]})
                else:
                    sid_n = uniq_id()
                    news.append({"shelf": "sheet.new", "name": into, "sheet_id": sid_n, "index": len(names_now)})
                    names_now.append(into)
                reqs = [{"repeatCell": {"range": grid(sid_n, 1, 1, 1, ncol), "cell": {"userEnteredFormat": {"backgroundColor": rgb("#1F4E79"), "textFormat": {"bold": True, "foregroundColor": rgb("#FFFFFF")}}},
                                        "fields": "userEnteredFormat(backgroundColor,textFormat(bold,foregroundColor))"}}]
                for j, c in enumerate(range(T["fc"], T["lc"] + 1), start=1):   # 日付などの数の形を元の列から
                    nf = T["fmt"](c)
                    if nf.get("pattern"):
                        reqs.append({"repeatCell": {"range": grid(sid_n, 2, j, len(rows) + 1, j), "cell": {"userEnteredFormat": {"numberFormat": nf}}, "fields": "userEnteredFormat.numberFormat"}})
                news.append({"shelf": "_raw", "requests": reqs, "said": f"{into}!A1:{col_letter(ncol)}{len(rows) + 1} {len(rows)} 行を抽出"})
                cells_n = {}
                for j, h in enumerate(hdr, start=1):
                    cells_n[f"{col_letter(j)}1"] = h
                for i, row in enumerate(rows, start=2):
                    for j, v in enumerate(row, start=1):
                        if v not in (None, ""):
                            cells_n[f"{col_letter(j)}{i}"] = v
                new_writes.append({"shelf": "write", "sheet": into, "cells": cells_n, "_new": True})
                mrows = {(i, j): v for i, row in enumerate(rows, start=2) for j, v in enumerate(row, start=1)}
                mem[into] = {"name": into, "hr": 1, "ra": 2, "rb": len(rows) + 1, "fc": 1, "lc": ncol,
                             "names": {j: h for j, h in enumerate(hdr, start=1)}, "get": (lambda mr: (lambda r, c: mr.get((r, c))))(mrows),
                             "fmt": (lambda T0, fc0: (lambda c: T0["fmt"](c + fc0 - 1)))(T, T["fc"])}
                continue
            if s == "summary":
                if not lower_pin_ok(s) or not op.get("by") or not op.get("values"):
                    return None
                func = str(op.get("func") or "sum").lower()
                if func not in ("sum", "count"):
                    return None
                T = src_table(op.get("sheet"))
                nm2 = {h: c for c, h in T["names"].items()}
                by = nm2.get(str(op["by"]).strip()) or col_of(op["by"])
                vals_c = [nm2.get(str(v).strip()) or col_of(v) for v in (op["values"] if isinstance(op["values"], list) else [op["values"]])]
                if not by or not all(vals_c):
                    return None
                by_name = T["names"].get(by, str(op["by"]))
                into = op.get("into")
                if not sheet_names:
                    return None
                if not into:
                    into = "集計"
                    if into in names_now:
                        base = f"集計_{by_name}別"
                        into, k2 = base, 2
                        while into in names_now:
                            into, k2 = f"{base}_{k2}", k2 + 1
                exist = into in names_now
                if exist and not ok:
                    return None      # 作り直しは消す手＝確かめが要る（エンジンの道が聞き返す）
                keys, trim_hit = [], False
                for r in range(T["ra"], T["rb"] + 1):
                    k = T["get"](r, by)
                    if k in (None, ""):
                        continue
                    ks = str(k)
                    if ks != ks.strip():
                        trim_hit = True
                    if ks.strip() not in keys:
                        keys.append(ks.strip())
                def normk(v):
                    return re.sub(r"[\s()（）［］\[\]・,，.、。]", "", re.sub(r"株式会社|有限会社|合同会社|\(株\)|\(有\)|\(同\)|㈱|㈲", "", unicodedata.normalize("NFKC", str(v)))).lower()
                groups, order = {}, []
                for k in keys:
                    n0 = normk(k)
                    if n0 not in groups:
                        groups[n0] = []
                        order.append(n0)
                    groups[n0].append(k)
                merged = []
                if any(len(v) > 1 for v in groups.values()):
                    # 書き方の違いで割れる物は 1 行に。名前はマスタ（同じ見出しの列を持ち、値が重ならないほかのシート）の書き方（エンジンの summary と同じ）
                    master = {}
                    for nm in names_now:
                        if nm in (T["name"], into, "_GASクイックの控え") or nm in mem or not light_of:
                            continue
                        L3 = light_of(nm)
                        if not L3 or not L3.get("table"):
                            continue
                        t3 = L3["table"]
                        c3 = next((col_num(c["col"]) for c in t3.get("columns") or [] if str(c.get("name") or "").strip() == by_name), None)
                        if not c3:
                            continue
                        m3 = re.fullmatch(r"(\d+)-(\d+)", str(t3.get("data") or ""))
                        if not m3:
                            continue
                        cand, dup = {}, False
                        for r in range(int(m3.group(1)), int(m3.group(2)) + 1):
                            v3 = Snapshot.value_text(L3["snap"].sheet(nm)["cells"].get((r, c3))).strip()
                            if not v3:
                                continue
                            if normk(v3) in cand:
                                dup = True
                                break
                            cand[normk(v3)] = v3
                        if dup:
                            continue
                        master = cand
                        break
                    if not light_of:
                        return None
                    names_k = []
                    for n0 in order:
                        vs = groups[n0]
                        nm0 = master.get(n0) or vs[0]
                        if len(vs) > 1:
                            merged.append("・".join(f"「{v}」" for v in vs if v != nm0) + f"を「{nm0}」")
                        names_k.append(nm0)
                else:
                    names_k = list(keys)
                variants = [groups[n0] for n0 in order]
                keys = names_k
                sq = "'" + T["name"].replace("'", "''") + "'"
                rng = lambda c: f"{sq}!${col_letter(c)}${T['ra']}:${col_letter(c)}${T['rb']}"
                hdr_row = [by_name] + [T["names"].get(c, "") + ("(件数)" if func == "count" else "") for c in vals_c]
                grid_rows, preview = [hdr_row], []
                qv = lambda v: '"' + str(v).replace('"', '""') + '"'
                for i, k in enumerate(keys):
                    rr = i + 2
                    row = [k]
                    vs = variants[i]
                    for c in vals_c:
                        if len(vs) > 1:
                            hit = "(" + "+".join(f"(TRIM({rng(by)})={qv(v)})" for v in vs) + ")"
                            row.append(f"=SUMPRODUCT({hit}*1)" if func == "count" else f"=SUMPRODUCT({hit}*({rng(c)}))")
                        elif trim_hit:
                            row.append(f"=SUMPRODUCT((TRIM({rng(by)})=$A{rr})*1)" if func == "count" else f"=SUMPRODUCT((TRIM({rng(by)})=$A{rr})*({rng(c)}))")
                        else:
                            row.append(f"=COUNTIFS({rng(by)},$A{rr})" if func == "count" else f"=SUMIFS({rng(c)},{rng(by)},$A{rr})")
                    grid_rows.append(row)
                    if i < 4:
                        tot_v = 0
                        for r in range(T["ra"], T["rb"] + 1):
                            if str(T["get"](r, by) or "").strip() in variants[i]:
                                v = T["get"](r, vals_c[0])
                                tot_v += 1 if func == "count" else (v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0)
                        preview.append(f"{k}: {int(tot_v) if float(tot_v).is_integer() else tot_v}")
                tot_row = ["合計"] + [f"=SUM({col_letter(j + 2)}2:{col_letter(j + 2)}{len(keys) + 1})" for j in range(len(vals_c))]
                grid_rows.append(tot_row)
                ncol = len(hdr_row)
                nrow = len(grid_rows)
                if exist:
                    # 作り直し（ok あり）: 値と書式を消して書き直す。戻しは書く前の値と書式
                    L2 = light_of(into) if light_of else None
                    if not L2:
                        return None
                    ent2 = L2["snap"].sheet(into)
                    sid_n = ent2["props"]["sheetId"]
                    used = list((ent2.get("cells") or {}).keys())
                    mr, mc = max([k[0] for k in used] + [nrow]), max([k[1] for k in used] + [ncol])
                    if mr >= 60 or mc >= 26:
                        return None
                    cur_g = [[Snapshot.value_text(ent2["cells"].get((r, c))) for c in range(1, ncol + 1)] for r in range(1, nrow + 1)]
                    new_g = [[(str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)) for v in row] for row in grid_rows]
                    if cur_g == new_g and not any((ent2["cells"].get((r, c)) or {}).get("userEnteredValue") for r in range(nrow + 1, mr + 1) for c in range(1, mc + 1)):
                        notes.append(f"集計シート「{into}」は最新です（変更なし）")
                        continue
                    old_rows = [{"values": [{k2: v2 for k2, v2 in (("userEnteredValue", (ent2["cells"].get((r, c)) or {}).get("userEnteredValue")),
                                                                    ("userEnteredFormat", clean_format((ent2["cells"].get((r, c)) or {}).get("userEnteredFormat")))) if v2}
                                            for c in range(1, mc + 1)]} for r in range(1, mr + 1)]
                    news.append({"shelf": "_raw", "requests": [{"updateCells": {"range": grid(sid_n, 1, 1, mr, mc), "fields": "userEnteredValue,userEnteredFormat"}}],
                                 "undo": [{"updateCells": {"start": {"sheetId": sid_n, "rowIndex": 0, "columnIndex": 0}, "rows": old_rows, "fields": "userEnteredValue,userEnteredFormat"}}],
                                 "touch": [(into, 1, 1, mr, mc)]})
                else:
                    sid_n = uniq_id()
                    news.append({"shelf": "sheet.new", "name": into, "sheet_id": sid_n, "index": len(names_now)})
                    names_now.append(into)
                txt = [[str(x) for x in grid_rows[0]]] + [[k] + ["0" * 7] * len(vals_c) for k in keys] + [["合計"] + ["0" * 9] * len(vals_c)]
                news.append({"shelf": "_raw", "requests": tidy_reqs(sid_n, nrow, ncol, True, list(range(2, ncol + 1)), txt),
                             "said": f"{into}!A1:{col_letter(ncol)}{nrow} シート「{into}」へ「{T['name']}」の {by_name} ごとの集計（元の表を直すと追従）"})
                new_writes.append({"shelf": "write", "sheet": into, "_new": True,
                                   "cells": {f"{col_letter(j)}{i}": v for i, row in enumerate(grid_rows, start=1) for j, v in enumerate(row, start=1)}})
                notes.append("集計結果: " + " ／ ".join(preview[:4]) + (f" ほか{len(keys) - 3}件" if len(keys) > 3 else ""))
                if trim_hit:
                    notes.append(f"「{by_name}」列の前後の空白を無視してまとめました")
                for c, h in T["names"].items():
                    if re.search(r"状態|ステータス|状況|備考|メモ", h) and any(re.search(r"キャンセル|取消|無効", str(T["get"](r, c) or "")) for r in range(T["ra"], T["rb"] + 1)):
                        notes.append(f"※「{h}」列にキャンセル等の行を含んでいます")
                        break
                if merged:
                    notes.append("書き方の違いをまとめて数えました: " + "、".join(merged[:3]) + "（元の表は直していません。そろえるなら match.master）")
                notes.append(f'別の棚からこの表を参照するときは range:"{into}"（または "{into}!A1:{col_letter(ncol)}{nrow}"）')
                mem[into] = {"name": into, "hr": 1, "ra": 2, "rb": len(keys) + 1, "fc": 1, "lc": ncol, "names": {j: h for j, h in enumerate(hdr_row, start=1)},
                             "get": (lambda g: (lambda r, c: g[r - 1][c - 1] if r - 1 < len(g) and c - 1 < len(g[r - 1]) else None))(grid_rows),
                             "fmt": lambda c: {}, "sid": sid_n}
                continue
            if s == "chart.new":
                if not lower_pin_ok(s) or op.get("edit") or op.get("target") or op.get("at") or op.get("transpose"):
                    return None
                typ = str(op.get("type") or "column").lower()
                if typ not in ("column", "bar", "line", "pie", "area"):
                    return None
                host = op.get("sheet") or sheet
                if host != sheet:
                    return None
                rname = str(op.get("range") or "")
                if rname not in mem:
                    return None      # 作ったシートの表をグラフにする形だけ（ほかはエンジンの道）
                M = mem[rname]
                g_sid = M.get("sid")
                if not g_sid:
                    return None
                r1, r2, c1, c2 = M["hr"], M["rb"], M["fc"], M["lc"]
                src = lambda c: {"sourceRange": {"sources": [grid(g_sid, r1, c, r2, c)]}}
                cid = uniq_id()
                right = max([last_c] + [c for (_r, c) in cells.keys()]) if cells else last_c
                anchor = {"anchorCell": {"sheetId": light["snap"].sheet(sheet)["props"]["sheetId"], "rowIndex": hr - 1, "columnIndex": right + 1}, "offsetXPixels": 0, "offsetYPixels": 0}
                if typ == "pie":
                    spec = {"pieChart": {"legendPosition": "RIGHT_LEGEND", "domain": src(c1), "series": src(c1 + 1)}}
                else:
                    spec = {"basicChart": {"chartType": typ.upper(), "legendPosition": "RIGHT_LEGEND", "headerCount": 1,
                                           "domains": [{"domain": src(c1)}], "series": [{"series": src(c), "targetAxis": "LEFT_AXIS"} for c in range(c1 + 1, c2 + 1)]}}
                if op.get("title"):
                    spec["title"] = op["title"]
                news.append({"shelf": "_raw", "requests": [{"addChart": {"chart": {"chartId": cid, "spec": spec, "position": {"overlayPosition": anchor}}}}],
                             "undo": [{"deleteEmbeddedObject": {"objectId": cid}}], "touch": [(sheet, 0, 0, 0, 0)],
                             "said": f"{sheet}!{rname}!A{r1}:{col_letter(c2)}{r2} グラフを作成（{typ}{'・' + op['title'] if op.get('title') else ''}）"})
                continue
            if s == "filter.where":
                sorts.append(dict(op))
                said.append(f"{sheet}!{tb['first_col']}{hr}:{tb['last_col']}{r_b} フィルタを設定")
                continue
            if s == "sort":
                if op.get("where") or op.get("filter"):
                    return None
                sorts.append(dict(op))
                said.append(f"{sheet}!{tb['first_col']}{r_a}:{tb['last_col']}{r_b} {op.get('col') or op.get('cols')} で{'降順' if op.get('desc') else '昇順'}に並べ替え")
                continue
            if s == "cf.add":
                w0 = str(op.get("when") or "").lower()
                v0 = "" if op.get("value") is None else str(op["value"])
                is_n = bool(re.fullmatch(r"-?\d+(?:\.\d+)?", v0.replace(",", "").strip()))
                if w0 == "between" or (not is_n and w0 in ("gt", "ge", "lt", "le", "eq", "ne") and _low_cmp_date(v0.split("..")[0], False, 2000)):
                    # 日付の比べ: エンジンと同じ式（=AND(ISNUMBER(先頭),先頭 比べ DATE(年,月,日))）。年の無い日付は範囲の先頭の列の年
                    r1, c1, r2, c2 = parse_a1(op["range"])
                    fy = next((_low_serial_date(ev(r, c1)).year for r in range(r1, r2 + 1)
                               if isinstance(ev(r, c1), (int, float)) and (((cell(r, c1).get("effectiveFormat") or {}).get("numberFormat")) or {}).get("type") in ("DATE", "DATE_TIME")), None)
                    if fy is None:
                        from datetime import date as _d
                        fy = _d.today().year
                    a1c = f"{col_letter(c1)}{r1}"
                    de = lambda d: f"DATE({d.year},{d.month},{d.day})"
                    if w0 == "between":
                        if ".." not in v0:
                            return None
                        d1, d2 = _low_cmp_date(v0.split("..")[0], False, fy), _low_cmp_date(v0.split("..")[1], False, fy)
                        if not d1 or not d2:
                            return None
                        lo, hi = min(d1, d2), max(d1, d2)
                        fml = f"=AND(ISNUMBER({a1c}),{a1c}>={de(lo)},{a1c}<={de(hi)})"
                    else:
                        d1 = _low_cmp_date(v0, False, fy)
                        fml = f"=AND(ISNUMBER({a1c}),{a1c}{ {'gt': '>', 'ge': '>=', 'lt': '<', 'le': '<=', 'eq': '=', 'ne': '<>'}[w0] }{de(d1)})"
                    op = dict(op, when="formula", value=fml)
                    conv.append(1)
                fmts.append(dict(op))
                said.append(f"{sheet}!{op.get('range')} 条件付き書式を付与（when: {op.get('when')}）")
            elif s == "seiri":
                if not op.get("col") or any(op.get(k) for k in ("blank_rows", "dedupe", "dates", "tidy", "renumber", "trim_inner")):
                    return None
                ci = col_of(op["col"])
                if not ci:
                    return None
                hname = next((h for h, cc in name2c.items() if cc == ci), str(op["col"]))
                keep = bool(_LOW_CODE_HEAD.search(hname)) or any(
                    isinstance(raw(r, ci), str) and re.match(r"^\s*[+-]?[0０][0-9０-９]", raw(r, ci))
                    for r in range(r_a, r_b + 1) if not formula(r, ci))
                got = []
                for r in range(r_a, r_b + 1):
                    v = raw(r, ci)
                    if formula(r, ci) or not isinstance(v, str):
                        continue
                    nv = v
                    if op.get("halfwidth"):
                        nv = _zen2han(nv)
                    if op.get("trim"):
                        nv = re.sub(r"^[\s　]+|[\s　]+$", "", nv)
                    out = nv
                    cpat = (((cell(r, ci).get("userEnteredFormat") or {}).get("numberFormat")) or {}).get("pattern")
                    if op.get("numbers") and not keep and not re.match(r"^[+-]?0\d", nv):
                        nc = re.sub(r"[０-９，．－＋]", lambda mm: chr(ord(mm.group(0)) - 0xFEE0), nv)
                        nc = re.sub(r"\s*(?:円|個|件|本|枚|台)$", "", re.sub(r"^[¥￥$]\s*", "", nc)).strip()
                        if _LOW_NUM_RE.fullmatch(nc):
                            num = float(nc.replace(",", ""))
                            out = int(num) if num.is_integer() else num
                    if out == v:
                        continue
                    if isinstance(out, str) and _LOW_AUTO_PARSE.search(out):
                        return None        # 書くと数や日付に化ける文字はエンジンの道で（@ の扱い）
                    put(r, ci, out)
                    if cpat == "@" and not isinstance(out, str):
                        # 文字の書式（@）のままだと数を書いても文字に戻る＝エンジンと同じく数の書式に替える（12/2 直の道は黙って飛ばしていた）
                        fmts.append({"shelf": "format", "range": f"{col_letter(ci)}{r}", "number_format": _LOW_NUM_FMT})
                    got.append(f"{col_letter(ci)}{r}")
                if got:
                    said.append(f"{sheet}!{'・'.join(got[:4])}{(' ほか' + str(len(got) - 4) + ' 件') if len(got) > 4 else ''} {hname}列の汚れを直した")
            elif s == "phone.fix":
                ci = col_of(op.get("col"))
                if not ci or op.get("range"):
                    return None
                got = []
                for r in range(r_a, r_b + 1):
                    if formula(r, ci):
                        continue
                    v = raw(r, ci)
                    f = _low_phone(v)
                    if not f:
                        continue
                    pat = (((cell(r, ci).get("userEnteredFormat") or {}).get("numberFormat")) or {}).get("pattern")
                    if str(v) != f or pat != "@":
                        fmts.append({"shelf": "format", "range": f"{col_letter(ci)}{r}", "number_format": "@"})
                        put(r, ci, f)
                        got.append(f"{col_letter(ci)}{r}")
                if not got:
                    return None    # 変更なしの返事はエンジンの言い方に合わせる
                said.append(f"{sheet}!{'・'.join(got[:4])} 電話番号をハイフン区切りに統一（{len(got)} 件）")
            elif s == "calc.tax":
                if op.get("at"):
                    return None
                ci = col_of(op.get("col"))
                if not ci:
                    return None
                mode = str(op.get("mode") or "in").lower()
                rate = float(op["rate"]) if op.get("rate") not in (None, "") else 10.0
                ratio = rate / 100
                ratio_s = str(int(ratio)) if float(ratio).is_integer() else repr(ratio)
                fn = {"round": "ROUND", "ceil": "ROUNDUP"}.get(str(op.get("round") or "floor").lower(), "ROUNDDOWN")
                at = next_col
                next_col += 1
                name = op.get("name") or {"out": "税抜", "tax": "消費税"}.get(mode, "税込")
                add_header(at, name)
                L = col_letter(ci)
                for r in range(r_a, r_b + 1):
                    ref = f"{L}{r}"
                    ex = f"{ref}/(1+{ratio_s})" if mode == "out" else (f"{ref}*{ratio_s}" if mode == "tax" else f"{ref}*(1+{ratio_s})")
                    put(r, at, f'=IF({ref}="","",{fn}({ex},0))')
                fmts.append({"shelf": "format", "range": f"{col_letter(at)}{r_a}:{col_letter(at)}{r_b}", "number_format": _LOW_NUM_FMT})
                said.append(f"{sheet}!{col_letter(at)}列 {name}（税率 {rate:g}%）の列を追加")
            elif s == "calc.col":
                name, expr = str(op.get("name") or "").strip(), str(op.get("expr") or "").strip()
                if not name or not expr:
                    return None
                expr = expr.replace("×", "*").replace("÷", "/").replace("＋", "+")
                expr = re.sub(r"[ー−]", "-", expr)
                hs = sorted([h for h in name2c if h], key=len, reverse=True)
                rest, refs = expr, []
                for h in hs:
                    if h in rest:
                        refs.append(name2c[h])
                        rest = rest.replace(h, " ")
                if not refs or not re.fullmatch(r"[\s\d.+\-*/()]*", rest):
                    return None     # 関数・列記号・文字のある式はエンジンの道で
                for rc in refs:     # 日付・時刻の列を使う式はエンジンの道で
                    hn = next((h for h, c in name2c.items() if c == rc), "")
                    nf = (((cell(r_a, rc).get("effectiveFormat") or {}).get("numberFormat")) or {}).get("type")
                    if nf in ("DATE", "TIME", "DATE_TIME") or re.search(r"日付|日$|時刻|時間|開始|終了|出勤|退勤|納期|期限", hn):
                        return None
                if hrs >= 2 and not op.get("at"):
                    # エンジンは、親・子の 2 段見出しで同じ親の列だけを使う式を、その組の中に差し込む＝列の差し込みはエンジンの道で
                    ref_names = [h for h in hs if h in expr]
                    parents = {h.split("・", 1)[0] for h in ref_names if "・" in h}
                    if len(ref_names) >= 2 and len(parents) == 1 and all("・" in h for h in ref_names):
                        return None
                if op.get("at"):
                    if str(op["at"]).strip() != name or name not in name2c:
                        return None   # 差し込みはエンジンの道で
                    at = name2c[name]
                else:
                    at = next_col
                    next_col += 1
                    add_header(at, name)

                def mk(r, expr=expr, hs=hs):
                    f = expr
                    for h in hs:
                        f = f.replace(h, f"{col_letter(name2c[h])}{r}")
                    return "=" + f
                tmpl = max(first_c, at - 1)
                if tmpl != at:
                    copies.append({"shelf": "fmt.copy", "from": f"{col_letter(tmpl)}{r_a}:{col_letter(tmpl)}{r_b}",
                                   "to": f"{col_letter(at)}{r_a}:{col_letter(at)}{r_b}"})
                for r in range(r_a, r_b + 1):
                    put(r, at, mk(r))
                pct = bool(re.search(r"率|割合|％|%", name))
                if pct:
                    fmts.append({"shelf": "format", "range": f"{col_letter(at)}{r_a}:{col_letter(at)}{r_b}", "number_format": "0.0%"})
                if tot:
                    if tmpl != at:
                        copies.append({"shelf": "fmt.copy", "from": f"{col_letter(tmpl)}{tot}", "to": f"{col_letter(at)}{tot}"})
                    rate_e = pct or re.search(r"比|単価|平均", name) or re.search(r"/\s*[A-Z]{1,3}(?![0-9.])", mk(r_a))
                    put(tot, at, mk(tot) if rate_e else f"=SUM({col_letter(at)}{r_a}:{col_letter(at)}{r_b})")
                    if pct:
                        fmts.append({"shelf": "format", "range": f"{col_letter(at)}{tot}", "number_format": "0.0%"})
                said.append(f"{sheet}!{col_letter(at)}列 計算列「{name}」を{'式にそろえた' if op.get('at') else '追加'}")
            elif s == "total":
                if not tot or op.get("label"):
                    return None    # 合計行を新しく作るのはエンジンの道で（書式ごと作る）
                fixed = []
                want = [col_of(c) for c in op["cols"]] if op.get("cols") else None
                for c in range(first_c, last_c + 1):
                    if want is not None and c not in want:
                        continue
                    hn = next((h for h, cc in name2c.items() if cc == c), "")
                    cur = formula(tot, c).strip()
                    f = f"=SUM({col_letter(c)}{r_a}:{col_letter(c)}{r_b})"
                    if want is None:
                        if not cur or not re.fullmatch(r"=SUM\(\s*\$?[A-Z]{1,3}\$?\d+:\$?[A-Z]{1,3}\$?\d+\s*\)", cur, re.I):
                            continue
                        if _LOW_NO_SUM_HEAD.search(hn):
                            continue
                    if cur != f:
                        put(tot, c, f)
                        fixed.append(col_letter(c))
                if fixed:
                    said.append(f"{sheet}!{col_letter(first_c)}{tot}:{col_letter(last_c)}{tot} 合計行の範囲を直した（{'・'.join(fixed)}列）")
            elif s == "write" and isinstance(op.get("cells"), dict) and op.get("tsv") is None:
                for k, v in op["cells"].items():
                    r1, c1, r2, c2 = parse_a1(k)
                    if (r1, c1) != (r2, c2):
                        return None
                    put(r1, c1, v)
                said.append(f"{sheet}!{'・'.join(list(op['cells'])[:4])} 値・式を書いた")
            elif s in _LOWER_PASSTHRU:
                # 汚れ直し（seiri）と一緒に来た「見出しを太字」等で、全部をエンジンの道（9 秒）に回していた（12/2）
                passthru.append(op)
            else:
                return None
        except Skip:
            return None
    if not writes and not news and not conv:
        return None
    if mem and any(o.get("shelf") == "sort" for o in ops):
        return None
    out_ops = news + copies + fmts + ([{"shelf": "write", "cells": writes}] if writes else []) + new_writes + passthru + sorts
    lower_ops.last_notes = notes
    return out_ops, said + [o["said"] for o in news if o.get("said")]
