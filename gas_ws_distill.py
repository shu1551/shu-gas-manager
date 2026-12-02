# -*- coding: utf-8 -*-
"""
gas_ws_distill.py - オンライン蒸留キャッシュ（AI が 1 回で通した安全な手を先撃ち層へ昇格）

先撃ち（gas_ws_ask.plan）が外れ、AI（gas_ws_agent）が 1 回の do で安全に成功した依頼を
抽象テンプレート（セル番地 {CELL_0}・列名 {COL_0}・列範囲 {COL_0_RANGE}）化してローカルキャッシュに記録し、
次回以降の同型依頼を AI なし（0 往復）で即実行できるようにする。

安全弁:
- 破壊的/高リスクな棚（clear.*, *.delete, *.remove, script, api, ok=True, danger 棚）は蒸留対象外。
- 依頼文に無い固定配列（実データから AI が抽出した items 等）を含む ops も他列誤適用防止のため除外。
- 蒸留発火後に ws_undo されたパターンは undo_count を増やして自動無効化する。
"""

import json
import os
import re
import time
import unicodedata
from pathlib import Path

import gas_ws_catalog

HERE = Path(__file__).resolve().parent
DEFAULT_CACHE_PATH = HERE / ".ws_distill_cache.json"

_EXCLUDED_SHELVES = {"script", "api", "_raw", "write"}
_EXCLUDED_PREFIXES = ("clear.", "sheet.delete", "rows.delete", "cols.delete", "filter.delete", "dedupe")
_CELL_RE = re.compile(r"(?<![A-Za-z0-9_:])([A-Z]{1,3}[0-9]{1,6}(?::[A-Z]{1,3}[0-9]{1,6})?)(?![A-Za-z0-9_:])")
_QUOTE_RE = re.compile(r"[「『\"']([^」』\"'\n{}]{1,40})[」』\"']")
_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.{])(-?\d+(?:\.\d+)?)(?![A-Za-z0-9_.}])")
_UNRESOLVED_PH_RE = re.compile(r"\{(?:CELL|COL|QUOTE|COLOR|NUM)_\d+(?:_RANGE|:int|:float)?\}")


def _load_color_re():
    """ws_shared_defs.json の color_map から安全な色抽出正規表現を構築する。"""
    words = []
    p = HERE / "ws_shared_defs.json"
    if p.exists():
        try:
            cmap = json.loads(p.read_text(encoding="utf-8")).get("color_map") or {}
            for k in cmap:
                ks = str(k or "").strip()
                if not ks or ks.startswith("#") or ks.isascii():
                    continue
                words.append(ks)
                if ks.startswith(("薄", "濃")) and len(ks) >= 2:
                    words.append(ks[0] + "い" + ks[1:])
        except Exception:
            pass
    if not words:
        words = ["薄青", "薄い青", "薄赤", "薄い赤", "薄緑", "薄い緑", "薄黄", "薄い黄",
                 "赤", "青", "緑", "黄", "白", "黒", "グレー", "ピンク", "オレンジ"]
    alts = "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True))
    return re.compile(rf"(?<![ァ-ヶー一-龠A-Za-z0-9_{{])({alts})色?(?![ァ-ヶー一-龠A-Za-z0-9_}}])")


_COLOR_RE = _load_color_re()


def _norm_color_word(raw_c):
    return re.sub(r"^(薄|濃)い", r"\1", str(raw_c or "").strip())


def _extract_tokens(ask, table=None):
    """依頼文からセル番地・列名・引用・色・数値を一貫抽出してパターンと対応辞書を返す。"""
    norm_ask = _norm_text(ask)
    pat = norm_ask

    # 1. セル番地・範囲
    cells_found = []
    for m in _CELL_RE.finditer(norm_ask):
        val = m.group(1)
        if val not in cells_found:
            cells_found.append(val)
    cell_map = {val: f"{{CELL_{i}}}" for i, val in enumerate(cells_found)}
    for val, ph in sorted(cell_map.items(), key=lambda x: len(x[0]), reverse=True):
        pat = pat.replace(val, ph)

    # 2. テーブル列名・列範囲（長い名前優先）
    cols_found = []
    col_ranges = {}
    if table and table.get("columns"):
        col_names = sorted(
            {str(c.get("name") or "").strip() for c in table["columns"] if str(c.get("name") or "").strip()},
            key=len,
            reverse=True,
        )
        for cn in col_names:
            cn_n = _norm_text(cn)
            if cn_n and cn_n in pat and cn not in cols_found:
                cols_found.append(cn)
                rg = _col_range_of(table, cn)
                if rg:
                    col_ranges[cn] = rg
    col_map = {cn: f"{{COL_{i}}}" for i, cn in enumerate(cols_found)}
    for cn, ph in sorted(col_map.items(), key=lambda x: len(_norm_text(x[0])), reverse=True):
        pat = pat.replace(_norm_text(cn), ph)

    # 3. 引用文字列（{...} と未衝突の「...」/『...』/"..."）
    quote_map = {}
    quote_list = []

    def _sub_quote(m):
        val = m.group(1)
        if val not in quote_map:
            quote_map[val] = f"{{QUOTE_{len(quote_list)}}}"
            quote_list.append(val)
        return f"「{quote_map[val]}」"

    pat = _QUOTE_RE.sub(_sub_quote, pat)

    # 4. 色キーワード
    color_map = {}
    color_list = []

    def _sub_color(m):
        raw_c = m.group(1)
        nc = _norm_color_word(raw_c)
        if nc not in color_map:
            ph = f"{{COLOR_{len(color_list)}}}"
            color_map[nc] = ph
            color_map[raw_c] = ph
            color_list.append(nc)
        return color_map[nc]

    pat = _COLOR_RE.sub(_sub_color, pat)

    # 5. 数値（{CELL_0} 等のプレースホルダ内側を避けて抽出）
    num_map = {}
    num_list = []

    def _sub_num(m):
        val = m.group(1)
        if val not in num_map:
            num_map[val] = f"{{NUM_{len(num_list)}}}"
            num_list.append(val)
        return num_map[val]

    pat = _NUM_RE.sub(_sub_num, pat)

    return {
        "norm_ask": norm_ask,
        "pat": pat,
        "cell_map": cell_map,
        "col_map": col_map,
        "col_ranges": col_ranges,
        "quote_map": quote_map,
        "quote_list": quote_list,
        "color_map": color_map,
        "color_list": color_list,
        "num_map": num_map,
        "num_list": num_list,
    }


def _norm_text(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(s or "")).strip())


def _is_safe_ops(ops, catalog=None):
    """蒸留対象として安全な ops かを判定する。"""
    if not isinstance(ops, list) or not ops or len(ops) > 3:
        return False
    cat = catalog or gas_ws_catalog.load()
    for op in ops:
        if not isinstance(op, dict):
            return False
        sh = str(op.get("shelf") or "").strip()
        if not sh or sh in _EXCLUDED_SHELVES:
            return False
        if any(sh.startswith(px) or sh.endswith((".delete", ".remove")) for px in _EXCLUDED_PREFIXES):
            return False
        if op.get("ok"):
            return False
        spec = cat.by_name.get(sh)
        if not spec or spec.get("danger"):
            return False
    return True


def _col_range_of(table, col_name):
    """table から列名に対応するデータ範囲（例: C4:C9）を返す。"""
    if not table or not table.get("columns"):
        return None
    data = str(table.get("data") or "")
    m = re.fullmatch(r"(\d+)-(\d+)", data)
    if not m:
        hr = int(table.get("header_row") or 1)
        r1, r2 = hr + 1, hr + 1
    else:
        r1, r2 = int(m.group(1)), int(m.group(2))
    for c in table["columns"]:
        if str(c.get("name") or "").strip() == col_name and c.get("col"):
            return f"{c['col']}{r1}:{c['col']}{r2}"
    return None


def _abstract(ask, ops, table=None):
    """(ask, ops) を汎用パターン文字列とテンプレート ops に変換する。失敗時は None。"""
    tok = _extract_tokens(ask, table=table)
    norm_ask = tok["norm_ask"]
    if len(norm_ask) < 4:
        return None
    pat = tok["pat"]
    cell_map = tok["cell_map"]
    col_map = tok["col_map"]
    col_ranges = tok["col_ranges"]
    quote_map = tok["quote_map"]
    color_map = tok["color_map"]
    num_map = tok["num_map"]

    # ops 内の値もプレースホルダへ置換し、シリアライズ不能・列固有配列の混入を弾く
    def _subst_val(v):
        if isinstance(v, bool):
            return v
        if isinstance(v, int):
            sv = str(v)
            if sv in num_map:
                return num_map[sv][:-1] + ":int}"
            return v
        if isinstance(v, float):
            for k, ph in num_map.items():
                try:
                    if float(k) == v:
                        return ph[:-1] + ":float}"
                except ValueError:
                    pass
            return v
        if isinstance(v, str):
            if v in cell_map:
                return cell_map[v]
            for cn, rg in col_ranges.items():
                if v == rg:
                    return col_map[cn].replace("}", "_RANGE}")
            if v in col_map:
                return col_map[v]
            if v in quote_map:
                return quote_map[v]
            nc = _norm_color_word(v)
            if v in color_map:
                return color_map[v]
            if nc in color_map:
                return color_map[nc]
            if v in num_map:
                return num_map[v]
            return v
        if isinstance(v, list):
            # 依頼文に全く含まれない固定データ配列（担当者リスト等）は他シート・他列へ汎化できないため除外
            for item in v:
                if isinstance(item, str) and item not in col_map and item not in quote_map and _norm_text(item) not in norm_ask:
                    raise ValueError("ungrounded list item")
            return [_subst_val(x) for x in v]
        if isinstance(v, dict):
            return {k: _subst_val(val) for k, val in v.items()}
        return v

    try:
        tmpl_ops = []
        for op in ops:
            new_op = {}
            for k, v in op.items():
                if k in ("sheet", "ok"):
                    continue
                new_op[k] = _subst_val(v)
            tmpl_ops.append(new_op)
    except ValueError:
        return None

    return pat, tmpl_ops


def _load_cache(cache_path=None):
    p = Path(cache_path) if cache_path else DEFAULT_CACHE_PATH
    if not p.exists():
        return {"patterns": {}}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("patterns"), dict):
            return d
    except Exception:
        pass
    return {"patterns": {}}


def _save_cache(data, cache_path=None):
    p = Path(cache_path) if cache_path else DEFAULT_CACHE_PATH
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def record_success(ask, ops, table=None, sheet="", cache_path=None):
    """AI が 1 回で安全に成功した (ask, ops) を蒸留キャッシュに記録する。"""
    if os.environ.get("GAS_WS_DISTILL", "1").strip() == "0":
        return None
    if cache_path is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    if not _is_safe_ops(ops):
        return None
    abs_res = _abstract(ask, ops, table=table)
    if not abs_res:
        return None
    pat, tmpl_ops = abs_res
    data = _load_cache(cache_path)
    patterns = data["patterns"]
    ent = patterns.get(pat)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    if ent and ent.get("ops") == tmpl_ops:
        ent["hits"] = int(ent.get("hits") or 0) + 1
        ent["updated_at"] = now
    else:
        patterns[pat] = {
            "ops": tmpl_ops,
            "hits": 1,
            "undo_count": 0,
            "sample_ask": str(ask or "")[:120],
            "created_at": now,
            "updated_at": now,
        }
    _save_cache(data, cache_path)
    return pat


def try_resolve(ask, table=None, sheet="", finder=None, cache_path=None):
    """未発火の依頼を蒸留キャッシュから復元できる場合 (ops, pattern_key) を返す。無理なら None。"""
    if os.environ.get("GAS_WS_DISTILL", "1").strip() == "0":
        return None
    if cache_path is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    tok = _extract_tokens(ask, table=table)
    if len(tok["norm_ask"]) < 4:
        return None
    data = _load_cache(cache_path)
    patterns = data.get("patterns") or {}
    if not patterns:
        return None

    pat = tok["pat"]
    ent = patterns.get(pat)
    if not ent:
        return None
    if int(ent.get("undo_count") or 0) > 0 or int(ent.get("hits") or 0) < 1:
        return None

    all_ph = {}
    for val, ph in tok["cell_map"].items():
        all_ph[ph] = val
    for cn, ph in tok["col_map"].items():
        all_ph[ph] = cn
        if cn in tok["col_ranges"]:
            all_ph[ph.replace("}", "_RANGE}")] = tok["col_ranges"][cn]
    for i, val in enumerate(tok["quote_list"]):
        all_ph[f"{{QUOTE_{i}}}"] = val
    for i, val in enumerate(tok["color_list"]):
        all_ph[f"{{COLOR_{i}}}"] = val
    for i, val in enumerate(tok["num_list"]):
        all_ph[f"{{NUM_{i}}}"] = val
        try:
            all_ph[f"{{NUM_{i}:int}}"] = int(float(val)) if "." in val else int(val)
            all_ph[f"{{NUM_{i}:float}}"] = float(val)
        except ValueError:
            pass

    def _fill(v):
        if isinstance(v, str):
            if v in all_ph:
                return all_ph[v]
            if _UNRESOLVED_PH_RE.search(v):
                raise ValueError("unresolved placeholder")
            return v
        if isinstance(v, list):
            return [_fill(x) for x in v]
        if isinstance(v, dict):
            return {k: _fill(val) for k, val in v.items()}
        return v

    try:
        ops = [_fill(op) for op in (ent.get("ops") or [])]
    except ValueError:
        return None

    if not _is_safe_ops(ops):
        return None
    return ops, pat


def mark_undone(pattern_key, cache_path=None):
    """蒸留で発火した手が ws_undo されたら、そのパターンの undo_count を増やして自動無効化する。"""
    if not pattern_key:
        return False
    data = _load_cache(cache_path)
    ent = (data.get("patterns") or {}).get(pattern_key)
    if not ent:
        return False
    ent["undo_count"] = int(ent.get("undo_count") or 0) + 1
    ent["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save_cache(data, cache_path)
    return True


def seed_from_misses(misses_path=None, table=None, cache_path=None):
    """.ws_ask_misses.tsv の mcp_ai 成功行から安全なパターンを蒸留キャッシュへ初期投入する。"""
    mp = Path(misses_path) if misses_path else (HERE / ".ws_ask_misses.tsv")
    if not mp.exists():
        return 0
    added = 0
    for ln in mp.read_text(encoding="utf-8").splitlines():
        parts = ln.split("\t")
        if len(parts) < 6 or parts[1].strip() != "mcp_ai":
            continue
        ask = parts[2].strip()
        try:
            ops = json.loads(parts[5].strip())
            if isinstance(ops, dict):
                ops = [ops]
        except Exception:
            continue
        if record_success(ask, ops, table=table, cache_path=cache_path):
            added += 1
    return added
