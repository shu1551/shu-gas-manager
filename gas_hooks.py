"""Claude Code のフック: 道具の直しを速くする 2 つの仕掛け（2026-12-10）。

1. 頼みの始まりと終わりの印を .py_turns.jsonl に残す（py_fix が頼みからの秒数・往復を数える元）。
   - 引数なし（UserPromptSubmit）: {"kind": "ask"}
   - 引数 done（Stop）: {"kind": "done"}
   会話の印（CLAUDE_CODE_SESSION_ID の先頭 8 文字）を添える。頼みの文は残さない。
2. 頼みの文に出た関数名から、この道具の定義・中で呼ぶ関数・関連テストを先に差し込む（読む往復を消す）。
   当たらなければ何も出さない。上限 3,000 字。外れたら py_inspect に戻るだけ。

登録: py gas_hooks.py --install（~/.claude/settings.json に足す・何度撃っても 1 つだけ）。
外す: py gas_hooks.py --uninstall
何があっても頼みを止めない（フックとしては常に 0 で終わる）。
"""
import ast
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG = ROOT / ".py_turns.jsonl"
LIMIT = 3000
MAX_DEF_LINES = 60
SAMPLE_LIMIT = 1200  # 当たる試験の 1 本を中身ごと入れる分
MARK = "gas_hooks.py"


# ---- 1. 頼みの印 ----
def mark(kind: str, log: Path = LOG) -> None:
    rec = {"ts": round(time.time(), 2), "kind": kind}
    sid = (os.environ.get("CLAUDE_CODE_SESSION_ID") or "")[:8]
    if sid:
        rec["sid"] = sid
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


# ---- 2. 先回りの差し込み ----
def _defs(text: str):
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    return {n.name: n for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def _render(rel: str, lines: list, node, cap: int = MAX_DEF_LINES) -> str:
    s, e = node.lineno, getattr(node, "end_lineno", node.lineno)
    shown_e = min(e, s + cap - 1)
    skip = set()
    b0 = node.body[0] if getattr(node, "body", None) else None
    if isinstance(b0, ast.Expr) and isinstance(getattr(b0, "value", None), ast.Constant) and isinstance(b0.value.value, str):
        skip = set(range(b0.lineno + 1, getattr(b0, "end_lineno", b0.lineno) + 1))  # 説明文は 1 行目だけ
    body = "\n".join(f"L{i}: {lines[i - 1]}" for i in range(s, shown_e + 1) if i not in skip)
    more = f"\n... (続きは {rel}:L{shown_e + 1}-L{e})" if shown_e < e else ""
    return f"### {rel}:L{s}-L{e} ({node.name})\n{body}{more}"


def _test_sample(samples, picked) -> str:
    """当たる試験の 1 本を中身ごと返す（試験を足す頼みで、試験ファイルを読みに行く往復を消す・2026-12-10）。

    頼みの的（最初に拾った定義）を使う試験のうち、的のファイルに対応する test_<名>.py の物を先に、短い物を選ぶ。
    試験ファイルの頭の import も添える。上限は SAMPLE_LIMIT 字。
    """
    if not samples or not picked:
        return ""
    first_rel, _, first_node, _ = picked[0]
    want = "test_" + first_rel
    cands = [s for s in samples if first_node.name in s[3]] or samples
    tp, ttext, m, chunk = min(cands, key=lambda s: (s[0].name != want, len(s[3])))
    lines = ttext.splitlines()
    start = ttext.count("\n", 0, m.start()) + 1
    body = chunk.rstrip().splitlines()
    end = start + len(body) - 1
    head = []
    for i, ln in enumerate(lines[:20], 1):
        if ln.startswith(("def ", "class ", "@")):
            break
        if ln.strip():
            head.append(f"L{i}: {ln if len(ln) <= 160 else ln[:160] + ' …'}")
    res = (f"### 当たる試験の 1 本（試験を足すならこの形で、この後ろに続ける）: {tp.name}:L{start}-L{end}"
           f"（全 {len(lines)} 行）\n")
    res += "".join(h + "\n" for h in head[:8])
    room = SAMPLE_LIMIT - len(res) - 60
    for k, ln in enumerate(body):
        row = f"L{start + k}: {ln}\n"
        if len(row) > room:
            res += f"... (続きは {tp.name}:L{start + k}-L{end})\n"
            break
        res += row
        room -= len(row)
    return res


def about_other_tool(prompt: str, root: Path = ROOT) -> bool:
    """頼みがこの道具の物ではない（名指しの .py がここに無い・Excel の話）なら True。外れの中身を渡さない（2026-12-10）。"""
    named = re.findall(r"[\w.-]+\.py\b", prompt)
    if named and not any((root / Path(n).name).exists() for n in named):
        return True
    return bool(re.search(r"Excel|エクセル|VBA|vba_|vbam_", prompt)) and not re.search(r"GAS|gas_", prompt)


def build(prompt: str, root: Path = ROOT) -> str:
    if not prompt or not root.is_dir() or about_other_tool(prompt, root):
        return ""
    # アプリが会話に流す知らせ（ほかの会話の報告など）は頼みではない。引用された頼みの文に反応しない（2026-12-10）
    if re.search(r"<(?:side-sessions-event|task-notification|ci-monitor-event)\b|quoted child output", prompt):
        return ""
    # main・setup のようなよくある語で荷物を増やさない（_ を含むか 7 字以上の名前だけ）
    words = {w for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", prompt) if "_" in w or len(w) >= 7}
    if not words:
        return ""
    srcs, tests = [], []
    for p in sorted(root.glob("*.py")):
        (tests if p.name.startswith("test_") else srcs).append(p)
    # 頼みの文で先に出た名前を先に並べる（的が先頭に来て、上限で押し出されない）。
    # 同じ名前の定義が複数のファイルにあれば、頼みの文に出たファイルの物を取る（2026-12-10）
    found = {}
    for p in srcs:
        try:
            text = p.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        hit = [w for w in words if w in text]
        if not hit:
            continue
        defs = _defs(text)
        lines = text.splitlines()
        for w in hit:
            if w in defs and (w not in found or (p.name in prompt and found[w][0] not in prompt)):
                found[w] = (p.name, lines, defs)
    picked, seen = [], set()
    for w in sorted(found, key=prompt.find):
        if w in seen:
            continue
        seen.add(w)
        rel, lines, defs = found[w]
        node = defs[w]
        picked.append((rel, lines, node, MAX_DEF_LINES))
        # 薄い包み（20 行以下）なら中で呼ぶ同じファイルの関数を 1 段足す（短い順）
        if getattr(node, "end_lineno", node.lineno) - node.lineno <= 20:
            calls = []
            for c in ast.walk(node):
                if isinstance(c, ast.Call) and isinstance(c.func, ast.Name):
                    nm = c.func.id
                    if nm in defs and nm not in seen:
                        seen.add(nm)
                        calls.append(defs[nm])
            calls.sort(key=lambda d: getattr(d, "end_lineno", d.lineno) - d.lineno)
            picked.extend((rel, lines, d, 25) for d in calls)
    if not picked:
        return ""
    names = [n.name for _, _, n, _ in picked]
    test_hits, samples = [], []
    pat = re.compile(r"^def (test_\w+)", re.M)
    for tp in tests:
        try:
            ttext = tp.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        if not any(n in ttext for n in names):
            continue
        for m in pat.finditer(ttext):
            nxt = pat.search(ttext, m.end())
            chunk = ttext[m.start(): nxt.start() if nxt else len(ttext)]
            if any(n in chunk for n in names):
                test_hits.append(f"{tp.name}:{m.group(1)}")
                samples.append((tp, ttext, m, chunk))
    out = ("[先回り] 頼みの文に出た関数の定義（py_inspect と同じ中身）。"
           "これで足りれば読まずに py_fix_batch(publish=題) を撃つ。足りない所だけ py_inspect。\n")
    lim = LIMIT
    skipped = []
    for rel, lines, node, cap in picked:
        block = _render(rel, lines, node, cap) + "\n"
        if len(out) + len(block) > lim:
            # 丸ごと落とさず、上限に収まる所まで切って入れる（頭の行と続きの番地があれば読む往復が減る・2026-12-10）
            room = lim - len(out) - 80
            if room < 400:
                skipped.append(node.name)
                continue
            kept, used = [], 0
            for ln in block.splitlines():
                if used + len(ln) + 1 > room:
                    break
                kept.append(ln)
                used += len(ln) + 1
            m = re.match(r"L(\d+):", kept[-1]) if kept else None
            nxt = int(m.group(1)) + 1 if m else node.lineno
            block = "\n".join(kept) + f"\n... (続きは {rel}:L{nxt}-L{getattr(node, 'end_lineno', node.lineno)})\n"
        out += block
    if skipped:
        out += f"... (上限 {LIMIT} 字のため省略: {'・'.join(skipped)}。要るなら py_inspect で読む)\n"
    if test_hits:
        t = "関連テスト: " + ", ".join(test_hits[:8]) + "\n"
        if len(out) + len(t) <= lim + 300:
            out += t
    return out + _test_sample(samples, picked)



# ---- 登録 ----
def _settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def install(path: Path = None, remove: bool = False) -> str:
    path = path or _settings_path()
    base = f'"{sys.executable}" "{Path(__file__).resolve()}"'
    data, raw = {}, None
    if path.exists():
        try:
            raw = path.read_text(encoding="utf-8-sig")
        except OSError:
            return f"settings.json が読めないので書きませんでした: {path}"
        try:
            data = json.loads(raw or "{}")
        except json.JSONDecodeError:
            return f"settings.json が読めないので書きませんでした: {path}"
        if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict) or (not all(
                isinstance(gs, list) and all(
                    isinstance(g, dict) and isinstance(g.get("hooks", []), list)
                    and all(isinstance(h, dict) for h in g.get("hooks", [])) for g in gs)
                for gs in (data.get("hooks", {}).get(e, []) for e in ("UserPromptSubmit", "Stop")))):
            return f"settings.json の形が違うので書きませんでした: {path}"
        if remove and not any(MARK in str(h.get("command", ""))
                              for e in ("UserPromptSubmit", "Stop")
                              for g in data.get("hooks", {}).get(e, [])
                              for h in g.get("hooks", [])):
            return f"登録はありませんでした: {path}"
        if not remove and all(
                [h.get("command") for g in data.get("hooks", {}).get(e, []) for h in g.get("hooks", [])
                 if MARK in str(h.get("command", ""))] == [base + arg]
                for e, arg in (("UserPromptSubmit", ""), ("Stop", " done"))):
            return f"もう登録されています: {path}"
    elif remove:
        return f"登録はありませんでした: {path}"
    hooks = data.setdefault("hooks", {})
    for event, arg in (("UserPromptSubmit", ""), ("Stop", " done")):
        lst = [g for g in hooks.get(event, [])
               if not any(MARK in str(h.get("command", "")) for h in g.get("hooks", []))]
        if not remove:
            lst.append({"hooks": [{"type": "command", "command": base + arg, "timeout": 5}]})
        if lst:
            hooks[event] = lst
        else:
            hooks.pop(event, None)
    try:
        if raw is not None:
            path.with_name(path.name + ".bak").write_text(raw, encoding="utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        return f"settings.json に書けませんでした: {path}"
    return f"{'外しました' if remove else '登録しました'}: {path}（次の会話から効きます）"


def main(argv) -> int:
    if argv[:1] in (["--install"], ["--uninstall"]):
        print(install(remove=argv[0] == "--uninstall"))
        return 0
    raw = ""
    try:
        raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
    except Exception:
        pass
    kind = "done" if argv[:1] == ["done"] else "ask"
    try:
        mark(kind)
    except Exception:
        pass
    if kind == "ask" and raw:
        try:
            text = build(json.loads(raw).get("prompt", ""))
            if text:
                sys.stdout.buffer.write(text.encode("utf-8"))
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
