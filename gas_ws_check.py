# -*- coding: utf-8 -*-
"""
gas_ws_check.py - Workspace の棚の検査 `py gas.py ws-check`（純 Python・通信なし・数秒）

止める問題が 1 つでもあれば終了コード 1。検査の中身は設計書 第 6.2 節:
  1. 札の検査（形・守り・棚名の決め打ち）と、棚ごとの問題数（4 問以上）
  2. 引く試験: 全問で、期待の棚が全部、返る札の中に入っていること
  3. 数字で出す（止めない）: 1 位率・(なし) の問で 1 位が 6 点以上の数
  4. 前回から落ちた: 前回は札の中にあった期待の棚が今回は入っていない
  5. 手元の記録（止めない）: .ws_misses.tsv のうち今は 6 点以上で引ける物
  6. 説明の量: MCP の ws_* の説明が各 4 行以内・合わせて 16 行以内。手順書に棚の名前の表が無い
通ったら ws_exam/answers.tsv を書く（前回の控え。近道で通す手は作らない）。
"""

import ast
import re
from pathlib import Path

import gas_ws_catalog
import gas_ws_find

HERE = Path(__file__).resolve().parent
EXAM_DIR = HERE / "ws_exam"
ANSWERS = EXAM_DIR / "answers.tsv"
MCP_FILE = HERE / "gas_mcp_server.py"
DOC_FILES = ["WORKSPACE.md", "SKILL.md"]
MIN_QUESTIONS = 4
MIN_FIREABLE = 2       # 棚 1 本につき、指す物が決まる問（? 印の無い問。AI が聞き返さずに撃てる）を 2 問以上
DOC_LINES_EACH = 5   # MCP の説明は 1 本 5 行まで（test_gas_offline と同じ決まり）
DOC_LINES_TOTAL = 13
DOC_NAMES_MAX = 5
RATE_DROP = 5.0


def load_questions(exam_dir=EXAM_DIR):
    """[(期待のリスト or 特別, 頼みの文, 出どころ)]。特別は '(なし)'・'(案内)'"""
    qs = []
    for p in sorted(Path(exam_dir).glob("phrases_*.tsv"), key=lambda x: x.name):
        for n, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if not ln.strip() or ln.lstrip().startswith("#"):
                continue
            parts = ln.split("\t")
            if len(parts) < 2 or not parts[1].strip():
                continue
            exp = parts[0].strip()
            qs.append(([exp] if exp in ("(なし)", "(案内)") else [e.strip().lstrip("?") for e in exp.split("+") if e.strip()], parts[1].strip(), f"{p.name}:{n}"))
    return qs


def parse_alternatives(text):
    """別解の書き方: `棚{引数,引数}+棚` を `|` で並べる。返り値は [[(棚, [引数…]), …], …]"""
    alts = []
    for alt in (text or "").split("|"):
        items = []
        for part in alt.split("+"):
            m = re.match(r"^\s*([a-z0-9.]+)\s*(?:\{([^}]*)\})?\s*$", part)
            if m:
                items.append((m.group(1), [k.strip() for k in (m.group(2) or "").split(",") if k.strip()]))
        if items:
            alts.append(items)
    return alts


def load_extras(exam_dir=EXAM_DIR):
    """問題集の印。{頼みの文: {"ask_ok": 聞き返しも正解, "alts": 別解}}。
    期待の欄で棚の名前に `?` を付けると、AI が聞き返す（質問: …）のも正解に数える。
    3 列目に別解を書ける（例 `seiri{renumber,dedupe}`＝seiri に renumber と dedupe の引数が付いていれば、別の棚と組みでなくても正解）"""
    out = {}
    for p in sorted(Path(exam_dir).glob("phrases_*.tsv"), key=lambda x: x.name):
        for ln in p.read_text(encoding="utf-8").splitlines():
            if not ln.strip() or ln.lstrip().startswith("#"):
                continue
            parts = ln.split("\t")
            if len(parts) < 2:
                continue
            ask_ok = "?" in parts[0]
            alts = parse_alternatives(parts[2]) if len(parts) >= 3 else []
            if ask_ok or alts:
                out[parts[1].strip()] = {"ask_ok": ask_ok, "alts": alts}
    return out


def card_questions(cat):
    """札の `例:` も問題として読む"""
    return [([s["name"]], ask, f"{s['file']}:{s['name']}の例") for s in cat.shelves if s["searchable"] for ask, _ in s["examples"]]


def load_answers(path=ANSWERS):
    out = {}
    p = Path(path)
    if p.exists():
        for ln in p.read_text(encoding="utf-8").splitlines():
            parts = ln.split("\t")
            if len(parts) >= 2 and not ln.startswith("#"):
                out[parts[0]] = [x for x in parts[1].split(",") if x]
    return out


def mcp_doc_lines(path=MCP_FILE):
    """MCP の ws_* 道具の説明（docstring）の行数"""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("ws_"):
            # MCP に出している物（@mcp.tool() 付き）だけ数える。ws_agent はサイドバーの裏方で MCP に出さない（12/3）
            if not any("tool" in ast.unparse(dc) for dc in node.decorator_list):
                continue
            d = ast.get_docstring(node, clean=True) or ""
            out[node.name] = len([x for x in d.splitlines() if x.strip()])
    return out


def doc_shelf_names(cat, files=DOC_FILES, root=HERE):
    """手順書の中でバッククォートに入った棚の名前（種類）"""
    found = set()
    for fn in files:
        p = Path(root) / fn
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8")
        for m in re.finditer(r"`([^`\n]+)`", text):
            if m.group(1) in cat.by_name:
                found.add(m.group(1))
    return found


def run(write=True, exam_dir=EXAM_DIR, answers_path=ANSWERS):
    """検査して (止める問題, 注意, 要約の 1 行, 机上の結果の行) を返す"""
    problems, notes = [], []
    cat = gas_ws_catalog.load()
    problems += gas_ws_catalog.check(cat)
    finder = gas_ws_find.Finder(cat)
    prev = load_answers(answers_path)

    qs = load_questions(exam_dir)
    searchable = [s["name"] for s in cat.shelves if s["searchable"]]
    # 棚ごとの問題数（札の例は数えない）
    count = {n: 0 for n in searchable}
    for exp, _, src in qs:
        if "ijiwaru" in src:
            continue
        for e in exp:
            if e in count:
                count[e] += 1
    for n, c in count.items():
        if c < MIN_QUESTIONS:
            problems.append(f"棚「{n}」の問題が {c} 問です（{MIN_QUESTIONS} 問以上）")
    extras = load_extras(exam_dir)
    fire = {n: 0 for n in searchable}
    for exp, ask, src in qs:
        if "ijiwaru" in src or extras.get(ask, {}).get("ask_ok"):
            continue
        for e in exp:
            if e in fire:
                fire[e] += 1
    for n, c in fire.items():
        if c < MIN_FIREABLE:
            problems.append(f"棚「{n}」の「指す物が決まる問」（? 印なし）が {c} 問です（{MIN_FIREABLE} 問以上。番地や列名を書いた問を残す）")
    for exp, ask, src in qs:
        for e in exp:
            if e not in ("(なし)", "(案内)") and e not in cat.by_name:
                problems.append(f"{src}: 期待の棚「{e}」が目録にありません（{ask}）")

    allq = qs + card_questions(cat)
    top1_ok = top1_n = 0
    none_strong = 0
    answers = {}
    dropped = []
    results = []
    for exp, ask, src in allq:
        picks, scores, guide = finder.find(ask)
        names = [s["name"] for s in picks]
        answers[ask] = names
        top = scores.get(names[0], 0) if names else 0
        real = [e for e in exp if e in cat.by_name]
        if exp == ["(案内)"]:
            ok = bool(guide)
            if not ok:
                problems.append(f"{src}: 案内の項目が出ません（{ask}）")
        elif exp == ["(なし)"]:
            ok = True
            if top >= gas_ws_find.WEAK_SCORE:
                none_strong += 1
        else:
            missing = [e for e in real if e not in names]
            ok = not missing
            if missing:
                msg = f"{src}: 期待の棚 {'・'.join(missing)} が札の中にありません（{ask}） 返った札: {'、'.join(names) or 'なし'}"
                if "ijiwaru" in src:
                    notes.append("机上の問が入りませんでした（語は水増ししない・報告に載せる）: " + msg)   # 机上の意地悪な問は止めず、一覧にして出す
                else:
                    problems.append(msg)
            top1_n += 1
            if names and names[0] in real:
                top1_ok += 1
            was = prev.get(ask)
            if was is not None:
                lost = [e for e in real if e in was and e not in names]
                if lost:
                    dropped.append(f"前回は札の中にあった {'・'.join(lost)} が今回は入っていません（{ask}）")
        results.append((exp, ask, names, ok, top, src))
    problems += dropped
    rate = 100.0 * top1_ok / top1_n if top1_n else 100.0

    # 前回の 1 位率（今の問題で、前回の控えを採点し直す）
    if prev:
        p_ok = p_n = 0
        for exp, ask, _ in allq:
            real = [e for e in exp if e in cat.by_name]
            if real and ask in prev:
                p_n += 1
                if prev[ask] and prev[ask][0] in real:
                    p_ok += 1
        if p_n:
            prate = 100.0 * p_ok / p_n
            if rate < prate - RATE_DROP:
                notes.append(f"注意: 1 位率が前回 {prate:.0f}% から {rate:.0f}% に下がりました")
    if none_strong:
        notes.append(f"(なし) の問で 1 位が {gas_ws_find.WEAK_SCORE} 点以上の物が {none_strong} 問あります")

    # 語の数（第 8.4 節: 札 1 本 8 個まで。段 T0 では数えるだけで、止めるのは番頭が絞った後）
    over = [(s["name"], len(s["words"])) for s in cat.shelves if len(s["words"]) > 8]
    if over:
        notes.append(f"語が 8 個を超えている札が {len(over)} 本あります（番頭が 8 個に絞るまで止めない）: " + "、".join(f"{n}={c}" for n, c in over))

    # api の使われ方（2 回以上使われた型は、棚に上げる候補）
    import gas_ws_api
    for t_, n_, why_ in gas_ws_api.used_types():
        notes.append(f"api で {n_} 回使われた型: {t_}（棚の候補）" + (f" 例: {why_}" if why_ else ""))

    # 手元の記録
    mp = gas_ws_find.MISSES_FILE
    if mp.exists():
        strong = []
        for ln in mp.read_text(encoding="utf-8").splitlines():
            parts = ln.split("\t")
            if len(parts) >= 2:
                picks, scores, _ = finder.find(parts[1])
                if picks and scores.get(picks[0]["name"], 0) >= gas_ws_find.WEAK_SCORE:
                    strong.append(parts[1])
        if strong:
            notes.append(f".ws_misses.tsv のうち、今は引ける物が {len(strong)} 件あります: " + " / ".join(strong[:3]))

    # 説明の量
    lines = mcp_doc_lines()
    for name, n in lines.items():
        if n > DOC_LINES_EACH:
            problems.append(f"MCP の {name} の説明が {n} 行です（{DOC_LINES_EACH} 行以内）")
    total = sum(lines.values())
    if total > DOC_LINES_TOTAL:
        problems.append(f"MCP の ws_* の説明が合わせて {total} 行です（{DOC_LINES_TOTAL} 行以内）")
    names_in_docs = doc_shelf_names(cat)
    if len(names_in_docs) > DOC_NAMES_MAX:
        problems.append(f"手順書（{'・'.join(DOC_FILES)}）に棚の名前が {len(names_in_docs)} 種あります（例として出てよいのは {DOC_NAMES_MAX} 個まで）: " + "、".join(sorted(names_in_docs)))

    summary = f"棚 {len(cat.shelves)} 本・問題 {len(allq)} 問・" + ("全部が札の中" if not [p for p in problems if "札の中にありません" in p] else "札の外に出た問題あり") + (f"（机上の入らなかった問 {len([n for n in notes if n.startswith(chr(26426))])} 問を除く）" if [n for n in notes if n.startswith(chr(26426))] else "") + f"・1 位率 {rate:.0f}%"
    if write and not problems:
        Path(answers_path).write_text("# 前回の検査の控え（頼みの文 → 上位の札）。道具が書く。手で直さない\n" + "".join(f"{a}\t{','.join(n)}\n" for a, n in answers.items()), encoding="utf-8")
    return problems, notes, summary, results


def suggest_misses(limit=15, misses_path=None):
    """手元の .ws_misses.tsv から、まだ弱い頼みを抜き出して TSV テスト雛形を提案する。"""
    mp = Path(misses_path) if misses_path else gas_ws_find.MISSES_FILE
    if not mp.exists():
        return []
    cat = gas_ws_catalog.load()
    finder = gas_ws_find.Finder(cat)
    seen = set()
    out = []
    for ln in reversed(mp.read_text(encoding="utf-8").splitlines()):
        parts = ln.split("\t")
        if len(parts) < 2:
            continue
        ask = parts[1].strip()
        if not ask or ask in seen:
            continue
        seen.add(ask)
        picks, scores, _ = finder.find(ask)
        top_nm = picks[0]["name"] if picks else "(なし)"
        top_sc = scores.get(top_nm, 0) if picks else 0
        if top_sc < gas_ws_find.WEAK_SCORE:
            out.append({"ask": ask, "top": top_nm, "score": top_sc, "tsv": f"?{top_nm}\t{ask}"})
        if len(out) >= limit:
            break
    return out


def _is_portable_ops(ops):
    """特定シートのセル番地・列名・固有値に依存せず、定型フレーズ(combo_phrases.json)として安全に汎用登録できる ops か判定する。"""
    if not isinstance(ops, list) or not ops:
        return False
    deny_shelves = {"api", "script", "rows.delete", "cols.delete", "filter.delete", "sheet.delete", "drive.trash", "write"}
    volatile_keys = {"cells", "range", "sheet", "at", "into", "col", "cols", "rows", "items", "find", "with", "expr", "name", "to", "value", "equals", "values", "ok"}
    for o in ops:
        if not isinstance(o, dict):
            return False
        sh = str(o.get("shelf") or "").strip()
        if not sh or sh in deny_shelves:
            return False
        for k in o:
            if k == "shelf":
                continue
            if k in volatile_keys:
                return False
    return True


def grow_from_logs(limit=15, apply_phrases=False, ask_misses_path=None, api_uses_path=None, phrases_path=None):
    """外れログ(.ws_ask_misses.tsv)のAI正解ペアを現行プランナーで再評価し、未解決の育成候補と即登録フレーズを抽出する。"""
    import json
    import gas_ws_ask

    base_dir = Path(__file__).resolve().parent
    amp = Path(ask_misses_path) if ask_misses_path else gas_ws_ask.ASK_MISSES_FILE
    aup = Path(api_uses_path) if api_uses_path else (base_dir / ".ws_api_uses.tsv")
    pp = Path(phrases_path) if phrases_path else (base_dir / "combo_phrases.json")

    cat = gas_ws_catalog.load()
    finder = gas_ws_find.Finder(cat)
    sample_table = {
        "header_row": 2,
        "data": "3-10",
        "last_col": "F",
        "columns": [
            {"col": "A", "name": "No"},
            {"col": "B", "name": "部署"},
            {"col": "C", "name": "氏名"},
            {"col": "D", "name": "単価", "number": True},
            {"col": "E", "name": "数量", "number": True},
            {"col": "F", "name": "金額", "number": True},
        ],
    }

    ai_pairs = {}
    total_ai_rows = 0
    if amp.exists():
        for ln in amp.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln.strip():
                continue
            cols = ln.split("\t")
            if len(cols) < 6 or cols[3].strip() != "AIで通った":
                continue
            ask_s = cols[2].strip()
            ops_raw = cols[5].strip()
            if not ask_s or not ops_raw:
                continue
            try:
                ops_obj = json.loads(ops_raw)
            except Exception:
                continue
            if not isinstance(ops_obj, list) or not ops_obj:
                continue
            total_ai_rows += 1
            ent = ai_pairs.get(ask_s)
            if ent is None:
                ai_pairs[ask_s] = {"ask": ask_s, "ops": ops_obj, "count": 1}
            else:
                ent["count"] += 1
                ent["ops"] = ops_obj

    already_solved = 0
    portable = []
    rule_candidates = []
    for ask_s, ent in sorted(ai_pairs.items(), key=lambda kv: (-kv[1]["count"], kv[0])):
        plan = gas_ws_ask.plan(ask_s, finder, table=sample_table)
        if plan.fire:
            already_solved += 1
            continue
        item = {
            "ask": ask_s,
            "count": ent["count"],
            "ops": ent["ops"],
            "shelves": [str(o.get("shelf") or "") for o in ent["ops"] if isinstance(o, dict)],
            "reasons": list(plan.reasons[:2]),
        }
        if _is_portable_ops(ent["ops"]):
            portable.append(item)
        else:
            rule_candidates.append(item)

    applied = []
    if apply_phrases and portable:
        cur_phrases = {}
        if pp.exists():
            try:
                loaded = json.loads(pp.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cur_phrases = loaded
            except Exception:
                cur_phrases = {}
        for item in portable[:limit]:
            key = item["ask"]
            if key not in cur_phrases:
                cur_phrases[key] = item["ops"]
                applied.append(key)
        if applied:
            pp.write_text(json.dumps(cur_phrases, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    api_top = []
    if aup.exists():
        acounts = {}
        asamples = {}
        for ln in aup.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln.strip():
                continue
            cols = ln.split("\t")
            rk = cols[1].strip() if len(cols) > 1 else ""
            if not rk:
                continue
            acounts[rk] = acounts.get(rk, 0) + 1
            if len(cols) > 2 and cols[2].strip():
                asamples.setdefault(rk, cols[2].strip())
        for rk, cnt in sorted(acounts.items(), key=lambda x: (-x[1], x[0]))[:limit]:
            api_top.append({"type": rk, "count": cnt, "sample": asamples.get(rk, "")})

    return {
        "total_ai_rows": total_ai_rows,
        "unique_ai_asks": len(ai_pairs),
        "already_solved": already_solved,
        "portable": portable[:limit],
        "portable_total": len(portable),
        "rule_candidates": rule_candidates[:limit],
        "rule_total": len(rule_candidates),
        "applied": applied,
        "api_top": api_top,
    }


def format_grow_report(res, limit=15):
    """grow_from_logs の結果を人間・AI が見やすい育成レポートへ整形する。"""
    import json

    lines = ["=== Workspace 棚当て自己育成レポート (ws-grow) ==="]
    lines.append(
        f"AI正解ログ: {res['total_ai_rows']} 件（ユニーク {res['unique_ai_asks']} 件）"
        f" ／ 現行プランナーで解決済み: {res['already_solved']} 件"
        f" ／ 未解決: {res['portable_total'] + res['rule_total']} 件"
        f"（即登録候補 {res['portable_total']} 件・ルール育成候補 {res['rule_total']} 件）"
    )
    if res.get("applied"):
        lines.append(f"[適用済み] combo_phrases.json に {len(res['applied'])} 件を自動登録しました: " + " / ".join(res["applied"][:5]))
    if res["portable"]:
        lines.append(f"\n[1. 定型フレーズ即登録候補（上位 {len(res['portable'])} 件）] ※ gas('ws-grow --apply') で一括登録可")
        for it in res["portable"][:limit]:
            ops_s = json.dumps(it["ops"], ensure_ascii=False, separators=(",", ":"))
            lines.append(f"  - ({it['count']}回) {it['ask']} => {ops_s}")
    else:
        lines.append("\n[1. 定型フレーズ即登録候補] なし（すべて解決済みまたはルール育成対象）")
    if res["rule_candidates"]:
        lines.append(f"\n[2. ルール／棚育成候補（上位 {len(res['rule_candidates'])} 件）]")
        for it in res["rule_candidates"][:limit]:
            sh_s = "+".join(it["shelves"]) or "?"
            why_s = f" | 理由: {it['reasons'][0]}" if it["reasons"] else ""
            lines.append(f"  - ({it['count']}回) [{sh_s}] {it['ask']}{why_s}")
    if res["api_top"]:
        lines.append(f"\n[3. API逃げ上位（専用棚昇格候補・上位 {min(limit, len(res['api_top']))} 件）]")
        for ap in res["api_top"][:limit]:
            ex = f" (例: {ap['sample']})" if ap["sample"] else ""
            lines.append(f"  - {ap['type']}: {ap['count']} 回{ex}")
    return "\n".join(lines)


def main(write=True, suggest=False):
    problems, notes, summary, _ = run(write=write)
    for p in problems:
        print("[止める] " + p)
    for n in notes:
        print("[注意] " + n)
    if suggest:
        sugs = suggest_misses()
        if sugs:
            print(f"[提案] .ws_misses.tsv の未解決候補（上位 {len(sugs)} 件・TSV雛形）:")
            for s in sugs:
                print(f"  {s['tsv']}   # 現1位: {s['top']} ({s['score']}点)")
    print(("[NG] " if problems else "[OK] ") + summary)
    return 1 if problems else 0
