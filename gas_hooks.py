"""Claude Code のフック: 道具の直しを速くする 2 つの仕掛け（2026-12-10）。

1. 頼みの始まりと終わりの印を .py_turns.jsonl に残す（py_fix が頼みからの秒数・往復を数える元）。
   - 引数なし（UserPromptSubmit）: {"kind": "ask"}
   - 引数 done（Stop）: {"kind": "done"}
   会話の印（CLAUDE_CODE_SESSION_ID の先頭 8 文字）を添える。頼みの文は残さない。
2. 頼みの文に出た関数名から、この道具の定義・中で呼ぶ関数・関連テストを先に差し込む（読む往復を消す）。
   当たらなければ何も出さない。上限 3,000 字。外れたら py_inspect に戻るだけ。

登録: py gas_hooks.py --install（~/.claude/settings.json に足す・何度撃っても 1 つだけ）。
外す: py gas_hooks.py --uninstall
3. guard: py gas_hooks.py --install guard で、道具の .py を手（Edit・Write・台本・sed など）で書き換える手を止めて py_fix へ回す。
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
           "直す前に、足りない所（呼び元・試験）は py_inspect で読む。\n")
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
# ---- 3. 道具の .py の手直しを止める（PreToolUse・頼んだ人だけ --install guard・2026-12-25）----
GUARD_TOOLS = "Edit|Write|Bash|PowerShell"
_STR = r"[rRbBfFuU]{0,2}(?:'([^'\n]*)'|\"([^\"\n]*)\")"


def _tool_py(path, cwd=""):
    """道具の .py を指す道なら、その名前（違えば ""）。控えや試しの写し（このフォルダの外）は数えない。"""
    s = re.sub(r"/+", "/", str(path).strip().strip("\"'").replace("\\", "/"))
    folder, _, name = s.rpartition("/")
    if not name.endswith(".py") or not (ROOT / name).is_file():
        return ""
    if folder in ("", "."):
        folder = re.sub(r"/+", "/", str(cwd).replace("\\", "/")).rstrip("/")
        if folder.startswith("?"):  # cd の無い命令: そこに同じ名前の物が無いなら、後で道具のフォルダで走らせる台本
            folder = folder[1:]
            if not (Path(folder) / name).is_file():
                return name
    if folder.split("/")[-1] != ROOT.name:
        return ""
    # 全部の道が分かるなら、本物のフォルダかまで見る（試しに丸ごと写したフォルダは止めない）
    full = folder if re.match(r"[A-Za-z]:/|/", folder) else f"{str(cwd).lstrip('?')}/{folder}"
    full = re.sub(r"^/([A-Za-z])/", r"\1:/", re.sub(r"/+", "/", full.replace("\\", "/")))
    if re.match(r"[A-Za-z]:/", full) and "$" not in full:
        try:
            return name if Path(full).resolve() == ROOT else ""
        except OSError:
            pass
    return name


def _expr_paths(expr, code, depth=0):
    """Python の式が指しうる道の並び。変数は、同じ台本の中の代入（何度もあれば全部）から引く。"""
    outs = [""]
    for m in re.finditer(_STR + r"|\b([A-Za-z_]\w*)\b", expr):
        if m.group(3) is None:
            got = [m.group(1) if m.group(1) is not None else m.group(2)]
        elif depth < 3:
            vals = re.findall(r"(?:^|[\n;(\s])" + re.escape(m.group(3)) + r"\s*=\s*([^=\n;][^\n;]*)", code)
            got = [p for v in vals[:6] for p in _expr_paths(v, code, depth + 1) if p]
        else:
            got = []
        got = [g for g in dict.fromkeys(got) if g and g not in ("w", "wb", "a", "utf-8")]
        if got:
            outs = [(o + "/" + g) if o else g for o in outs for g in got][:24]
    return outs


def hand_edit(tool, inp, cwd=""):
    """手で書き換えようとしている道具の .py の名前（無ければ ""）。"""
    if tool in ("Edit", "Write"):
        hit = _tool_py(inp.get("file_path", ""), cwd)
        if hit or tool == "Edit" or not str(inp.get("file_path", "")).endswith(".py"):
            return hit
        code = str(inp.get("content", ""))  # 書き換える台本を先に作る手も同じ
    else:
        code = str(inp.get("command", ""))
    if ".py" not in code:
        return ""
    cds = re.findall(r"(?:^|[\n;&(]|&&)\s*(?:cd|Set-Location)\s+(\"[^\"\n]+\"|'[^'\n]+'|[^\s;&]+)", code)
    if cds:
        cds = [c.strip("\"'").replace("\\", "/").rstrip("/") for c in cds]
        cwd = next((c for c in cds if c.split("/")[-1] == ROOT.name), cds[-1])
    elif cwd:
        cwd = "?" + str(cwd)
    exprs = re.findall(r"\bopen\(\s*([^\n]*?),\s*(?:mode\s*=\s*)?['\"][wa]b?\+?['\"]", code)
    exprs += re.findall(r"((?:Path\([^\n()]*\)|\([^\n()]*\)|\b\w+))\.write_(?:text|bytes)\(", code)
    for e in exprs:
        e = re.split(r"\bopen\(", e)[-1]
        paths = _expr_paths(e, code)
        hit = next((h for h in (_tool_py(p, cwd) for p in paths) if h), "")
        if hit:
            return hit
        fns = re.findall(r"\bdef (\w+)\([^)\n]*\b" + re.escape(e.strip()) + r"\b", code) if re.fullmatch(r"\s*\w+\s*", e) else []
        for fn in fns:
            for a, b in re.findall(r"\b" + fn + r"\(\s*" + _STR, code):  # 道を引数で受ける関数: 呼び元の渡す名前
                if _tool_py(a or b, cwd):
                    return _tool_py(a or b, cwd)
        if not any(re.search(r"\.\w{1,5}$", p) for p in paths):
            # 道が関数の引数や for の変数で来る台本: 台本の中で名指しした道具を見る
            at = next((p for p in paths if p.replace("\\", "/").rstrip("/").split("/")[-1] == ROOT.name), cwd)
            for a, b in re.findall(_STR, code):
                hit = _tool_py(a or b, str(at).rstrip("\\/"))
                if hit:
                    return hit
    if tool in ("Edit", "Write"):
        return ""
    arg = r"(\"[^\"\n]+\"|'[^'\n]+'|[^\s;&|<>]+)"
    for m in re.finditer(r"\bsed\s+(?:-\w+\s+)*-i[^\n;&|]*|\bperl\s+-\w*i[^\n;&|]*", code):
        for a in re.findall(arg, m.group(0)):
            if _tool_py(a, cwd):
                return _tool_py(a, cwd)
    outs = re.findall(r"(?<![<=\-])>{1,2}\s*" + arg, code) + re.findall(r"\btee\s+(?:-a\s+)?" + arg, code)
    outs += re.findall(r"\b(?:Set-Content|Add-Content|Out-File)\s+(?:-(?:Literal|File)?Path\s+)?" + arg, code, re.I)
    outs += re.findall(r"WriteAll(?:Text|Lines|Bytes)\(\s*" + arg, code)
    for m in re.finditer(r"(?:^|[\n;&])\s*(?:cp|mv|Copy-Item|Move-Item)\s+([^\n;&|]+)", code):
        a = [x for x in re.findall(arg, m.group(1)) if not x.startswith("-")]
        if len(a) >= 2:
            last = a[-1].strip("\"'")
            outs.append(last)
            outs += [last + "/" + re.split(r"[\\/]", x.strip("\"'"))[-1] for x in a[:-1]]
    return next((h for h in (_tool_py(o, cwd) for o in outs) if h), "")


def guard_reason(data):
    """手直しを止めて返す文（止めないなら ""）。py_fix の側が壊れて動かないときは、直せなくなるので止めない。"""
    name = hand_edit(str(data.get("tool_name") or ""), data.get("tool_input") or {}, str(data.get("cwd") or ""))
    if not name:
        return ""
    for f in ("gas_mcp_server.py", "py_symbols.py"):
        try:
            compile((ROOT / f).read_text(encoding="utf-8-sig"), f, "exec")
        except (OSError, SyntaxError, ValueError):
            return ""
    return (f"道具の {name} を手で書き換える手なので止めました（何も書いていません）。gas-manager の py_fix で直してください: "
            f'py_fix(edits=[{{"file": "{name}", "old": "…", "new": "…"}}])。直した後の試し撃ちも 1 回で済みます: '
            'run="台本の道.py 引数"。読むのは py_inspect、公開は py_fix(publish="題")。')


def _settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def install(path: Path = None, remove: bool = False, guard: bool = False) -> str:
    path = path or _settings_path()
    base = f'"{sys.executable}" "{Path(__file__).resolve()}"'
    events = ("UserPromptSubmit", "Stop", "PreToolUse")
    ours = lambda g: any(MARK in str(h.get("command", "")) for h in g.get("hooks", []))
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
                for gs in (data.get("hooks", {}).get(e, []) for e in events))):
            return f"settings.json の形が違うので書きませんでした: {path}"
        if remove and not any(ours(g) for e in events for g in data.get("hooks", {}).get(e, [])):
            return f"登録はありませんでした: {path}"
    elif remove:
        return f"登録はありませんでした: {path}"
    want = [("UserPromptSubmit", ""), ("Stop", " done")]
    if guard or any(ours(g) for g in data.get("hooks", {}).get("PreToolUse", [])):  # 前に足してあれば残す
        want.append(("PreToolUse", " guard"))
    if raw is not None and not remove and all(
            [h.get("command") for g in data.get("hooks", {}).get(e, []) for h in g.get("hooks", [])
             if MARK in str(h.get("command", ""))] == [base + arg]
            for e, arg in want):
        return f"もう登録されています: {path}"
    hooks = data.setdefault("hooks", {})
    for event, arg in want:
        lst = [g for g in hooks.get(event, []) if not ours(g)]
        if not remove:
            entry = {"hooks": [{"type": "command", "command": base + arg, "timeout": 5}]}
            if event == "PreToolUse":
                entry = {"matcher": GUARD_TOOLS, **entry}
            lst.append(entry)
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
        print(install(remove=argv[0] == "--uninstall", guard="guard" in argv[1:]))
        return 0
    if argv[:1] == ["guard"]:  # 道具を撃つたびに通る。印は残さない
        try:
            why = guard_reason(json.loads(sys.stdin.buffer.read().decode("utf-8-sig", errors="replace") or "{}"))
        except Exception:
            why = ""
        if why:
            sys.stdout.buffer.write(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": why}},
                ensure_ascii=False).encode("utf-8"))
            sys.stdout.flush()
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
