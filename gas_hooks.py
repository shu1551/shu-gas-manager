"""Claude Code のフック: 道具の直しを速くする 2 つの仕掛け（2026-12-10）。

1. 頼みの始まりと終わりの印を .py_turns.jsonl に残す（py_fix が頼みからの秒数・往復を数える元）。
   - 引数なし（UserPromptSubmit）: {"kind": "ask"}
   - 引数 done（Stop）: {"kind": "done"}
   会話の印（CLAUDE_CODE_SESSION_ID の先頭 8 文字）を添える。頼みの文は残さない。
2. 頼みの文に出た関数名から、この道具の定義・中で呼ぶ関数・関連テストを先に差し込む（読む往復を消す）。
   当たらなければ何も出さない。上限 3,000 字。外れたら py_inspect に戻るだけ。
3. 「〜のときは「〜」と返す」の直しは、道具が下書き（直し・試験・題）まで作って差し込む（先撃ち）。
   AI は py_fix_batch(draft=番号) を 1 手撃って写すだけ。道具が決め切れない所は穴（条件の式・試験の中身）だけ空ける。
   AI が埋めた穴は言い回しごとに覚え、次の同じ頼みは道具が埋める。
   「形が違うとき」は、関数がデータをどう読んでいるか（.get・[]・for・.items）から、入れ子の中まで確かめる式を道具が組む
   （穴の式を AI に考えさせると、max で前より長く考えたため・2026-12-10）。

登録: py gas_hooks.py --install（~/.claude/settings.json に足す・何度撃っても 1 つだけ）。
外す: py gas_hooks.py --uninstall
何があっても頼みを止めない（フックとしては常に 0 で終わる）。
"""
import ast
import difflib
import json
import os
import re
import subprocess
import sys
import textwrap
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
    # 直しの先撃ち（2026-12-10）: 下書きが出来たら定義は渡さない（読む物が無ければ考える物も無い）
    drafted = None
    if FIX_RE.search(prompt):
        try:
            drafted = _draft(prompt, picked, root)
        except Exception as e:  # 型に合わない・作れない（理由を外れの記録に残し、いつもの先回りに戻る）
            drafted = None
            _miss(root, f"{picked[0][0]}\t{picked[0][2].name}", f"{type(e).__name__}: {e}", prompt)
    if drafted and drafted[1] == "full":
        return drafted[0]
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
    if drafted and drafted[1] == "hole":
        out = drafted[0] + "（穴を埋める材料: 関数の定義）\n"
    else:
        out = ((drafted[0] if drafted else "") + "[先回り] 頼みの文に出た関数の定義（py_inspect と同じ中身）。"
               "これで足りれば読まずに py_fix_batch(publish=題) を撃つ。足りない所だけ py_inspect。\n")
    lim = LIMIT + (len(out) if drafted else 0)  # 下書きの分は上限に数えない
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
    return out + ("" if drafted else _test_sample(samples, picked))  # 組みかけは下書きに試験の全文がある


# ---- 3. 直しの先撃ち（2026-12-10）----
# 「〜のときは「〜」と返す」の頼みは、道具が下書き（直す所・試験・題）まで作って差し込み、AI は 1 手撃って写すだけにする。
# 型で決め切れない所だけ穴（cond＝条件の式・setup＝試験の前置き・call＝試験の呼び方）を空ける。埋めた穴は言い回しごとに覚える。
FIX_RE = re.compile(r"「(?P<say>[^「」\n]+)」\s*(?:と|を)\s*(?:返|出|言|知らせ)")
_ASK_RE = re.compile(r"[？?]|ますか|でしょうか")
_NO_PUSH_RE = re.compile(r"(?:push|プッシュ|公開)\s*(?:は|を)?\s*(?:しない|せず|まだ)")
HOLES = {"cond": "⟪cond⟫", "setup": "⟪setup⟫", "call": "⟪call⟫"}
_IDIOMS = (
    ("write", re.compile(r"書け(?:ない|ず|ません)|書き込め(?:ない|ず|ません)|書き込みに失敗|保存(?:でき(?:ない|ず)|に失敗)|読み取り専用|書き出せ")),
    ("read", re.compile(r"読み込め(?:ない|ず)|読み取れ(?:ない|ず)|開け(?:ない|ず)|権限が(?:無|な)|アクセスでき(?:ない|ず)")),
    ("shape", re.compile(r"形が(?:違|ちが|おかし|変)|(?:辞書|dict|オブジェクト|リスト|list|配列)\s*(?:で|じゃ)(?:は)?な")),
    ("broken", re.compile(r"壊れ|こわれ|JSON\s*(?:で|じゃ)(?:は)?な|パースでき|解析でき|読めな")),
    ("missing", re.compile(r"(?:ファイル|\.\w{2,5}|パス)\s*が\s*(?:無|な|存在しな|見つからな)")),
    ("empty", re.compile(r"が\s*(?:空|未設定|未入力|None)")),
)
# 「〜が空」の〜を引数の名前に当てる言葉（英字の語はそのまま名前として当てる）
_EMPTY_RE = re.compile(r"(?P<w>[^\s、,。]+?)\s*が\s*(?:空|未設定|未入力|None)")
_WORDS = {"鍵": ("key", "token", "secret"), "キー": ("key",), "トークン": ("token",), "名前": ("name",),
          "パス": ("path",), "番号": ("id", "no", "num"), "本文": ("body", "text"), "文": ("text",), "題": ("title",),
          "一覧": ("items", "rows", "names"), "値": ("value", "val"), "頼み": ("ask", "prompt"), "式": ("expr", "formula")}
_OS_ERR = {"OSError", "IOError", "PermissionError", "EnvironmentError", "Exception", "BaseException"}
_CATCH = {"write": ("OSError", _OS_ERR), "read": ("OSError", _OS_ERR),
          "broken": ("json.JSONDecodeError", {"JSONDecodeError", "ValueError", "Exception", "BaseException"})}
_KINDS = {"write": {"write"}, "read": {"read"}, "broken": {"parse"}}
_SLUG = {"write": "cannot_write", "read": "cannot_read", "broken": "broken_json", "shape": "wrong_shape",
         "missing": "missing_file", "empty": "empty_value", "hole": "guard"}
_WRITE_ATTRS = {"write_text", "write_bytes", "mkdir", "touch", "unlink", "rename", "rmdir", "chmod", "symlink_to"}
_READ_ATTRS = {"read_text", "read_bytes"}
_MOD_CALLS = {"json": {"dump": "write", "loads": "parse", "load": "parse"}, "pickle": {"dump": "write"},
              "os": dict.fromkeys(("remove", "replace", "rename", "makedirs", "unlink", "mkdir"), "write"),
              "shutil": dict.fromkeys(("copy", "copy2", "copyfile", "move", "rmtree", "copytree"), "write")}
_MUTATORS = {"setdefault", "append", "extend", "insert", "pop", "remove", "clear", "update", "add", "discard", "popitem"}


def _q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _ch(line: str, col: int) -> int:
    """ast の位置（UTF-8 のバイト数）を文字数に直す。"""
    return len(line.encode("utf-8")[:col].decode("utf-8", errors="ignore"))


def _open_writes(c, pos: int) -> bool:
    mode = c.args[pos] if len(c.args) > pos else next((k.value for k in c.keywords if k.arg == "mode"), None)
    return isinstance(mode, ast.Constant) and isinstance(mode.value, str) and any(x in mode.value for x in "wax+")


def _call_kind(c):
    """呼び出しの種類（write / read / parse / mutate / None）と、試験で止めるときの的（monkeypatch の名前）。"""
    f = c.func
    if isinstance(f, ast.Name) and f.id == "open":
        return ("write" if _open_writes(c, 1) else "read"), "open"
    if not isinstance(f, ast.Attribute):
        return None, None
    base = f.value.id.lstrip("_") if isinstance(f.value, ast.Name) else ""
    if base in _MOD_CALLS and f.attr in _MOD_CALLS[base]:
        return _MOD_CALLS[base][f.attr], f"{base}.{f.attr}"
    if f.attr in _WRITE_ATTRS:
        return "write", f"pathlib.Path.{f.attr}"
    if f.attr in _READ_ATTRS:
        return "read", f"pathlib.Path.{f.attr}"
    if f.attr == "open":
        return ("write" if _open_writes(c, 0) else "read"), "pathlib.Path.open"
    return ("mutate", None) if f.attr in _MUTATORS else (None, None)


def _own_exprs(st):
    """文そのものの式（入れ子の文の中は数えない）。"""
    if isinstance(st, (ast.If, ast.While)):
        return [st.test]
    if isinstance(st, (ast.For, ast.AsyncFor)):
        return [st.target, st.iter]
    if isinstance(st, (ast.With, ast.AsyncWith)):
        return [it.context_expr for it in st.items]
    if isinstance(st, (ast.Try, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) or type(st).__name__ in ("TryStar", "Match"):
        return []
    return [st]


def _calls_in(st):
    return [(k, t, c) for ex in _own_exprs(st) for c in ast.walk(ex) if isinstance(c, ast.Call)
            for k, t in [_call_kind(c)] if k]


def _walk_stmts(body, chain=()):
    """関数の中の文を順に出す。chain は外側からの（文の並び, 位置）の列（入れ子の def は見ない）。"""
    for i, st in enumerate(body):
        here = chain + ((body, i),)
        yield st, here
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in ("body", "orelse", "finalbody"):
            sub = getattr(st, field, None)
            if isinstance(sub, list) and sub and isinstance(sub[0], ast.stmt):
                yield from _walk_stmts(sub, here)
        for h in getattr(st, "handlers", None) or []:
            yield from _walk_stmts(h.body, here)


def _anc(ch, j):
    return ch[j][0][ch[j][1]]


def _protected(ch, catches) -> bool:
    """もう try の中にあり、同じ種類の例外を受ける except がある。"""
    for j in range(len(ch) - 1):
        a = _anc(ch, j)
        if isinstance(a, ast.Try) and ch[j + 1][0] is a.body and any(
                h.type is None or any((e.attr if isinstance(e, ast.Attribute) else getattr(e, "id", "")) in catches
                                      for e in (h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]))
                for h in a.handlers):
            return True
    return False


def _in_orelse(ch) -> bool:
    return len(ch) >= 2 and isinstance(_anc(ch, -2), ast.If) and ch[-1][0] is _anc(ch, -2).orelse


def _side(st) -> bool:
    """書く・変える文（守りはこれより前に置く）。"""
    if isinstance(st, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
        if any(isinstance(t, (ast.Subscript, ast.Attribute)) for t in (st.targets if isinstance(st, ast.Assign) else [st.target])):
            return True
    return isinstance(st, ast.Delete) or any(k in ("write", "mutate") for k, _, _ in _calls_in(st))


def _str_text(v) -> str:
    if isinstance(v, ast.Constant) and isinstance(v.value, str):
        return v.value
    if isinstance(v, ast.JoinedStr):
        return "".join(x.value if isinstance(x, ast.Constant) else "{}" for x in v.values)
    return ""


def _is_msg_guard(st) -> bool:
    """if 〜: return "文" の守り。"""
    return (isinstance(st, ast.If) and not st.orelse and len(st.body) == 1 and isinstance(st.body[0], ast.Return)
            and bool(_str_text(st.body[0].value)))


def _common_range(chains):
    """的の文どうしが同じ並びに入る一番深い所と、その中の最初・最後の位置。"""
    d = 0
    while (all(len(c) > d + 1 for c in chains) and len({c[d][1] for c in chains}) == 1
           and len({id(c[d + 1][0]) for c in chains}) == 1):
        d += 1
    idxs = [c[d][1] for c in chains]
    return chains[0][d][0], min(idxs), max(idxs)


def _rep(lines, text, s, e, mid):
    """s〜e 行目を mid（行の並び）に替える置換。old が 1 か所に決まるまで上（尽きたら下）の行を足す。"""
    a, b = s, e
    while True:
        old = "\n".join(lines[a - 1:b])
        if old.strip() and text.count(old) == 1:
            return {"old": old, "new": "\n".join(lines[a - 1:s - 1] + mid + lines[e:b])}
        if a > 1:
            a -= 1
        elif b < len(lines):
            b += 1
        else:
            raise ValueError("置き換えの場所が 1 か所に決まらない")


def _msg_expr(say: str, names) -> str:
    ph = re.findall(r"\{([^{}]*)\}", say)
    return ("f" + _q(say)) if ph and all(p.strip() in names for p in ph) else _q(say)


def _wrap_try(idiom, stmts, lines, text, msg):
    """書く・読む・解く文を try で包み、失敗したら文を返す（もう守られていれば None）。"""
    exc, catches = _CATCH[idiom]
    chains, patch = [], set()
    for st, ch in stmts:
        hit = [(k, t, c) for k, t, c in _calls_in(st) if k in _KINDS[idiom]]
        if not hit or _protected(ch, catches):
            continue
        chains.append(ch)
        for _, t, c in hit:
            patch.add(t)
            if idiom == "broken" and isinstance(c.func, ast.Attribute) and isinstance(c.func.value, ast.Name):
                exc = f"{c.func.value.id}.JSONDecodeError"
    if not chains:
        return None, []
    blk, i0, i1 = _common_range(chains)
    s, e, ind = blk[i0].lineno, blk[i1].end_lineno, " " * blk[i0].col_offset
    mid = ([ind + "try:"] + [("    " + ln) if ln.strip() else ln for ln in lines[s - 1:e]]
           + [ind + f"except {exc}:", ind + f"    return {msg}"])
    return _rep(lines, text, s, e, mid), sorted(x for x in patch if x)


def _extend_if(lines, text, st, tail):
    """if の条件の後ろに tail（" or …"）を足す置換。"""
    t = st.test
    seg = ast.get_source_segment(text, t)
    new_t = (f"({seg})" if isinstance(t, (ast.IfExp, ast.Lambda, ast.NamedExpr)) else seg) + tail
    s, e = st.lineno, t.end_lineno
    blk = "\n".join(lines[s - 1:e])
    o0 = sum(len(x) + 1 for x in lines[s - 1:t.lineno - 1]) + _ch(lines[t.lineno - 1], t.col_offset)
    o1 = sum(len(x) + 1 for x in lines[s - 1:t.end_lineno - 1]) + _ch(lines[t.end_lineno - 1], t.end_col_offset)
    return _rep(lines, text, s, e, (blk[:o0] + new_t + blk[o1:]).split("\n"))


# 形の型: 関数がデータをどう読んでいるか（.get・[]・for・.items）から、形を確かめる式を道具が組む（2026-12-10）。
# 穴の条件を AI に考えさせると直しを一から組むのと同じだけ考える（max で 217 秒）ので、条件まで道具が決める。
_DICT_M = {"get", "setdefault", "items", "keys", "values", "update", "pop", "popitem"}
_LIST_M = {"append", "extend", "insert", "sort", "index", "count"}


_LOAD_RE = re.compile(r"(?:^|_)loads?(?:_|$)", re.I)


def _data_var(stmts):
    """形を確かめる相手（解いた値か、load の付く関数で読んだ値）と、確かめを置く文（try の中なら try）。"""
    for st, ch in stmts:
        if not (isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name)):
            continue
        if any(isinstance(c, ast.Call) and (_call_kind(c)[0] == "parse"
                                            or _LOAD_RE.search(str(getattr(c.func, "id", "") or getattr(c.func, "attr", ""))))
               for c in ast.walk(st.value)):
            up = _anc(ch, -2) if len(ch) >= 2 else None
            return st.targets[0].id, (up if isinstance(up, ast.Try) and ch[-1][0] is up.body else st)
    return None, None


def _int_index(s) -> bool:
    if isinstance(s, ast.UnaryOp) and isinstance(s.op, ast.USub):
        s = s.operand
    return isinstance(s, ast.Constant) and isinstance(s.value, int)


def _shape_tree(fn, var):
    """var の読み方から形の木（道筋 → "dict" / "list"）と、.get の既定の値と、要素に関数が付けた名前を集める。
    道筋の一歩は ("key", 名)・("keys", 名の並び＝定数を回す変数)・("any",)＝どの値も・("item",)＝一覧の要素。
    同じ所を辞書とも一覧とも読んでいれば ValueError（道具が形を決め切れない）。"""
    consts = {}

    def addc(name, vals):
        old = consts.get(name, ())
        consts[name] = old + tuple(v for v in vals if v not in old)

    for n in ast.walk(fn):
        if isinstance(n, (ast.For, ast.comprehension)) and isinstance(n.iter, (ast.Tuple, ast.List)) and n.iter.elts:
            els = n.iter.elts
            if isinstance(n.target, ast.Name) and all(isinstance(x, ast.Constant) for x in els):
                addc(n.target.id, [x.value for x in els])
            elif isinstance(n.target, ast.Tuple) and all(isinstance(x, ast.Tuple) for x in els):
                for i, t in enumerate(n.target.elts):
                    col = [x.elts[i] for x in els if len(x.elts) > i]
                    if isinstance(t, ast.Name) and len(col) == len(els) and all(isinstance(c, ast.Constant) for c in col):
                        addc(t.id, [c.value for c in col])
    alias, kinds, defaults, iterated, clash = {var: ()}, {}, {}, set(), set()

    def mark(p, k):
        if kinds.setdefault(p, k) != k:
            clash.add(p)

    def step(k):
        if isinstance(k, ast.Constant) and isinstance(k.value, str):
            return ("key", k.value)
        vals = consts.get(getattr(k, "id", None))
        return ("keys", vals) if vals and all(isinstance(x, str) for x in vals) else ("any",)

    def path(e):
        if isinstance(e, ast.Name):
            return alias.get(e.id)
        if isinstance(e, ast.BoolOp) and isinstance(e.op, ast.Or):
            return path(e.values[0])
        if isinstance(e, ast.Subscript):
            p = path(e.value)
            if p is None or isinstance(e.slice, ast.Slice):
                return None
            if _int_index(e.slice):
                mark(p, "list")
                return p + (("item",),)
            mark(p, "dict")
            return p + (step(e.slice),)
        if isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute):
            p, a = path(e.func.value), e.func.attr
            if p is None:
                return None
            if a in _LIST_M or (a == "pop" and not e.args):
                mark(p, "list")
            elif a in _DICT_M:
                mark(p, "dict")
                if a in ("get", "setdefault", "pop") and e.args:
                    c = p + (step(e.args[0]),)
                    d = e.args[1] if len(e.args) > 1 else None
                    if isinstance(d, (ast.Dict, ast.List)):
                        mark(c, "dict" if isinstance(d, ast.Dict) else "list")
                        defaults.setdefault(c, "{}" if isinstance(d, ast.Dict) else "[]")
                    return c
        return None

    def bind(target, it):
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) and it.func.attr in ("items", "values", "keys"):
            p = path(it.func.value)
            if p is not None:
                mark(p, "dict")
                v = target if it.func.attr == "values" else (
                    target.elts[1] if it.func.attr == "items" and isinstance(target, ast.Tuple) and len(target.elts) == 2 else None)
                if isinstance(v, ast.Name):
                    alias[v.id] = p + (("any",),)
            return
        p = path(it)
        if p is not None:
            iterated.add(p)
            if isinstance(target, ast.Name):
                alias[target.id] = p + (("item",),)

    for _ in range(3):
        for n in ast.walk(fn):
            if isinstance(n, (ast.Call, ast.Subscript)):
                path(n)
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) and n.targets[0].id != var:
                p = path(n.value)
                if p is not None:
                    alias[n.targets[0].id] = p
            elif isinstance(n, (ast.For, ast.comprehension)):
                bind(n.target, n.iter)
    if clash:
        raise ValueError("同じ所を辞書とも一覧とも読んでいる")
    for p in iterated:
        kinds.setdefault(p, "list")
    for q in list(kinds):  # 辞書を回した（鍵を回した）のを一覧と取り違えた道筋は捨てる
        if any(s == ("item",) and kinds.get(q[:i]) == "dict" for i, s in enumerate(q)):
            kinds.pop(q, None)
            defaults.pop(q, None)
    names = {}
    for nm, p in alias.items():
        if p and p[-1][0] in ("item", "any") and nm not in (var, "dict", "list", "isinstance", "all"):
            names.setdefault(p, nm)
    return kinds, defaults, names


def _all_expr(inner, v, src):
    """一覧（や値）の中身を all(...) で確かめる式。長ければ 1 行 1 つに割る（続きの行は相対の字下げ）。"""
    one = f"all({' and '.join(inner)} for {v} in {src})"
    if len(one) <= 80 and "\n" not in one:
        return one
    body = "\n    and ".join(x.replace("\n", "\n    ") for x in inner)
    return f"all(\n    {body}\n    for {v} in {src})"


def _shape_parts(var, kinds, defaults, names=None):
    """形の木から、根から順に and で並べる確かめの式 [(道筋, 式), ...]（外側が先・一覧や値の中身は all(...)）。
    中身を回す名前は関数が同じ所に付けた名前（g・h など）を使い、無ければ _v1…。"""
    names = names or {}
    taken = set(names.values()) | {var}
    n = [0]

    def name_for(c):
        if c in names:
            return names[c]
        while True:
            n[0] += 1
            if f"_v{n[0]}" not in taken:
                return f"_v{n[0]}"

    def kids(p):
        return sorted({q[len(p)] for q in kinds if len(q) > len(p) and q[:len(p)] == p}, key=repr)

    def parts(e, p):
        out = [(p, f"isinstance({e}, {kinds[p]})")] if kinds.get(p) in ("dict", "list") else []
        for s in kids(p):
            c = p + (s,)
            if s[0] in ("key", "keys"):
                d = defaults.get(c) or {"dict": "{}", "list": "[]"}.get(kinds.get(c), "None")
                for k in ((s[1],) if s[0] == "key" else s[1]):
                    out += parts(f"{e}.get({_q(k)}, {d})", c)
            else:
                v = name_for(c)
                inner = [x for _, x in parts(v, c)]
                if inner:
                    out.append((c, _all_expr(inner, v, f"{e}.values()" if s[0] == "any" else e)))
        return out

    return parts(var, ())


def _bad_doc(p, kinds):
    """道筋 p の所だけ形を崩し、外側は正しい形の値（試験で書く JSON の元）。"""
    leaf = ([] if kinds.get(p) == "dict" else {}) if not p else "x"
    for s in reversed(p):
        leaf = [leaf] if s[0] == "item" else {(s[1] if s[0] == "key" else s[1][0] if s[0] == "keys" else "x"): leaf}
    return leaf


def _shape_guard(fn, stmts, lines, text, msg, lit):
    """読み方から組んだ形の確かめを、同じ文を返す守りの条件に足すか、読んだ直後に置く。
    返すのは (置換, 試験で書く崩れた JSON)。足す所が無ければ None。"""
    var, at = _data_var(stmts)
    if var is None:
        return None
    kinds, defaults, names = _shape_tree(fn, var)
    seen = set()
    parts = [(p, x) for p, x in _shape_parts(var, kinds, defaults, names) if not (x in seen or seen.add(x))]

    def sq(s):
        return re.sub(r"\s+", "", s or "")

    have = sq(ast.get_source_segment(text, fn))
    fresh = [(p, x) for p, x in parts if sq(x) not in have]
    if not fresh:
        return None
    # 試験は新しく確かめる所のいちばん奥だけを崩す（外側は正しい形なので、奥の確かめまで通ることも試せる）
    deep = max((q for q in kinds if any(q[:len(p)] == p for p, _ in fresh)), key=len, default=fresh[0][0])
    bad = json.dumps(_bad_doc(deep, kinds), ensure_ascii=False)
    guard = next((st for st, _ in stmts if _is_msg_guard(st) and lit in _str_text(st.body[0].value)
                  and st.lineno > at.end_lineno), None)
    use = [x for _, x in parts if guard is None or sq(x) not in sq(ast.get_source_segment(text, guard.test))]
    if sum(map(len, use)) > 1500:
        raise ValueError("形の式が長すぎる")
    anchor = guard if guard is not None else at
    cont = "\n" + " " * (anchor.col_offset + 8)
    body = (cont + "and ").join(x.replace("\n", cont) for x in use)
    one = len(use) == 1 and "\n" not in body
    if guard is not None:
        return _extend_if(lines, text, guard, (" or not " + body) if one else (
            " or not (" + (cont if len(body) > 60 else "") + body + ")")), bad
    ind, n = " " * at.col_offset, at.end_lineno
    head = f"if not {body}:" if one else f"if not ({body}):"
    return _rep(lines, text, n, n, [lines[n - 1]] + (ind + head).split("\n") + [ind + f"    return {msg}"]), bad


def _missing_guard(fn, stmts, lines, text, msg):
    """最初に読む所の前に、無ければ文を返す守りを置く。もう確かめていれば None。"""
    if re.search(r"\.exists\(|\.is_file\(|path\.isfile\(", ast.get_source_segment(text, fn) or ""):
        return None
    for st, _ in stmts:
        for k, _, c in _calls_in(st):
            if k != "read":
                continue
            if isinstance(c.func, ast.Attribute):
                check = f"{ast.get_source_segment(text, c.func.value)}.exists()"
            elif c.args and re.search(r"^from pathlib import .*\bPath\b", text, re.M):
                check = f"Path({ast.get_source_segment(text, c.args[0])}).exists()"
            else:
                return None
            ind = " " * st.col_offset
            return _rep(lines, text, st.lineno, st.lineno, [ind + f"if not {check}:", ind + f"    return {msg}", lines[st.lineno - 1]])
    return None


def _hole_guard(fn, stmts, lines, text, msg, lit, rel):
    """条件を道具が決め切れない守り。同じ文を返す守りがあればその条件に or で足し、無ければ書く・変える前に置く。"""
    cond = HOLES["cond"]
    for st, _ in stmts:
        if _is_msg_guard(st) and lit in _str_text(st.body[0].value):
            return (_extend_if(lines, text, st, f" or ({cond})"),
                    f"{rel} の L{st.lineno} の if（同じ文を返す守り）の条件の後ろに `or (式)` で足す式")
    sides = [st.lineno for st, _ in stmts if _side(st)]
    guards = [st for st, ch in stmts if _is_msg_guard(st) and not _in_orelse(ch) and (not sides or st.end_lineno < min(sides))]
    if guards:
        g = max(guards, key=lambda x: x.end_lineno)
        ind, n = " " * g.col_offset, g.end_lineno
        return (_rep(lines, text, n, n, [lines[n - 1], ind + f"if {cond}:", ind + f"    return {msg}"]),
                f"{rel} の L{n} の後（書く・変える前の守りの並び）に入る `if 式:` の式")
    body = fn.body[1:] if ast.get_docstring(fn) is not None and len(fn.body) > 1 else fn.body
    at = next((st for st in body if any(_side(x) for x, _ in _walk_stmts([st]))), body[-1])
    ind, n = " " * at.col_offset, at.lineno
    return (_rep(lines, text, n, n, [ind + f"if {cond}:", ind + f"    return {msg}", lines[n - 1]]),
            f"{rel} の L{n} の前（書く・変える前）に入る `if 式:` の式")


def _empty_guard(fn, stmts, lines, text, msg, lit, rel, sit):
    """「〜が空のとき」の〜を引数 1 つに当て、`not 引数` の守りを置く。返すのは (置換, (呼び方の位置, 名前, 空の値))。当たらなければ None。"""
    m = _EMPTY_RE.search(sit)
    if not m:
        return None
    w = re.split(r"の", m.group("w"))[-1]
    cands = {w, w.lower()} | set(_WORDS.get(w, ()))
    args = fn.args.posonlyargs + fn.args.args
    off = 1 if args and args[0].arg in ("self", "cls") else 0
    hits = [(i - off, a) for i, a in enumerate(args) if i >= off and any(a.arg == c or a.arg.endswith("_" + c) for c in cands)]
    if len(hits) != 1:
        return None
    i, a = hits[0]
    ann = ast.get_source_segment(text, a.annotation) if a.annotation is not None else ""
    if "None" in m.group(0):
        cond, empty = f"{a.arg} is None", "None"
    else:
        cond = f"not {a.arg}"
        empty = "[]" if re.search(r"list|List|Sequence|tuple", ann or "") else "{}" if re.search(r"dict|Dict|Mapping", ann or "") else '""'
    for st, _ in stmts:  # 同じ文を返す守りがあればその条件に足す（もう同じ式があれば下書きを作らない）
        if _is_msg_guard(st) and lit in _str_text(st.body[0].value):
            if re.sub(r"\s+", "", cond) in re.sub(r"\s+", "", ast.get_source_segment(text, st.test) or ""):
                raise ValueError("もう同じ守りがある")
            return _extend_if(lines, text, st, f" or {cond}"), (i, a.arg, empty)
    # 引数を初めて使う文の前に置く（例外を投げる呼び出しより先に返す）
    body = fn.body[1:] if ast.get_docstring(fn) is not None and len(fn.body) > 1 else fn.body
    at = next((st for st in body if any(isinstance(x, ast.Name) and x.id == a.arg for x in ast.walk(st))), body[-1])
    ind, n = " " * at.col_offset, at.lineno
    return _rep(lines, text, n, n, [ind + f"if {cond}:", ind + f"    return {msg}", lines[n - 1]]), (i, a.arg, empty)


def _calls_name(c, name) -> bool:
    return (isinstance(c.func, ast.Attribute) and c.func.attr == name) or (isinstance(c.func, ast.Name) and c.func.id == name)


def _pick_sample(root, rel, name):
    """見本の試験: 的を素直に呼ぶ 1 本（同じ名の試験ファイル・前置きで JSON を書く・キーワード無しの呼び方・短い物を先に）。"""
    best, want, stem = None, "test_" + rel, Path(rel).stem
    for tp in sorted(root.glob("test_*.py"), key=lambda p: p.name != want):
        try:
            ttext = tp.read_text(encoding="utf-8-sig")
            tree = ast.parse(ttext) if name in ttext else None
        except (OSError, SyntaxError):
            continue
        # 的を呼ぶと言えるのは「モジュール.名前(…)」か「from モジュール import 名前」の名前(…)だけ（同じ名の別のメソッドを拾わない）
        mods = {(al.asname or al.name) for n in (tree.body if tree else []) if isinstance(n, ast.Import)
                for al in n.names if al.name == stem}
        bare = any(isinstance(n, ast.ImportFrom) and n.module == stem and any(al.name == name and not al.asname for al in n.names)
                   for n in (tree.body if tree else []))

        def mine(c, mods=mods, bare=bare):
            f = c.func
            if isinstance(f, ast.Name):
                return f.id == name and bare
            return isinstance(f, ast.Attribute) and f.attr == name and isinstance(f.value, ast.Name) and f.value.id in mods
        for t in (tree.body if tree else []):
            if not (isinstance(t, ast.FunctionDef) and t.name.startswith("test_")):
                continue
            body = t.body[1:] if ast.get_docstring(t) is not None else t.body
            for k, st in enumerate(body):
                call = next((c for c in ast.walk(st) if isinstance(c, ast.Call) and mine(c)), None)
                if call is None:
                    continue
                if isinstance(st, (ast.Expr, ast.Assign, ast.AnnAssign, ast.Assert)):
                    setup = body[:k]
                    ssrc = "\n".join(ttext.splitlines()[setup[0].lineno - 1:setup[-1].end_lineno]) if setup else ""
                    # 何かを止めて失敗させる試験（monkeypatch・chmod）は素直な見本にならない
                    score = (tp.name == want, not re.search(r"monkeypatch|chmod|_boom", ssrc),
                             2 if ".write_text(json.dumps(" in ssrc else int(".write_text(" in ssrc),
                             not call.keywords, t.lineno - t.end_lineno)
                    if best is None or score > best[0]:
                        best = (score, tp, ttext, t, setup, ssrc, call)
                break
    return best


def _kwargs(hint: str):
    src = f"f({hint})"
    try:
        return [ast.get_source_segment(src, k) for k in ast.parse(src, mode="eval").body.keywords if k.arg]
    except SyntaxError:
        return []


def _test_draft(root, rel, name, idiom, patch, lit, hint, holes, bad):
    """見本の試験の前置きと呼び方を写し、状況だけ作り替えた試験を試験ファイルの末尾に足す置換。"""
    best = _pick_sample(root, rel, name)
    if best is None:
        raise ValueError("試験の見本が無い")
    _, tp, ttext, tfn, setup, ssrc, call = best
    call_src = ast.get_source_segment(ttext, call)
    if idiom == "empty":  # 見本の呼び方の、空にする引数だけを空の値に替える
        i, pname, empty = patch

        def seg(n):
            return ast.get_source_segment(ttext, n)
        pos = [seg(x) for x in call.args]
        kws = [f"{k.arg}={empty if k.arg == pname else seg(k.value)}" if k.arg else f"**{seg(k.value)}" for k in call.keywords]
        if pname not in {k.arg for k in call.keywords}:
            if len(pos) <= i or any(isinstance(x, ast.Starred) for x in call.args[:i + 1]):
                raise ValueError("見本の呼び方に空にする引数が無い")
            pos[i] = empty
        call_src = f"{seg(call.func)}({', '.join(pos + kws)})"
    add = [kw for kw in _kwargs(hint) if kw.split("=")[0].strip() not in {k.arg for k in call.keywords}]
    if add:
        call_src = call_src[:-1].rstrip() + (", " if call.args or call.keywords else "") + ", ".join(add) + ")"
    fixtures = [a.arg for a in tfn.args.args]
    extra = []
    if idiom in ("write", "read"):
        extra = ["", "    def _boom(*a, **k):", f"        raise OSError({_q('書けない' if idiom == 'write' else '読めない')})"]
        extra += [f"    monkeypatch.setattr({_q(Path(rel).stem + '.open')}, _boom, raising=False)" if t == "open"
                  else f"    monkeypatch.setattr({_q(t)}, _boom)" for t in patch]
        if "monkeypatch" not in fixtures:
            fixtures.append("monkeypatch")
    elif idiom == "empty":
        extra = []
    elif idiom in ("broken", "shape", "missing"):
        ys = [ast.get_source_segment(ttext, c.func.value) for st in setup for c in ast.walk(st)
              if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "write_text"]
        if ys and idiom == "missing":
            extra = [f"    {ys[-1]}.unlink()"]
        elif ys and idiom == "shape" and "json.dumps(" in ssrc:  # 見本が json.dumps で書くなら崩れた形も同じ書き方で
            extra = [f"    {ys[-1]}.write_text(json.dumps({bad}), encoding=\"utf-8\")"]
        elif ys:
            extra = [f"    {ys[-1]}.write_text({_q(bad)}, encoding=\"utf-8\")"]
        else:
            extra, holes["setup"] = ["    " + HOLES["setup"]], None
    else:
        extra = ["    " + HOLES["setup"]]
        holes["setup"], holes["call"], call_src = "", call_src, HOLES["call"]
    used = set(re.findall(r"^def (test_\w+)", ttext, re.M))
    tname = base = f"test_{name}_{_SLUG[idiom]}"
    n = 2
    while tname in used:
        tname, n = f"{base}_{n}", n + 1
    body = ([f"def {tname}({', '.join(fixtures)}):"] + [("    " + ln) if ln.strip() else "" for ln in textwrap.dedent(ssrc).splitlines()]
            + extra + [f"    out = {call_src}", f"    assert {_q(lit)} in out"])
    tlines = ttext.splitlines()
    last = max(i for i, ln in enumerate(tlines, 1) if ln.strip())
    return {"path": tp.name, "replacements": [_rep(tlines, ttext, last, last, [tlines[last - 1], "", ""] + body)]}, tname, tfn.name


def _strs(node):
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _check_draft(root, edits, name):
    """下書きを写しに当てて構文を確かめる（穴は仮の値で）。字下げで文字列の中身が変わる下書きは捨てる。"""
    from collections import Counter
    for e in edits:
        old = (root / e["path"]).read_text(encoding="utf-8-sig")
        t = old
        for r in e["replacements"]:
            if t.count(r["old"]) != 1:
                raise ValueError(f"置き換えの場所が 1 か所に決まらない: {e['path']}")
            t = t.replace(r["old"], r["new"])
        t = re.sub(r"(?m)^([ \t]*)" + re.escape(HOLES["setup"]) + r"[ \t]*$", r"\1pass", t)
        t = t.replace(HOLES["cond"], "True").replace(HOLES["call"], "None")
        ast.parse(t)  # 構文が壊れる下書きは SyntaxError で捨てる
        if not Path(e["path"]).name.startswith("test_"):
            f0, f1 = _defs(old).get(name), _defs(t).get(name)
            if f0 is None or f1 is None or Counter(_strs(f0)) - Counter(_strs(f1)):
                raise ValueError("字下げで文字列の中身が変わる")


def _situation(prompt, m, name):
    """頼みの「〜とき」の所（覚える鍵と型の当て先）と、関数名の後ろのかっこの引数（試験の呼び方に足す）。"""
    pre = prompt[:m.start()]
    i = pre.rfind(name)
    seg = pre[i + len(name):] if i >= 0 else re.split(r"[。\n]", pre)[-1]
    hint = ""
    mh = re.match(r"\s*[(（]([^)）]*)[)）]", seg)
    if mh:
        hint = mh.group(1).strip() if "=" in mh.group(1) else ""
        seg = seg[mh.end():]
    seg = re.sub(r"^\s*(?:の中で|で|は|が|に|を)?[、,\s]*", "", seg)
    mm = re.search(r"とき|場合|なら|ければ|れば|たら", seg)
    return (seg[:mm.start()] if mm else seg).strip(" 、,"), hint


def _title(prompt, m, name, rel) -> str:
    # 「」の中の「。」では切らない（返す文が「〜。」のとき、題が「と返」で切れていた・2026-12-10）
    sent = next((x for x in re.split(r"[。\n](?![^「\n]*」)", prompt) if m.group("say") in x), m.group(0))
    i = sent.find(name)
    rest = sent[i + len(name):] if i >= 0 else sent
    rest = re.sub(r"^\s*(?:[(（][^)）]*[)）])?\s*(?:の中で|で|は|が|に|を)?[、,\s]*", "", rest)
    rest = re.sub(r"\s*ように(?:して|する)?(?:ください|下さい)?\s*$", "", rest).strip()
    return f"{Path(rel).stem} {name}: {rest}"


def _coauthor(root) -> str:
    """直近の commit の Co-Authored-By の行（道具はどの AI かを知らないので、前の commit から写す）。"""
    try:
        r = subprocess.run(["git", "-C", str(root), "log", "-5", "--format=%b"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=3,
                           creationflags=0x08000000 if os.name == "nt" else 0)
        return next((ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip().lower().startswith("co-authored-by:")), "")
    except Exception:
        return ""


def _load(p: Path) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, ValueError):
        d = {}
    return d if isinstance(d, dict) else {}


def _diff(edits, limit: int = 1800) -> str:
    out = []
    for e in edits:
        for r in e["replacements"]:
            out.append(f"{e['path']}:")
            out += [ln for ln in list(difflib.unified_diff(r["old"].split("\n"), r["new"].split("\n"), lineterm="", n=1))[2:]
                    if not ln.startswith("@@")]
    s = "\n".join(out)
    return s if len(s) <= limit else s[:limit] + "\n…"


def _miss(root, where: str, reason: str, prompt: str) -> None:
    """型に合わなかった頼みを .py_fix_misses.tsv に残す（型を育てる元・手元だけ）。"""
    try:
        one = re.sub(r"\s+", " ", prompt)[:200]
        with open(root / ".py_fix_misses.tsv", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{where}\t{reason}\t{one}\n")
    except Exception:
        pass


def _fill(edits, holes, fill):
    """穴の印を埋めた edits と、埋まらない穴の名前の並び。"""
    vals, missing = {}, []
    for k, default in holes.items():
        v = fill.get(k)
        if v is None or not str(v).strip():
            if default is None:
                missing.append(k)
                continue
            v = default
        vals[k] = str(v)
    if missing:
        return None, missing
    if "cond" in vals:
        vals["cond"] = re.sub(r"^\s*if\s+", "", vals["cond"].strip()).rstrip(":").strip()

    def _setup(mm):
        src = textwrap.dedent(vals["setup"]).strip("\n")
        return "".join(mm.group(1) + ln + "\n" if ln.strip() else "\n" for ln in src.splitlines()) if src.strip() else ""

    out = []
    for e in edits:
        reps = []
        for r in e["replacements"]:
            new = r["new"]
            if "cond" in vals:
                new = new.replace(HOLES["cond"], vals["cond"])
            if "call" in vals:
                new = new.replace(HOLES["call"], vals["call"].strip())
            if "setup" in vals:
                new = re.sub(r"(?m)^([ \t]*)" + re.escape(HOLES["setup"]) + r"[ \t]*(?:\n|$)", _setup, new)
            reps.append({"old": r["old"], "new": new})
        out.append({"path": e["path"], "replacements": reps})
    return out, []


def _draft(prompt, picked, root):
    """頼みから下書きを作って .py_drafts.json に置き、(差し込む文, "full" か "hole") を返す。型に合わなければ ValueError。"""
    m = FIX_RE.search(prompt)
    if _ASK_RE.search(prompt):
        raise ValueError("問いの頼み")
    # 的は返す文と同じ文の中で、「」の前にいちばん近く出た関数（前置きや背景に出た名前に引っ張られない・2026-12-10）
    head = prompt[:m.start()]
    sent = head[max(head.rfind("。"), head.rfind("\n")) + 1:]
    at = [(max((x.start() for x in re.finditer(rf"(?<![\w.]){re.escape(p[2].name)}(?!\w)", sent)), default=-1), p) for p in picked]
    pos, best = max(at, key=lambda x: x[0])
    if pos < 0:
        raise ValueError("返す文の文に的の関数が無い")
    rel, name = best[0], best[2].name
    text = (root / rel).read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    fn = _defs(text).get(name)
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        raise ValueError("的が関数ではない")
    rets = [n.value for n in ast.walk(fn) if isinstance(n, ast.Return) and n.value is not None]
    if (any(isinstance(v, (ast.Dict, ast.List, ast.Set, ast.Tuple)) for v in rets)
            and not any(isinstance(v, (ast.JoinedStr, ast.BinOp)) or (isinstance(v, ast.Constant) and isinstance(v.value, str))
                        for v in rets)):
        raise ValueError("文を返す関数ではない")
    say = m.group("say").strip()
    lit = say.split("{")[0].rstrip(" :：") or say
    sit, hint = _situation(prompt, m, name)
    idiom = next((k for k, rx in _IDIOMS if rx.search(sit)), "hole")
    names = {a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs}
    names |= {n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    msg = _msg_expr(say, names)
    stmts = list(_walk_stmts(fn.body))
    bad = "{" if idiom == "broken" else "[]"  # 試験で書く崩れた中身（形の型は道具が組んだ式に当たる物に替える）
    code, patch, where, holes = None, [], "", {}
    if idiom in _CATCH:
        code, patch = _wrap_try(idiom, stmts, lines, text, msg)
        if code is None:
            raise ValueError("書く・読む所が無いか、もう守りがある")
    elif idiom == "shape":
        got = _shape_guard(fn, stmts, lines, text, msg, lit)
        if got:
            code, bad = got
    elif idiom == "missing":
        code = _missing_guard(fn, stmts, lines, text, msg)
    elif idiom == "empty":
        got = _empty_guard(fn, stmts, lines, text, msg, lit, rel, sit)
        if got:
            code, patch = got
    if code is None:
        idiom = "hole"
        code, where = _hole_guard(fn, stmts, lines, text, msg, lit, rel)
        holes["cond"] = None
    edits = [{"path": rel, "replacements": [code]}]
    test_name = sample = ""
    if re.search(r"試験|テスト|test", prompt, re.I):
        t_edit, test_name, sample = _test_draft(root, rel, name, idiom, patch, lit, hint, holes, bad)
        edits.append(t_edit)
    _check_draft(root, edits, name)
    norm = re.sub(r"[\s、。,.・()（）「」]", "", sit)
    key = f"{rel}|{name}|{norm}"
    learned = ""
    if holes:
        got = _load(root / ".py_kata.json").get(key) or {}
        filled, missing = _fill(edits, holes, got.get("fill") or {}) if got else (None, ["?"])
        if filled and not missing:
            edits, holes, learned = filled, {}, "（前に埋めた穴を当てました）"
    title = _title(prompt, m, name, rel)
    co = _coauthor(root)
    push = not _NO_PUSH_RE.search(prompt)
    did = "d" + os.urandom(2).hex()
    store = _load(root / ".py_drafts.json")
    store[did] = {"ts": time.time(), "edits": edits, "holes": holes, "title": title + (f"\n\n{co}" if co else ""),
                  "publish": push, "key": key, "test_name": test_name}
    (root / ".py_drafts.json").write_text(
        json.dumps(dict(sorted(store.items(), key=lambda kv: kv[1].get("ts", 0))[-5:]), ensure_ascii=False), encoding="utf-8")
    tail = ("道具が書く→当たる試験→" + ("通れば push まで進め" if push else "通れば止め（push はしない）")
            + "、落ちたら書いた物を戻して知らせます。返事の [報告の1行] をそのまま写して終える（読み直し・確かめには行かない）。\n")
    if not holes:
        return (f"[先撃ち] 道具が直しの下書きを作りました{learned}（直す所・{'試験・' if test_name else ''}題まで。構文は確かめ済み）。\n"
                f"考えずに、次の 1 手だけを撃つ: py_fix_batch(draft=\"{did}\")\n{tail}"
                f"--- 下書き（読むだけ）\n{_diff(edits)}\n題: {title}\n"), "full"
    notes = []
    if "cond" in holes:
        notes.append(f"- cond: {where}（その場所で使える名前だけで書く。if も : も付けない）")
    if "setup" in holes:
        notes.append(f"- setup: 試験で状況を作る文（{test_name} の中で、{sample} から写した前置きの後・呼び出しの前に入る。"
                     + ("必ず埋める" if holes["setup"] is None else "要らなければ省く") + "）")
    if "call" in holes:
        notes.append(f"- call: 試験の呼び方（省けば {holes['call']}）")
    ex = ", ".join(f'"{k}": "…"' for k in holes)
    return (f"[組みかけ] 道具が直しの下書きを組みました（直す所・返す文・試験・題は決めてあります）。残りは穴（⟪…⟫）だけ。"
            f"穴を埋めて次の 1 手だけを撃つ:\npy_fix_batch(draft=\"{did}\", fill={{{ex}}})\n" + "\n".join(notes) + "\n"
            f"{tail}--- 下書き（⟪…⟫ が穴）\n{_diff(edits)}\n題: {title}\n"), "hole"


def take_draft(draft_id, fill=None, root: Path = ROOT):
    """py_fix_batch(draft=…) の入口: 下書きの穴を埋めて edits・題を返す。無い・穴が残るときは [NG] の文。"""
    d = _load(root / ".py_drafts.json").get(str(draft_id or "").strip())
    if not d:
        return f"[NG] 下書き {draft_id} がありません（頼みを撃ち直すと作り直します）。"
    if isinstance(fill, str):
        try:
            fill = json.loads(fill) if fill.strip() else {}
        except ValueError:
            fill = {"cond": fill}  # 式 1 本だけ渡されたら条件の穴とみなす
    fill = fill if isinstance(fill, dict) else {}
    holes = d.get("holes") or {}
    edits, missing = _fill(d["edits"], holes, fill)
    if missing:
        return ("[NG] 1 文字も書いていません（穴が残っています: " + "・".join(missing)
                + f"）。py_fix_batch(draft=\"{draft_id}\", fill={{" + ", ".join(f'"{k}": "…"' for k in missing) + "}) で埋めて撃ち直す。")
    return {"id": str(draft_id).strip(), "edits": edits, "title": d.get("title", ""), "publish": d.get("publish", True),
            "key": d.get("key", ""), "test_name": d.get("test_name", ""),
            "fill": {k: v for k, v in fill.items() if k in holes and str(v).strip()}}


def learn(key: str, fill: dict, root: Path = ROOT) -> None:
    """埋めた穴を言い回しごとに覚える（次の同じ頼みは道具が埋めて先撃ちにする）。"""
    p = root / ".py_kata.json"
    kata = _load(p)
    kata[key] = {"fill": fill, "ts": round(time.time())}
    p.write_text(json.dumps(kata, ensure_ascii=False, indent=1), encoding="utf-8")


def after_draft(d: dict, res: str, root: Path = ROOT, undo=None) -> str:
    """下書きを撃った後: 試験が落ちたら書いた物を戻して知らせる。通ったら埋めた穴を覚え、下書きを片付ける。"""
    res = str(res)
    if "[NG]" in res:
        wrote = not res.lstrip().startswith("[NG]")
        if wrote and undo is not None:
            try:
                undo()
                res += ("\n[下書きを戻しました] 当たる試験が落ちたので、下書きで書いた物を戻しました（push していません）。"
                        "直すなら py_inspect で読んでから py_fix_batch(edits=…, publish=題) を撃つ。")
            except Exception as e:
                res += f"\n[注] 下書きを戻せませんでした（{e}）。py_fix(undo=True) で戻す。"
        elif not wrote:
            res += "\n[注] 下書きが今のファイルに合いません（頼みを撃ち直すと作り直します）。"
        _miss(root, d.get("key", ""), "試験落ち" if wrote else "当てられず", d.get("title", ""))
        return res
    if d.get("fill") and d.get("key"):
        learn(d["key"], d["fill"], root)
    p = root / ".py_drafts.json"
    store = _load(p)
    if store.pop(d.get("id"), None) is not None:
        p.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    return res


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
