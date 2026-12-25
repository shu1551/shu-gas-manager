"""py の道具の「名前で直す」「呼び元を確かめる」部品（2026-12-10）。

Serena（oraios/serena。言語サーバーで関数を名前で指して直す MCP サーバー）に学んだ所を、
Python の ast だけで軽く（言語サーバーを立てずに）やる。

- 関数・クラスを名前で指して、丸ごと差し替える・後ろか前に足す・消す。
  直す前の文を写さなくてよく、名前は前の直しで行がずれても変わらない。
- 引数の形を変えたとき、呼び元がまだ合うかを書く前に確かめる（前は合っていて、新しい形で合わなくなる所だけ）。
- 消した・名前を変えた関数を、まだどこかが使っていれば知らせる。
- 直した関数の呼び元を、同じ名前の別物と分けて挙げる（どの関数の中かも添える）。
- ファイルの見取り図（クラス・関数と行の範囲。長ければ段々に縮める）。

呼び元探しは、名前が出てこないファイルは ast にせず、出てくるファイルも名前が出てくる最上位の文だけを読む
（文の区切りは初めて全部を読んだときに覚える）。from import・import * で取り込んだ名前は、取り込みの先までたどる。

GAS マネージャーと Excel マネージャーの py_fix・py_inspect が同じ物を使う（両方のリポに同じ中身で置く）。
"""
from __future__ import annotations

import ast
import bisect
import builtins
import difflib
import io
import re
import tokenize
from dataclasses import dataclass
from pathlib import Path

DEF_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)
_COMPOUND = tuple(t for t in (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try,
                              getattr(ast, "TryStar", None), getattr(ast, "Match", None)) if t is not None)
SYMBOL_KEYS = ("symbol", "after", "before")


class SymbolEditError(ValueError):
    """名前で直せなかった理由（そのまま返事に載せる）。"""


# ---------------------------------------------------------------- 読む（同じ本文は 1 度だけ）

_TREE_CACHE: dict = {}
# 覚えておく本文の文字数の上限（ast は本文のおよそ 44 倍。150 万字で 65MB ほど）。
# 重いファイル数本と、直すファイルの前後 2 版が収まり、続けて直しても読み直さない量
_TREE_CACHE_CHARS = 1_500_000


def parsed(text: str):
    """本文の ast。同じ本文は 1 度だけ読む（py_fix の確かめ・呼び元・見直しで使い回す）。壊れていれば SyntaxError を返す。"""
    key = (len(text), hash(text))
    hit = _TREE_CACHE.pop(key, None)
    if hit is None:
        try:
            hit = ast.parse(text)
        except SyntaxError as se:
            hit = se.with_traceback(None)
        except ValueError as ve:  # ヌル文字など
            hit = SyntaxError(str(ve))
    _TREE_CACHE[key] = hit  # 使った物を後ろへ（古い物から捨てる）
    total = sum(k[0] for k in _TREE_CACHE)
    while total > _TREE_CACHE_CHARS and len(_TREE_CACHE) > 1:
        oldest = next(iter(_TREE_CACHE))
        total -= oldest[0]
        del _TREE_CACHE[oldest]
    return hit


def tree_of(text: str):
    """本文の ast（壊れていれば None）。"""
    t = parsed(text)
    return None if isinstance(t, SyntaxError) else t


def _parse(text: str):
    t = parsed(text)
    if isinstance(t, SyntaxError):
        raise SymbolEditError(f"ファイルの構文が壊れていて名前で探せません（{t.lineno} 行目: {t.msg}）")
    return t


def _lines(text: str) -> list[str]:
    """行に分ける（改行は残す）。ast と同じく \\n・\\r\\n・\\r だけで分ける（splitlines は \\x0c なども行の切れ目にする）。"""
    return re.findall(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$", text)


# ---------------------------------------------------------------- 名前で探す

@dataclass
class Def:
    """名前の付いた def・class 1 つ。qual は「クラス.メソッド」「外の関数.中の関数」の形。"""

    qual: str
    node: ast.AST
    parent: str
    in_func: bool  # 関数の中の関数（外からは呼べない）

    @property
    def start(self) -> int:
        """飾り（@…）の行から数えた始まりの行。"""
        decs = getattr(self.node, "decorator_list", None) or []
        return min([d.lineno for d in decs] + [self.node.lineno])

    @property
    def end(self) -> int:
        return getattr(self.node, "end_lineno", None) or self.node.lineno

    @property
    def is_class(self) -> bool:
        return isinstance(self.node, ast.ClassDef)


def _scope_defs(node) -> list:
    """node のすぐ下の def・class（if・try・with・for の中も見る。関数の中身へは降りない）。"""
    out = []

    def walk(stmts):
        for s in stmts or []:
            if isinstance(s, DEF_TYPES):
                out.append(s)
            elif isinstance(s, _COMPOUND):
                for f in ("body", "orelse", "finalbody"):
                    walk(getattr(s, f, None))
                for h in getattr(s, "handlers", None) or []:
                    walk(h.body)
                for c in getattr(s, "cases", None) or []:
                    walk(c.body)

    walk(getattr(node, "body", None))
    return out


def all_defs(tree) -> list[Def]:
    """ファイルの def・class を全部（上から順に・入れ子も）。"""
    out: list[Def] = []

    def walk(scope, prefix, in_func):
        for n in _scope_defs(scope):
            q = f"{prefix}.{n.name}" if prefix else n.name
            out.append(Def(q, n, prefix, in_func))
            walk(n, q, in_func or isinstance(n, FUNC_TYPES))

    walk(tree, "", False)
    return out


def _norm_spec(spec) -> str:
    """"Cls.meth" "Cls/meth" "def meth" "meth()" "a.py:meth" のどれでも名前の形に直す。"""
    s = str(spec or "").strip()
    if ".py:" in s:
        s = s.rsplit(":", 1)[-1]
    s = re.sub(r"^(?:async\s+)?(?:def|class)\s+", "", s)
    s = s.split("(", 1)[0].strip().rstrip(":").strip()
    return s.replace("/", ".").strip(".")


def find_def(tree, spec: str) -> Def:
    """名前（"関数" "クラス.メソッド" "外.中"）で def・class を 1 つに決める。

    名前だけなら、モジュール直下に 1 つあればそれ。決まらなければ候補（行つき）か近い名前を並べて SymbolEditError。
    """
    want = _norm_spec(spec)
    if not want:
        raise SymbolEditError("名前が空です")
    defs = all_defs(tree)
    exact = [d for d in defs if d.qual == want]
    if len(exact) == 1:
        return exact[0]
    if exact:
        lines = "・".join(f"L{d.node.lineno}" for d in exact[:8])
        raise SymbolEditError(f"「{want}」が同じ名前で {len(exact)} 回定義されています（{lines}）。old/new で直してください")
    if "." in want:
        hits = [d for d in defs if d.qual.endswith("." + want)]
    else:
        hits = [d for d in defs if d.node.name == want]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        near = difflib.get_close_matches(want, [d.qual for d in defs], n=3, cutoff=0.6)
        hint = f"（近い名前: {'・'.join(near)}）" if near else ""
        raise SymbolEditError(f"「{want}」という関数・クラスがありません{hint}")
    cands = "・".join(f"{d.qual}（L{d.node.lineno}）" for d in hits[:8])
    raise SymbolEditError(f"「{want}」が {len(hits)} か所にあります: {cands}。この書き方で 1 つに決めてください")


def def_char_span(text: str, spec: str) -> tuple[int, int]:
    """名前の def・class が占める文字の範囲 [始め, 終わり)（飾りの行から、最後の行の改行まで）。"""
    d = find_def(_parse(text), spec)
    lines = _lines(text)
    return sum(map(len, lines[:d.start - 1])), sum(map(len, lines[:d.end]))


# ---------------------------------------------------------------- 名前で直す

def _indent_of(line: str) -> str:
    return line[: len(line) - len(line.lstrip(" \t"))]


def _body_lines(body) -> list[str]:
    ls = str(body if body is not None else "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while ls and not ls[0].strip():
        ls.pop(0)
    while ls and not ls[-1].strip():
        ls.pop()
    return ls


_FSTR_START = {getattr(tokenize, n) for n in ("FSTRING_START", "TSTRING_START") if hasattr(tokenize, n)}
_FSTR_END = {getattr(tokenize, n) for n in ("FSTRING_END", "TSTRING_END") if hasattr(tokenize, n)}


def _string_inner_lines(src: str) -> set[int]:
    """複数行の文字列の 2 行目から先の行番号（字下げを動かすと、文字列の中身が変わってしまう行）。"""
    inner: set = set()
    opened: list = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type in _FSTR_START:
                opened.append(tok.start[0])
            elif tok.type in _FSTR_END and opened:
                inner.update(range(opened.pop() + 1, tok.end[0] + 1))
            elif tok.type == tokenize.STRING and tok.end[0] > tok.start[0]:
                inner.update(range(tok.start[0] + 1, tok.end[0] + 1))
    except (tokenize.TokenError, SyntaxError):
        pass
    return inner


def _parse_body(blines: list[str]):
    """body を読む。戻り値は (ast, 字下げを動かさない行, 文字列の中の行)。

    複数行の文字列の 2 行目から先は字下げを動かさない（中身が変わるので）。関数・クラスの説明の文字列はコードと一緒に動かす。
    """
    base = _indent_of(blines[0])
    src = "\n".join(ln[len(base):] if ln.startswith(base) else ln for ln in blines) + "\n"
    try:
        mod = ast.parse(src)
    except SyntaxError as se:
        k = se.lineno or 0
        bad = blines[k - 1].strip()[:60] if 0 < k <= len(blines) else ""
        raise SymbolEditError(f"body の構文が壊れています（body の {k} 行目: {se.msg}「{bad}」）") from None
    inner = _string_inner_lines(src)
    docs: set = set()
    for n in ast.walk(mod):
        b = getattr(n, "body", None)
        if (isinstance(n, (ast.Module, *DEF_TYPES)) and b and isinstance(b[0], ast.Expr)
                and isinstance(b[0].value, ast.Constant) and isinstance(b[0].value.value, str)):
            docs.update(range(b[0].lineno + 1, (b[0].end_lineno or b[0].lineno) + 1))
    return mod, inner - docs, inner


def _shift(blines: list[str], target: str, keep=frozenset()) -> list[str]:
    """本文の字下げを target にそろえる（1 行目の字下げを基準に動かす。keep の行＝文字列の中は動かさない）。"""
    base = _indent_of(blines[0])
    out = []
    for k, ln in enumerate(blines, 1):
        if k in keep:
            out.append(ln)
        elif not ln.strip():
            out.append("")
        elif ln.startswith(base):
            out.append((target + ln[len(base):]).rstrip())
        else:
            out.append(ln.rstrip())  # 基準より浅い行は動かさない
    return out


_ELIDE_SHORT = re.compile(
    r"(?:略|中略|後略|以下略|省略|以下省略|以下同じ|以下同様|変更なし|そのまま|既存のまま|元のまま|"
    r"unchanged|omitted|elided|snip|snipped|existing code|same as before|as before|etc)", re.I)
_ELIDE_JA = re.compile(
    r"(?:以下|残り|この先|ここから先|後半|前半|既存の\w{0,4}|元の\w{0,4})(?:は|も)?.{0,12}?"
    r"(?:同じ|同様|省略|略|変わらず|そのまま|元のまま|既存のまま)(?:です|。|…|\.)*")
_ELIDE_EN = re.compile(
    r"(?:the )?(?:rest of (?:the )?[\w ]{1,20}?|(?:existing|original|previous|remaining|other) [\w ]{1,20}?)"
    r"(?: (?:is|are|remains?|stays?|goes|kept))?(?: (?:unchanged|the same|as before|omitted|elided|here|as is))+", re.I)


def _is_elision_comment(line: str) -> bool:
    """「# ... 既存のまま ...」「# (略)」「# rest of the function unchanged」のように、本文の一部を省いた印のコメントか。"""
    s = line.strip()
    if not s.startswith("#"):
        return False
    c = s.lstrip("#").strip()
    if c.startswith(("...", "…")):
        return True
    core = c.strip(" .…。、,:;!?()（）[]［］「」【】-—")
    return bool(core) and any(rx.fullmatch(core) for rx in (_ELIDE_SHORT, _ELIDE_JA, _ELIDE_EN))


def _has_ellipsis_stmt(node) -> bool:
    return any(isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and n.value.value is Ellipsis
               for n in ast.walk(node))


def _elision_marks(blines: list[str], skip=frozenset()) -> list[str]:
    return [f"{k} 行目「{ln.strip()[:30]}」" for k, ln in enumerate(blines, 1)
            if k not in skip and _is_elision_comment(ln)]


def _changed_lines(a: list[str], b: list[str]) -> int:
    ops = difflib.SequenceMatcher(None, [x.strip() for x in a], [x.strip() for x in b], autojunk=False).get_opcodes()
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in ops if tag != "equal")


def _comment_top(lines: list[str], start: int, ind: str) -> int:
    """start 行のすぐ上にくっ付いたコメント（同じ字下げ）の始まりの行。ファイルの頭から続くコメントは見出しなので含めない。"""
    s = start
    while s > 1 and lines[s - 2].strip().startswith("#") and _indent_of(lines[s - 2]) == ind:
        s -= 1
    return start if s == 1 else s


def replace_def(text: str, spec: str, body, nl: str = "\n", force: bool = False) -> tuple[str, str]:
    """名前の def・class を body（def の行からの全文）で丸ごと差し替える。

    字下げは元の位置に合わせる。body に飾り（@…）が無ければ元の飾りを、頭のコメントが無ければ元のコメントを残す。
    """
    d = find_def(_parse(text), spec)
    lines = _lines(text)
    blines = _body_lines(body)
    if not blines:
        raise SymbolEditError('body が空です（消すなら "delete": true）')
    mod, keep, inner = _parse_body(blines)
    new_def = mod.body[0]
    if len(mod.body) != 1 or not isinstance(new_def, DEF_TYPES):
        # 差し替える関数と一緒に新しい手伝いの関数も書いてある形は通す（2026-12-25）。名前が重なる物があれば止める
        mine = [n for n in mod.body if isinstance(n, DEF_TYPES) and n.name == d.node.name]
        have = {n.name for n in ast.walk(_parse(text)) if isinstance(n, DEF_TYPES)} - {d.node.name}
        decorated = d.node.lineno > d.start
        if (len(mine) != 1 or (decorated and mine[0] is not mod.body[0])
                or any(isinstance(n, DEF_TYPES) and n.name in have for n in mod.body)):
            raise SymbolEditError('body は def か class 1 つだけにしてください'
                                  '（ほかの関数を足すなら {"after": 名前, "body": ...} を別の 1 本に）')
        new_def = mine[0]
    if not force:
        marks = _elision_marks(blines, inner)
        if not marks and _has_ellipsis_stmt(new_def) and not _has_ellipsis_stmt(d.node):
            marks = ["... だけの行"]
        if marks:
            raise SymbolEditError("body に省いた印があります（" + "・".join(marks[:3]) + "）。symbol は関数を丸ごと書きます"
                                  "（一部だけ直すなら old/new。わかってやるなら \"force\": true）")
    ind = _indent_of(lines[d.node.lineno - 1])
    top = _comment_top(lines, d.start, ind)
    shifted = _shift(blines, ind, keep)
    n_lead = 0
    while n_lead < len(shifted) and (not shifted[n_lead].strip() or shifted[n_lead].lstrip().startswith("#")):
        n_lead += 1
    lead = [ln for ln in shifted[:n_lead] if ln.strip()]
    orig_comments = [ln.rstrip("\r\n") for ln in lines[top - 1:d.start - 1]]
    orig_decos = [ln.rstrip("\r\n") for ln in lines[d.start - 1:d.node.lineno - 1]]
    block = (lead or orig_comments) + ([] if new_def.decorator_list else orig_decos) + shifted[n_lead:]
    old_block = [ln.rstrip("\r\n") for ln in lines[top - 1:d.end]]
    new_text = "".join(lines[:top - 1]) + "".join(ln + nl for ln in block) + "".join(lines[d.end:])
    n_old = d.end - top + 1
    note = f"{d.qual} を差し替えた（L{top}-{d.end} の {n_old} 行 → {len(block)} 行）"
    if new_def.name != d.node.name:
        note += f"。名前が {d.node.name} → {new_def.name} に変わった"
    changed = _changed_lines(old_block, block)
    if n_old >= 30 and changed * 5 <= n_old:
        note += f"。変わったのは {changed} 行（小さな直しは old/new の方が送る量が少ない）"
    return new_text, note


def insert_near(text: str, spec: str, body, where: str = "after", nl: str = "\n") -> tuple[str, str]:
    """名前の def・class の後ろ（where="after"）か前（"before"）に body を足す。

    字下げは目印の def に合わせ、空行はモジュール直下なら 2 行・クラスや関数の中なら 1 行あける。
    同じ所に同じ名前ができるなら足さない。
    """
    d = find_def(_parse(text), spec)
    lines = _lines(text)
    blines = _body_lines(body)
    if not blines:
        raise SymbolEditError("body が空です")
    mod, keep, inner = _parse_body(blines)
    marks = _elision_marks(blines, inner)
    if marks:
        raise SymbolEditError("body に省いた印があります（" + "・".join(marks[:3]) + "）")
    ind = _indent_of(lines[d.node.lineno - 1])
    block = [ln + nl for ln in _shift(blines, ind, keep)]
    sep = [nl] * (1 if ind else 2)
    if where == "after":
        at = d.end
        if not lines[at - 1].endswith(("\n", "\r")):
            lines[at - 1] += nl
        nxt = lines[at] if at < len(lines) else None
        new_lines = lines[:at] + sep + block + (sep if nxt is not None and nxt.strip() else []) + lines[at:]
    else:
        s = _comment_top(lines, d.start, ind)  # 目印にくっ付いたコメントは目印の側に残す（その上に足す）
        prev = lines[s - 2] if s >= 2 else None
        new_lines = lines[:s - 1] + (sep if prev is not None and prev.strip() else []) + block + sep + lines[s - 1:]
    new_text = "".join(new_lines)
    added = [n.name for n in mod.body if isinstance(n, DEF_TYPES)]
    t2 = tree_of(new_text) if added else None
    if t2 is not None:  # 構文が壊れていれば、py_fix が書く前の確かめで止める
        try:
            scope = t2 if not d.parent else find_def(t2, d.parent).node
        except SymbolEditError:
            scope = None
        names = [n.name for n in _scope_defs(scope)] if scope is not None else []
        dup = [nm for nm in added if names.count(nm) > 1]
        if dup:
            raise SymbolEditError(f"同じ所に「{'・'.join(dup)}」がもうあります"
                                  '（差し替えなら {"symbol": 名前, "body": ...}）')
    side = "後ろ" if where == "after" else "前"
    what = "・".join(added) if added else f"{len(block)} 行"
    return new_text, f"{d.qual} の{side}に {what} を足した"


def delete_def(text: str, spec: str) -> tuple[str, str]:
    """名前の def・class を消す（すぐ上にくっ付いたコメントと飾りも。空行は前後の段に合わせて詰める）。

    使っている所の確かめは check_callers（py_fix が書く前に回す）。
    """
    d = find_def(_parse(text), spec)
    lines = _lines(text)
    ind = _indent_of(lines[d.node.lineno - 1])
    s, e = _comment_top(lines, d.start, ind), d.end
    e2 = e
    while e2 < len(lines) and not lines[e2].strip():
        e2 += 1
    if e2 >= len(lines) or len(_indent_of(lines[e2])) < len(ind):
        # 後ろが外の段（かファイルの終わり）なら、後ろの空行は残して前の空行を落とす
        e2 = e
        while s > 1 and not lines[s - 2].strip():
            s -= 1
    return "".join(lines[:s - 1] + lines[e2:]), f"{d.qual} を消した（L{s}-{e2} の {e2 - s + 1} 行）"


def is_symbol_edit(e) -> bool:
    """名前で直す頼み（symbol・after・before のどれかがある）か。"""
    return isinstance(e, dict) and any(e.get(k) not in (None, "") for k in SYMBOL_KEYS)


def apply_symbol_edit(text: str, e: dict, nl: str = "\n") -> tuple[str, str]:
    """py_fix の 1 本（名前で直す頼み）を当てて (直した後の本文, 返事に載せる一言) を返す。外れれば SymbolEditError。

    {"symbol": "Cls.meth", "body": "def meth(...): ..."}＝丸ごと差し替え / {"symbol": 名前, "delete": true}＝消す /
    {"after": 名前, "body": ...}・{"before": 名前, "body": ...}＝その後ろ・前に足す。
    """
    for k in ("after", "before"):
        if e.get(k):
            return insert_near(text, e[k], e.get("body", e.get("new")), where=k, nl=nl)
    spec = e.get("symbol")
    if e.get("delete"):
        return delete_def(text, spec)
    body = e.get("body", e.get("new"))
    if body is None:
        raise SymbolEditError('symbol には body（新しい def の全文）か "delete": true が要ります')
    return replace_def(text, spec, body, nl=nl, force=bool(e.get("force")))


# ---------------------------------------------------------------- 呼び元を探す

_READ_CACHE: dict = {}


def _read_cached(p: Path) -> str:
    """ファイルの本文（改行はそのまま。py_fix の本文と同じ形にして ast を使い回す）。"""
    try:
        st = p.stat()
    except OSError:
        return ""
    sig = (st.st_mtime_ns, st.st_size)
    hit = _READ_CACHE.get(p)
    if hit and hit[0] == sig:
        return hit[1]
    try:
        text = p.read_bytes().decode("utf-8-sig", errors="replace")
    except OSError:
        text = ""
    _READ_CACHE[p] = (sig, text)
    return text


def module_name(rel: str) -> str:
    p = Path(str(rel).replace("\\", "/"))
    return ".".join([x for x in p.parent.parts if x not in ("", ".")] + [p.stem])


def repo_texts(root, overrides: dict | None = None) -> dict[str, str]:
    """道具のフォルダの .py（直下と tests/）の本文。overrides（書く前の本文 {相対パス: 本文}）があればそちらを使う。"""
    root = Path(root)
    out = {}
    for p in sorted(root.glob("*.py")) + sorted((root / "tests").glob("*.py")):
        out[p.relative_to(root).as_posix()] = _read_cached(p)
    for rel, text in (overrides or {}).items():
        rel = str(rel).replace("\\", "/")
        if rel.endswith(".py"):
            out[rel] = text
    return out


@dataclass
class Ref:
    """名前を使っている所 1 つ。sure=False は同じ名前の別物かもしれない所。"""

    rel: str
    line: int
    code: str
    where: str  # どの関数の中か（モジュール直下は ""）
    sure: bool
    kind: str  # call（呼んでいる）/ ref（呼ばずに渡す）/ import / text（文字で名前が出る）
    key: tuple
    call: ast.Call | None = None
    bound: bool = False  # 呼ぶとき先頭の引数（self・cls）がもう埋まっている


_COMMON_NAMES = frozenset((
    "get set run add pop put update append extend insert remove clear copy close open read write send start stop "
    "join split format replace strip find index count sort keys values items load loads dump dumps call apply main "
    "init setup reset list delete exists save show print log info warn warning error debug next wait check parse "
    "render build make fit sum min max name value data text result").split())


def _needs(rel: str, text: str, key, graph: _Graph | None = None) -> bool:
    """このファイルを ast にして調べる要があるか（重いので、呼べるはずのないファイルは読まない）。"""
    mod, q = key
    parts = q.split(".")
    last = parts[-1]
    if len(parts) == 1:
        # モジュール直下の物は、同じファイルか、そのモジュール（か、それを from import・import * で取り込んで持つモジュール）を取り込むファイルからしか呼べない
        if last not in text:
            return False
        if module_name(rel) == mod or mod.rsplit(".", 1)[-1] in text:
            return True
        return graph is not None and any(m.rsplit(".", 1)[-1] in text for m in graph.exporters(mod, last))
    if last == "__init__" or last in _COMMON_NAMES or len(last) <= 3:
        return parts[-2] in text  # よくある名前のメソッドは、クラスの名前が出てくるファイルだけ見る
    return last in text


def _note_import(n, mods: dict, names: dict) -> None:
    """import 文 1 つから、モジュールの別名 {名前: モジュール} と取り込んだ名前 {名前: (モジュール, 元の名前)} を覚える。"""
    if isinstance(n, ast.Import):
        for a in n.names:
            if a.asname:
                mods[a.asname] = a.name
            else:
                top = a.name.split(".")[0]
                mods[top] = top
    elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
        for a in n.names:
            if a.name != "*":
                names[a.asname or a.name] = (n.module, a.name)


def _scope_imports(tree) -> tuple[dict, dict]:
    """モジュール直下の import（if・try の中も）。関数の中の import は、その関数を見るときに足す。"""
    mods: dict = {}
    names: dict = {}

    def walk(stmts):
        for s in stmts or []:
            if isinstance(s, (ast.Import, ast.ImportFrom)):
                _note_import(s, mods, names)
            elif isinstance(s, _COMPOUND):
                for f in ("body", "orelse", "finalbody"):
                    walk(getattr(s, f, None))
                for h in getattr(s, "handlers", None) or []:
                    walk(h.body)
                for c in getattr(s, "cases", None) or []:
                    walk(c.body)

    walk(tree.body)
    return mods, names


def _hot_lines(text: str, names, lines: list | None = None) -> list[int] | None:
    """名前が語として出てくる行の番号（小さい順）。import で付けた別名（from m import f as g の g）も数える。

    改行が \\r だけの所があると ast と行がずれるので None（全部見る）。lines に text.split("\\n") を渡せば使い回す。
    """
    if text.count("\r") != text.count("\r\n"):
        return None
    names = {nm for nm in names if nm}
    for nm in list(names):
        names.update(re.findall(rf"\b{re.escape(nm)}\s+as\s+(\w+)", text))
    if not names:
        return []
    pat = re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, names), key=len, reverse=True)) + r")\b")
    return [i for i, ln in enumerate(text.split("\n") if lines is None else lines, 1) if pat.search(ln)]


@dataclass
class _Info:
    """1 つの本文の、最上位の文の行の範囲と、モジュール直下の import・関数とクラスの名前（ast を持たずに覚えておく分）。"""

    spans: list
    mods: dict
    names: dict
    tops: frozenset


_INFO_CACHE: dict = {}


def _info_of(key, tree) -> _Info:
    """全部を読んだ ast から _Info を作って覚える（本文が同じなら、2 度目からは名前が出てくる文だけを読めばよい）。"""
    spans: list = []
    for n in tree.body:
        s = min([d.lineno for d in getattr(n, "decorator_list", None) or []] + [n.lineno])
        e = getattr(n, "end_lineno", None) or n.lineno
        if spans and s <= spans[-1][1]:  # 「;」で同じ行に並んだ文
            spans[-1] = (spans[-1][0], max(e, spans[-1][1]))
        else:
            spans.append((s, e))
    mods, names = _scope_imports(tree)
    info = _Info(spans, mods, names, frozenset(n.name for n in _scope_defs(tree)))
    if len(_INFO_CACHE) >= 500:
        del _INFO_CACHE[next(iter(_INFO_CACHE))]
    _INFO_CACHE[key] = info
    return info


def _module_view(text: str, hot, lines: list | None = None) -> tuple:
    """(_Info, 見る最上位の文の ast)。全部の ast が手元に無ければ、名前が出てくる最上位の文だけを読む。

    文の区切りは初めて全部を読んだときに覚える。改行が \\r だけの所があるとき（hot が None）は全部を読む。
    """
    key = (len(text), hash(text))
    info = _INFO_CACHE.get(key)
    whole = _TREE_CACHE.get(key)
    if info is None or hot is None or (whole is not None and not isinstance(whole, SyntaxError)):
        tree = tree_of(text)
        if tree is None:
            return None, []
        return (info or _info_of(key, tree)), tree.body
    lines = text.split("\n") if lines is None else lines
    nodes: list = []
    i = 0
    for s, e in info.spans:
        i = bisect.bisect_left(hot, s, i)
        if i < len(hot) and hot[i] <= e:
            try:
                nodes.extend(ast.parse("\n" * (s - 1) + "\n".join(lines[s - 1:e])).body)
            except (SyntaxError, ValueError):  # 区切りが合わない（来ないはず）→ 全部を読む
                tree = tree_of(text)
                return (info, tree.body) if tree is not None else (None, [])
    return info, nodes


_STAR_RE = re.compile(r"^[ \t]*from[ \t]+([A-Za-z_][\w.]*)[ \t]+import[ \t]+\*", re.M)
_FROM_RE = re.compile(r"^from[ \t]+([A-Za-z_][\w.]*)[ \t]+import[ \t]+(\([^)]*\)|[^\n;]*)", re.M)
_DEF_RE = re.compile(r"^(?:async[ \t]+)?(?:def|class)[ \t]+(\w+)|^(\w+)[ \t]*(?::[^=\n]*)?=(?!=)", re.M)
_LINKS_CACHE: dict = {}


def _links(text: str) -> tuple:
    """モジュールのつながりを正規表現で拾う（ast にしない）→ (import * の先, 直下で付く名前, from import の名前 {名前: (先, 元の名前)})。"""
    key = (len(text), hash(text))
    hit = _LINKS_CACHE.get(key)
    if hit is None:
        names: dict = {}
        for mod, body in _FROM_RE.findall(text):
            for part in re.sub(r"#[^\n]*", "", body).replace("(", " ").replace(")", " ").split(","):
                bits = part.split()
                if len(bits) == 1 and bits[0] != "*":
                    names[bits[0]] = (mod, bits[0])
                elif len(bits) == 3 and bits[1] == "as":
                    names[bits[2]] = (mod, bits[0])
        hit = (_STAR_RE.findall(text), {a or b for a, b in _DEF_RE.findall(text)}, names)
        if len(_LINKS_CACHE) >= 2000:
            _LINKS_CACHE.clear()
        _LINKS_CACHE[key] = hit
    return hit


class _Graph:
    """道具のフォルダのモジュールの from import・import * のつながり（呼び元を、取り込みの先までたどるため）。

    Excel マネージャーは from vbam_core import * でモジュールをつなぎ、試験は vm.get_workbook のように
    取り込んだ先のモジュールから呼ぶ。
    """

    def __init__(self, texts: dict, want=()):
        self.links = {module_name(rel): _links(text) for rel, text in texts.items()}
        self.known = {(m, q.split(".")[0]) for m, q in want}  # 探す物の定め場所（if の中の def など、正規表現で拾えない物も）
        self._src: dict = {}
        self._exp: dict = {}
        self._rev = None

    def sources(self, mod: str, name: str) -> list:
        """mod の name の、もとの (モジュール, 名前)（mod で付けた・from import の先・import * の先）。たどれなければ []。"""
        k = (mod, name)
        if k not in self._src:
            self._src[k] = self._walk(mod, name, set())
        return self._src[k]

    def _walk(self, mod: str, name: str, seen: set) -> list:
        if (mod, name) in seen or mod not in self.links:
            return []
        seen.add((mod, name))
        stars, defs, names = self.links[mod]
        if name in defs or (mod, name) in self.known:
            return [(mod, name)]
        if name in names:
            return self._walk(*names[name], seen)
        if name.startswith("_"):
            return []  # import * は _ で始まる名前を取り込まない
        out: list = []
        for s in stars:
            out.extend(x for x in self._walk(s, name, seen) if x not in out)
        return out

    def exporters(self, mod: str, name: str) -> set:
        """mod の name を、from import・import * で取り込んで持っているモジュール（その先も）。"""
        k = (mod, name)
        if k not in self._exp:
            if self._rev is None:
                rev_star: dict = {}
                rev_named: dict = {}
                for a, (stars, _defs, names) in self.links.items():
                    for s in stars:
                        rev_star.setdefault(s, set()).add(a)
                    for alias, src in names.items():
                        rev_named.setdefault(src, set()).add((a, alias))
                self._rev = (rev_star, rev_named)
            rev_star, rev_named = self._rev
            out: set = set()
            seen, stack = {k}, [k]
            while stack:
                m, n = stack.pop()
                nxt = set(rev_named.get((m, n), ()))
                if not n.startswith("_"):
                    nxt.update((a, n) for a in rev_star.get(m, ()))
                for x in nxt - seen:
                    seen.add(x)
                    out.add(x[0])
                    stack.append(x)
            self._exp[k] = out
        return self._exp[k]


def _local_names(fn) -> set[str]:
    """関数の中で名前が付く物（引数・代入・中の def）。import で付く名前は数えない（別名として追う）。"""
    a = fn.args
    out = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs}
    out.update(x.arg for x in (a.vararg, a.kwarg) if x is not None)
    glob = set()
    stack = list(fn.body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.Global, ast.Nonlocal)):
            glob.update(n.names)
        elif isinstance(n, DEF_TYPES):
            out.add(n.name)
            stack.extend(getattr(n, "decorator_list", []))
        elif isinstance(n, ast.Lambda):
            continue
        else:
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                out.add(n.id)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                out.add(n.name)
            stack.extend(ast.iter_child_nodes(n))
    return out - glob


def _kind(fn) -> str:
    for dec in getattr(fn, "decorator_list", None) or []:
        if isinstance(dec, ast.Name) and dec.id in ("staticmethod", "classmethod"):
            return dec.id
    return ""


class _Finder(ast.NodeVisitor):
    """1 ファイルの中で、want（(モジュール, qual) → {"kind": …}）を指す所を拾う。

    from import・import * で取り込んだ名前は、graph で取り込みの先までたどる（vm.get_workbook → vbam_core.get_workbook）。
    """

    def __init__(self, rel: str, lines: list, info: _Info, want: dict, graph: _Graph, extra_tops=(), hot=None):
        self.rel = rel
        self.module = module_name(rel)
        self.lines = lines  # text.split("\n")（行の番号は ast と同じ。行末の \r は strip で落ちる）
        self.hot = hot  # 名前が出てくる行（小さい順）。None なら全部見る
        self.want = want
        self.graph = graph
        self.mods, self.from_names = dict(info.mods), dict(info.names)  # 関数の中の import を足すので写しに
        self.tops = set(info.tops) | set(extra_tops)
        self.want_names = {q.split(".")[0] for _m, q in want}
        self.methods: dict = {}
        self.texts: dict = {}
        for m, q in want:
            last = q.rsplit(".", 1)[-1]
            if "." in q and last != "__init__":
                self.methods.setdefault(last, []).append((m, q))
            if len(last) >= 3 and last.isidentifier() and last != "__init__":
                self.texts.setdefault(last, []).append((m, q))
        self.frames: list = []  # ("func" | "class", 名前, 中で付く名前)
        self.refs: list[Ref] = []
        self._seen: set = set()

    def _hot(self, node) -> bool:
        """この文の行の範囲に、名前が出てくる行があるか（無い文は中まで見ない。大きなファイルを速く見るため）。"""
        if self.hot is None or getattr(node, "lineno", None) is None:
            return True
        s = min([d.lineno for d in getattr(node, "decorator_list", None) or []] + [node.lineno])
        e = getattr(node, "end_lineno", None) or node.lineno
        i = bisect.bisect_left(self.hot, s)
        return i < len(self.hot) and self.hot[i] <= e

    def visit(self, node):
        if isinstance(node, ast.stmt) and not self._hot(node):
            return None
        return super().visit(node)

    # 場所
    def _where(self) -> str:
        return ".".join(f[1] for f in self.frames)

    def _shadowed(self, name: str) -> bool:
        return any(f[0] == "func" and name in f[2] for f in self.frames)

    def _self_class(self):
        fr = self.frames
        for i in range(len(fr) - 1, 0, -1):
            if fr[i][0] == "func" and fr[i - 1][0] == "class":
                return ".".join(f[1] for f in fr[:i])
        return None

    def _add(self, node, key, sure, kind, call=None, bound=False):
        ln = getattr(node, "lineno", 0)
        code = self.lines[ln - 1].strip() if 0 < ln <= len(self.lines) else ""
        self.refs.append(Ref(self.rel, ln, code, self._where(), sure, kind, key, call, bound))

    # 名前の行き先（(モジュール, 名前, 確か) の並び）
    def _origins(self, mod: str, name: str) -> list:
        """mod の name の、もとの所。from import・import * の先をたどる（たどれなければ mod の name のまま）。"""
        if (mod, name) in self.want or (mod, f"{name}.__init__") in self.want or self._is_class(mod, name):
            return [(mod, name, True)]
        src = self.graph.sources(mod, name)
        return [(m, n, len(src) == 1) for m, n in src] or [(mod, name, True)]

    def _top(self, name: str) -> list:
        """裸で使った名前の行き先（from import・同じファイルの def・import * の先）。"""
        if name in self.from_names:
            return self._origins(*self.from_names[name])
        if name not in self.want_names:
            return []
        if name in self.tops:
            return [(self.module, name, True)]
        src = self.graph.sources(self.module, name)
        return [(m, n, len(src) == 1) for m, n in src]

    def _is_class(self, m: str, c: str) -> bool:
        return any(km == m and kq.startswith(c + ".") for km, kq in self.want)

    def _class_of(self, v):
        """v（self・cls・クラスの名前・モジュール.クラス）がさすクラス → (モジュール, クラスの qual, 呼び方, 確か)。"""
        if isinstance(v, ast.Name):
            if v.id in ("self", "cls"):
                cq = self._self_class()
                return (self.module, cq, v.id, True) if cq else None
            if self._shadowed(v.id):
                return None
            for m, c, sure in self._top(v.id):
                if self._is_class(m, c):
                    return (m, c, "class", sure)
        elif (isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name) and v.value.id in self.mods
              and v.attr in self.want_names):
            for m, c, sure in self._origins(self.mods[v.value.id], v.attr):
                if self._is_class(m, c):
                    return (m, c, "class", sure)
        return None

    def _bound(self, how: str, key) -> bool:
        """呼ぶとき、先頭の引数（self・cls）がもう埋まっているか。"""
        kind = self.want.get(key, {}).get("kind", "")
        if how in ("class", "cls"):
            return kind == "classmethod"
        return kind != "staticmethod"

    def _add_tops(self, out: list, origins: list, for_call: bool) -> None:
        for m, top, sure in origins:
            if (m, top) in self.want:
                out.append(((m, top), sure, False))
            if for_call and (m, f"{top}.__init__") in self.want:
                out.append(((m, f"{top}.__init__"), sure, True))

    def _resolve(self, expr, for_call=False) -> list:
        out: list = []
        if isinstance(expr, ast.Name):
            if not self._shadowed(expr.id):
                self._add_tops(out, self._top(expr.id), for_call)
        elif isinstance(expr, ast.Attribute):
            v = expr.value
            if (isinstance(v, ast.Name) and v.id in self.mods and v.id not in self.from_names
                    and v.id not in self.tops and not self._shadowed(v.id)):
                if expr.attr in self.want_names:  # モジュール.名前（取り込みの先までたどる）
                    self._add_tops(out, self._origins(self.mods[v.id], expr.attr), for_call)
                return out
            cq = self._class_of(v)
            if cq is not None:
                key = (cq[0], f"{cq[1]}.{expr.attr}")
                if key in self.want:
                    out.append((key, cq[3], self._bound(cq[2], key)))
                return out
            for key in self.methods.get(expr.attr, []):
                out.append((key, False, self._bound("obj", key)))
        return out

    # 歩き方
    def _visit_signature(self, node):
        for d in node.decorator_list:
            self.visit(d)
        a = node.args
        for x in a.defaults + [k for k in a.kw_defaults if k is not None]:
            self.visit(x)
        for arg in a.posonlyargs + a.args + a.kwonlyargs + [x for x in (a.vararg, a.kwarg) if x is not None]:
            if arg.annotation is not None:
                self.visit(arg.annotation)
        if node.returns is not None:
            self.visit(node.returns)

    def visit_FunctionDef(self, node):
        self._visit_signature(node)
        for sub in ast.walk(node):  # 関数の中の import（名前が出てこない行にあっても拾う）
            if isinstance(sub, (ast.Import, ast.ImportFrom)):
                _note_import(sub, self.mods, self.from_names)
        self.frames.append(("func", node.name, _local_names(node)))
        for s in node.body:
            self.visit(s)
        self.frames.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        for x in node.decorator_list + node.bases + node.keywords:
            self.visit(x)
        self.frames.append(("class", node.name, set()))
        for s in node.body:
            self.visit(s)
        self.frames.pop()

    def visit_Call(self, node):
        for key, sure, bound in self._resolve(node.func, for_call=True):
            self._add(node, key, sure, "call", call=node, bound=bound)
        self._seen.add(id(node.func))
        self.generic_visit(node)

    def visit_Name(self, node):
        if id(node) in self._seen or not isinstance(node.ctx, ast.Load):
            return
        for key, sure, _b in self._resolve(node):
            self._add(node, key, sure, "ref")

    def visit_Attribute(self, node):
        if id(node) not in self._seen and isinstance(node.ctx, ast.Load):
            for key, sure, _b in self._resolve(node):
                self._add(node, key, sure, "ref")
        self.visit(node.value)

    def visit_ImportFrom(self, node):
        if node.module and not node.level:
            for a in node.names:
                if a.name in self.want_names:
                    for m, n, sure in self._origins(node.module, a.name):
                        if (m, n) in self.want:
                            self._add(node, (m, n), sure, "import")

    def visit_Constant(self, node):
        if isinstance(node.value, str):
            for key in self.texts.get(node.value, []):
                self._add(node, key, False, "text")


def find_refs(texts: dict[str, str], want: dict, extra_tops: dict | None = None) -> dict:
    """texts（rel → 本文）から want（(モジュール, qual) → {"kind": …}）を使っている所を探す。戻り値は key → [Ref]。

    名前が出てこないファイルは ast にせず、出てくるファイルも名前が出てくる最上位の文だけを読む
    （文の区切りは初めて全部を読んだときに覚える）。from import・import * で取り込んだ名前は取り込みの先までたどる。
    """
    shorts = set()
    for _m, q in want:
        parts = q.split(".")
        shorts.add(parts[-2] if parts[-1] == "__init__" and len(parts) > 1 else parts[-1])
    graph = _Graph(texts, want)
    out: dict = {k: [] for k in want}
    for rel, text in texts.items():
        if not any(_needs(rel, text, k, graph) for k in want):
            continue
        lines = text.split("\n")
        hot = _hot_lines(text, shorts, lines)
        if hot == []:
            continue
        info, nodes = _module_view(text, hot, lines)
        if info is None:
            continue
        f = _Finder(rel, lines, info, want, graph, (extra_tops or {}).get(module_name(rel), ()), hot=hot)
        for n in nodes:
            f.visit(n)
        for r in f.refs:
            out.setdefault(r.key, []).append(r)
    return out


# ---------------------------------------------------------------- 引数の形と呼び元

@dataclass
class _Sig:
    pos: list
    nposonly: int
    required: list
    kwonly: list
    kw_required: list
    vararg: bool
    kwarg: bool


def _sig(fn, bound: bool) -> _Sig:
    a = fn.args
    pos = [x.arg for x in a.posonlyargs + a.args]
    npo = len(a.posonlyargs)
    required = pos[: len(pos) - len(a.defaults)]
    if bound and pos:
        first = pos.pop(0)
        required = [p for p in required if p != first]
        npo = max(0, npo - 1)
    kw_req = [x.arg for x, dflt in zip(a.kwonlyargs, a.kw_defaults, strict=False) if dflt is None]
    return _Sig(pos, npo, required, [x.arg for x in a.kwonlyargs], kw_req, a.vararg is not None, a.kwarg is not None)


def _sig_key(fn) -> tuple:
    a = fn.args
    return (tuple(x.arg for x in a.posonlyargs), tuple(x.arg for x in a.args), len(a.defaults),
            tuple(x.arg for x in a.kwonlyargs), tuple(d is None for d in a.kw_defaults),
            a.vararg is not None, a.kwarg is not None, _kind(fn))


def _problems(sig: _Sig, call: ast.Call) -> set:
    starred = any(isinstance(x, ast.Starred) for x in call.args)
    splat = any(k.arg is None for k in call.keywords)
    kws = [k.arg for k in call.keywords if k.arg is not None]
    n = len(call.args)
    out = set()
    if not starred and n > len(sig.pos) and not sig.vararg:
        out.add(("many", str(len(sig.pos))))
    for k in kws:
        if k in sig.pos[: sig.nposonly]:
            if not sig.kwarg:
                out.add(("posonly", k))
        elif k not in sig.pos and k not in sig.kwonly and not sig.kwarg:
            out.add(("nokw", k))
    if not starred and not splat:
        given = set(sig.pos[:n]) | set(kws)
        out.update(("missing", p) for p in sig.required + sig.kw_required if p not in given)
    return out


def _problem_text(p) -> str:
    kind, v = p
    return {"many": f"位置の引数が多い（受けは {v} 個）", "posonly": f"{v}= は位置でしか渡せない",
            "nokw": f"{v}= という引数が無い", "missing": f"{v} が渡っていない"}[kind]


def _sig_text(fn) -> str:
    try:
        s = f"{fn.name}({ast.unparse(fn.args)})"
    except Exception:
        s = f"{fn.name}(…)"
    return s if len(s) <= 90 else s[:87] + "…"


def _at(r: Ref) -> str:
    w = f"（{r.where}）" if r.where else ""
    return f"{r.rel}:L{r.line}{w} {r.code[:70]}"


def _bound_names(stmts, with_globals: bool = False) -> set[str]:
    """文の並び（モジュールやクラスの中身）で名前が付く物（def・class・代入・import・for や with の的など）。"""
    out: set = set()

    def names_in(node):
        return {t.id for t in ast.walk(node) if isinstance(t, ast.Name)}

    def walk(ss):
        for s in ss or []:
            if isinstance(s, DEF_TYPES):
                out.add(s.name)
                if with_globals and isinstance(s, FUNC_TYPES):
                    for g in ast.walk(s):
                        if isinstance(g, ast.Global):
                            out.update(g.names)
            elif isinstance(s, (ast.Import, ast.ImportFrom)):
                out.update((a.asname or a.name).split(".")[0] for a in s.names)
            elif isinstance(s, _COMPOUND):
                if getattr(s, "target", None) is not None:
                    out.update(names_in(s.target))
                for it in getattr(s, "items", None) or []:
                    if it.optional_vars is not None:
                        out.update(names_in(it.optional_vars))
                for f in ("body", "orelse", "finalbody"):
                    walk(getattr(s, f, None))
                for h in getattr(s, "handlers", None) or []:
                    if h.name:
                        out.add(h.name)
                    walk(h.body)
                for c in getattr(s, "cases", None) or []:
                    walk(c.body)
            else:
                out.update(t.id for t in ast.walk(s) if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store))

    walk(stmts)
    return out


def check_callers(root, changes, overrides: dict | None = None, limit: int = 8) -> tuple[list[str], list[str]]:
    """引数の形を変えた関数・消した関数について、呼び元がまだ合うかを書く前に確かめる（Serena に学んだ。2026-12-10）。

    changes: [(rel, 前の本文, 後の本文)]（.py）。overrides: 書く前の本文 {rel: 本文}（ほかはディスクから読む）。
    戻り値: (止める理由, 知らせ)。止めるのは「確かに同じ物を呼んでいて、前は合っていたのに新しい形で合わない所」と
    「消した名前をまだ確かに使っている所」だけ。同じ名前の別物かもしれない所や、文字で名前が出る所は知らせに回す。
    """
    want: dict = {}
    olds: dict = {}
    news: dict = {}
    removed: set = set()
    extra_tops: dict = {}
    for rel, orig, new in changes:
        m = module_name(rel)
        t_old, t_new = tree_of(orig), tree_of(new)
        if t_old is None or t_new is None:
            continue
        d_old = {d.qual: d for d in all_defs(t_old) if not d.in_func}
        d_new = {d.qual: d for d in all_defs(t_new) if not d.in_func}
        top_bound = None
        for q, d in d_old.items():
            key = (m, q)
            nd = d_new.get(q)
            if nd is None:
                parent, _, last = q.rpartition(".")
                if not parent:
                    if top_bound is None:
                        top_bound = _bound_names(t_new.body, with_globals=True)
                    gone = q not in top_bound
                else:  # クラスは残ってメソッドだけ消えた
                    pd = d_new.get(parent)
                    gone = (pd is not None and pd.is_class and not d.is_class
                            and last not in _bound_names(pd.node.body))
                if gone:
                    removed.add(key)
                    want[key] = {"kind": "" if d.is_class else _kind(d.node)}
                    if not parent:
                        extra_tops.setdefault(m, set()).add(q)
                continue
            if d.is_class or nd.is_class:
                continue
            if _sig_key(d.node) != _sig_key(nd.node):
                want[key] = {"kind": _kind(nd.node)}
                olds[key], news[key] = d.node, nd.node
    if not want:
        return [], []
    refs = find_refs(repo_texts(root, overrides), want, extra_tops)
    hard: list[str] = []
    soft: list[str] = []
    for key in want:
        q = key[1]
        rs = refs.get(key, [])
        if key in removed:
            sure = [r for r in rs if r.sure and r.kind != "text"]
            maybe = [r for r in rs if not (r.sure and r.kind != "text")]
            hard.extend(f"{_at(r)} — 「{q}」はもう無い" for r in sure[:limit])
            if len(sure) > limit:
                hard.append(f"…「{q}」を使う所がほか {len(sure) - limit} 件")
            if maybe:
                more = f" ほか {len(maybe) - 3} 件" if len(maybe) > 3 else ""
                soft.append(f"消した「{q}」と同じ名前: " + " / ".join(_at(r) for r in maybe[:3]) + more
                            + "（別物か、文字で名前を使う所）")
            continue
        old_n, new_n = olds[key], news[key]
        bad, maybe_bad, ok, passed = [], [], 0, 0
        for r in rs:
            if r.kind == "ref":
                passed += r.sure
                continue
            if r.kind != "call" or r.call is None:
                continue
            fresh = _problems(_sig(new_n, r.bound), r.call) - _problems(_sig(old_n, r.bound), r.call)
            if fresh:
                (bad if r.sure else maybe_bad).append(f"{_at(r)} — " + "・".join(_problem_text(x) for x in sorted(fresh)))
            elif r.sure:
                ok += 1
        hard.extend(f"{b}（新しい形: {_sig_text(new_n)}）" for b in bad[:limit])
        if len(bad) > limit:
            hard.append(f"…{_sig_text(new_n)} と合わない所がほか {len(bad) - limit} 件")
        if maybe_bad:
            soft.append(f"{_sig_text(new_n)} と合わないかもしれない所（同じ名前の別物かも）: " + " / ".join(maybe_bad[:3]))
        if not bad:
            head = f"引数が変わった: {_sig_text(old_n)} → {_sig_text(new_n)}。"
            if ok or passed:
                extra = f"・呼ばずに渡している所 {passed} 件（中での呼び方は確かめられない）" if passed else ""
                soft.append(f"{head}呼び元 {ok} 件はそのまま合う{extra}")
            else:
                soft.append(f"{head}呼び元は見つかりません")
    return hard, soft


def review_note(res: str, root, limit: int = 12) -> str:
    """py_fix の返事（「- a.py: 3-5 行目」の行）から直した関数を拾い、その呼び元を挙げる（[見直し]）。

    呼び元は ast で引くので、同じ名前のメソッドや文字列の中の名前と混ざらない。どの関数の中かも添える。
    """
    root = Path(root)
    picked: list = []
    for m in re.finditer(r"^- (\S+\.py): ([\d, \-()−]+) 行目", res, re.M):
        rel = m.group(1).replace("\\", "/")
        tree = tree_of(_read_cached(root / rel))
        if tree is None:
            continue
        hit: set = set()
        for part in m.group(2).split(","):
            if "(" in part:
                continue  # 消しただけの所（「12(−3)」。その行から先の関数は直していない）
            a, _, b = part.strip().partition("-")
            if a.strip().isdigit():
                hit.update(range(int(a), int(b.strip() or a) + 1))
        for d in all_defs(tree):
            if (isinstance(d.node, FUNC_TYPES) and not d.in_func and not d.node.name.startswith("test_")
                    and any(d.start <= x <= d.end for x in hit) and (rel, d.qual) not in picked):
                picked.append((rel, d.qual))
    if not picked:
        return ""
    want = {(module_name(rel), q): {"kind": ""} for rel, q in picked}
    found = find_refs(repo_texts(root), want)
    rows, seen = [], set()
    for rel, q in picked:
        for r in found.get((module_name(rel), q), []):
            if r.rel == rel and (r.where == q or r.where.startswith(q + ".")):
                continue  # 自分の中での呼び出し（再帰・自分の名前の参照）は、よそからの呼び元ではない
            if (r.rel, r.line, r.key) not in seen:
                seen.add((r.rel, r.line, r.key))
                rows.append(r)
    rows.sort(key=lambda r: (Path(r.rel).name.startswith("test_"), not r.sure, r.rel, r.line))
    head = "・".join(f"{q}（{rel}）" for rel, q in picked[:8])
    if not rows:
        return f"\n[見直し] 直した関数: {head}。ほかの所からの呼び元は見つかりませんでした。"

    def tag(r: Ref) -> str:
        t = f"（{r.where} の中）" if r.where else ""
        if r.kind == "text":
            t += "（名前を文字で）"
        elif r.kind == "import":
            t += "（import）"
        elif not r.sure:
            t += "（同じ名前の別物かも）"
        return t

    shown = [f"{r.rel}:L{r.line} {r.code[:80]}{tag(r)}" for r in rows[:limit]]
    more = f"\n  …ほか {len(rows) - limit} 件（py_inspect で読める）" if len(rows) > limit else ""
    n_sure = sum(1 for r in rows if r.sure)
    maybe = f"（ほかに同じ名前の別物か、文字で名前が出る所 {len(rows) - n_sure} 件）" if len(rows) > n_sure else ""
    return (f"\n[見直し] 直した関数: {head}。呼び元 {n_sure} 件{maybe}。この直しで呼び元が困らないか確かめる:\n  "
            + "\n  ".join(shown) + more)


# ---------------------------------------------------------------- 見取り図

def outline(text: str, rel: str, max_chars: int = 6000) -> str:
    """ファイルの見取り図: クラス・関数と行の範囲（Serena の get_symbols_overview に当たる）。

    長いときは段々に縮める（説明の 1 行を外す → 上の段だけ → 途中まで）。
    """
    n_lines = len(_lines(text))
    tree = parsed(text)
    if isinstance(tree, SyntaxError):
        return f"## {rel} の見取り図\n（構文が壊れていて読めません: {tree.lineno} 行目 {tree.msg}）"
    defs = [d for d in all_defs(tree) if not d.in_func]
    n_cls = sum(d.is_class for d in defs)
    head = f"## {rel} の見取り図（全 {n_lines} 行・関数 {len(defs) - n_cls}・クラス {n_cls}）"
    if not defs:
        return head + "\n（関数もクラスもありません）"

    def row(d: Def, with_doc: bool) -> str:
        first = ""
        if with_doc:
            doc = (ast.get_docstring(d.node) or "").strip()
            first = doc.splitlines()[0][:48] if doc else ""
        kind = "class " if d.is_class else ""
        return f"{'  ' * d.qual.count('.')}L{d.start}-{d.end} {kind}{d.qual}" + (f" — {first}" if first else "")

    tops = []
    for d in defs:
        if "." in d.qual:
            continue
        if d.is_class:
            inner = sum(1 for x in defs if x.parent == d.qual)
            tops.append(f"L{d.start}-{d.end} class {d.qual}（中に {inner}）")
        else:
            tops.append(f"L{d.start}-{d.end} {d.qual}")
    variants = [([row(d, True) for d in defs], ""),
                ([row(d, False) for d in defs], "（説明は省いた）"),
                (tops, "（上の段だけ。中は 名前.メソッド で読む）")]
    for rows, note in variants:
        body = "\n".join(rows)
        if len(head) + len(note) + len(body) + 1 <= max_chars:
            return head + note + "\n" + body
    out, total = [head], len(head)
    for i, r in enumerate(tops):
        tail = f"…ほか {len(tops) - i} 件（{rel}:L1-L200 の形か名前で読む）"
        if total + len(r) + len(tail) + 2 > max_chars:
            out.append(tail)
            break
        out.append(r)
        total += len(r) + 1
    return "\n".join(out)


# ---------------------------------------------------------------- 未定義の名前

_FROM_IMPORTS = {"Path": "pathlib", "SimpleNamespace": "types", "defaultdict": "collections", "Counter": "collections",
                 "deque": "collections", "OrderedDict": "collections", "partial": "functools", "lru_cache": "functools",
                 "dedent": "textwrap", "datetime": "datetime", "timedelta": "datetime", "contextmanager": "contextlib"}


def add_missing_imports(orig_txt: str, new_txt: str, folder=None) -> tuple[str, list[str]]:
    """今回の直しで足りなくなった import を自分で足す → (本文, 足した行)。

    書き忘れ 1 つで頼み全部の送り直しになるのを防ぐ（2026-12-25）。標準の部品と同じフォルダの部品は「名前.○○」の形で使うときだけ。
    """
    import sys
    from pathlib import Path
    names = [m.group(1) for u in undefined_names(orig_txt, new_txt) for m in [re.search(r"'(\w+)'$", u)] if m]
    add = []
    for nm in dict.fromkeys(names):
        as_module = re.search(r"(?<![\w.])" + re.escape(nm) + r"\.\w", new_txt)
        if re.search(r"(?m)^\s*(?:import|from)\s+" + re.escape(nm) + r"\b[^\n]*\bas\b", new_txt):
            continue  # 別名で取り込み済み＝書いた名前の方を直すべきなので、足さずに知らせる
        if nm in _FROM_IMPORTS and not (nm == "datetime" and re.search(r"\bdatetime\.(datetime|date|timedelta|timezone)\b", new_txt)):
            add.append(f"from {_FROM_IMPORTS[nm]} import {nm}")
        elif as_module and (nm in sys.stdlib_module_names or (folder and (Path(folder) / f"{nm}.py").is_file())):
            add.append(f"import {nm}")
    if not add:
        return new_txt, []
    at = 0
    for n in tree_of(new_txt).body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            at = n.end_lineno
        elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and not at:
            at = n.end_lineno
        else:
            break
    nl = "\r\n" if "\r\n" in new_txt else "\n"
    lines = _lines(new_txt)
    return "".join(lines[:at]) + "".join(a + nl for a in add) + "".join(lines[at:]), add


SHORT_FORMS = ('[書かずに直す] 元の文を写さない: {"file","start":"先頭行の書き出し","end":"末尾行の書き出し","new"}・'
               '足すだけなら {"after_line"|"before_line":"行の書き出し","new"}・よそから写すなら {"after":名前,"from":"道.py:名前"}')


def expand_edits(edits: list, root) -> tuple[list, list[str], list[str]]:
    """短い書き方を old/new・body に開く（AI が書き出す字を減らす・2026-12-25） → (edits, 外れた理由, 知らせ)。

    {"file", "start": 先頭の行の書き出し, "end": 末尾の行の書き出し, "new"}＝その範囲を差し替え（end 無しは 1 行・new "" は消す）
    {"file", "after_line" か "before_line": 行の書き出し, "new"}＝その行の後ろ・前に足す
    {"file", "symbol" か "after" か "before": 名前, "from": "道.py:名前", "replace": {旧: 新}}＝よその定義を写す
    同じ書き出しが何行もあれば "line": 行番号 で近い物を選ぶ。
    """
    import pathlib as _pl
    root = _pl.Path(root)
    out, errs, notes = [], [], []

    def read(p):
        return p.read_text(encoding="utf-8-sig").replace("\r\n", "\n")

    for i, e in enumerate(edits, 1):
        key = next((k for k in ("start", "after_line", "before_line", "from") if isinstance(e, dict) and k in e), None)
        if key is None:
            if isinstance(e, dict) and str(e.get("old") or "").count("\n") >= 7:
                notes.append(f'{i} 本目の old は長い。次は {{"start": 先頭行の書き出し, "end": 末尾行の書き出し, "new"}} で写さずに指せる')
            out.append(e)
            continue
        try:
            f = e.get("file") or e.get("path")
            if key == "from":
                path, _, name = str(e["from"]).rpartition(":")
                src = _pl.Path(path)
                text = read(src if src.is_absolute() else root / src)
                d = find_def(_parse(text), name)
                lines = _lines(text)
                ind = _indent_of(lines[d.node.lineno - 1])
                block = lines[_comment_top(lines, d.start, ind) - 1:d.end]
                body = "".join(ln[len(ind):] if ln.startswith(ind) else ln for ln in block)
                for a, b in (e.get("replace") or {}).items():
                    body = body.replace(a, b)
                out.append({**{k: v for k, v in e.items() if k not in ("from", "replace")}, "body": body})
                continue
            lines = read(root / str(f)).split("\n")

            def find(anchor, lo=0):
                a = re.sub(r"^\s*L\d+:\s?", "", str(anchor)).strip()
                return [n for n in range(lo, len(lines)) if a and lines[n].strip().startswith(a)]

            def bad(anchor, hits):
                where = "・".join(f"L{n + 1}" for n in hits[:8])
                return (f'{i} 本目 {f}: 「{str(anchor).strip()[:60]}」で始まる行が {len(hits)} か所'
                        + (f'（{where}）。"line": 行番号 を足すか、書き出しを長くする' if hits else ""))

            hits = find(e[key])
            if len(hits) > 1 and e.get("line"):
                hits = [min(hits, key=lambda n: abs(n + 1 - int(e["line"])))]
            if len(hits) != 1:
                errs.append(bad(e[key], hits))
                continue
            s = t = hits[0]
            if key == "start" and e.get("end"):
                ends = find(e["end"], s)
                if not ends:
                    errs.append(bad(e["end"], ends))
                    continue
                t = ends[0]
            old, new = "\n".join(lines[s:t + 1]), str(e.get("new") or "")
            if key == "after_line":
                new = old + "\n" + new.removesuffix("\n")
            elif key == "before_line":
                new = new.removesuffix("\n") + "\n" + old
            elif not new and t + 1 < len(lines):
                old += "\n"
            out.append({"file": f, "old": old, "new": new, "line": s + 1, **({"force": True} if e.get("force") else {})})
        except (OSError, ValueError, KeyError) as ex:
            errs.append(f"{i} 本目: {ex}")
    return out, errs, notes


def undefined_names(orig_txt: str, new_txt: str) -> list[str]:
    """変更前後を ast で比べ、今回の直しで新たに未定義（NameError）になった名前を書く前に見つける。"""
    t_old, t_new = tree_of(orig_txt), tree_of(new_txt)
    if t_old is None or t_new is None:
        return []
    if any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names) for n in ast.walk(t_new)):
        return []
    bi_names = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__builtins__"}

    def collect_bound(nodes) -> set[str]:
        bound = set()
        for n in nodes:
            for sub in ast.walk(n):
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, (ast.Store, ast.Del)):
                    bound.add(sub.id)
                elif isinstance(sub, DEF_TYPES):
                    bound.add(sub.name)
                elif isinstance(sub, ast.arg):
                    bound.add(sub.arg)
                elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                    for a in sub.names:
                        bound.add(a.asname or a.name.split(".")[0])
                elif isinstance(sub, ast.ExceptHandler) and sub.name:
                    bound.add(sub.name)
                elif isinstance(sub, (ast.Global, ast.Nonlocal)):
                    bound.update(sub.names)
        return bound

    def find_undef(tree):
        mod_defs = bi_names | collect_bound([n for n in tree.body if not isinstance(n, FUNC_TYPES)])
        mod_defs.update(n.name for n in tree.body if isinstance(n, DEF_TYPES))
        found = []
        for fn in tree.body:
            if not isinstance(fn, FUNC_TYPES):
                continue
            fn_defs = mod_defs | collect_bound([fn])
            seen = set()
            for sub in ast.walk(fn):
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load) and sub.id not in fn_defs and sub.id not in seen:
                    seen.add(sub.id)
                    found.append((fn.name, sub.id, getattr(sub, "lineno", fn.lineno)))
        return found

    old_pairs = {(fn, nm) for fn, nm, _ in find_undef(t_old)}
    return [f"L{ln} {fn}(): 未定義変数 '{nm}'" for fn, nm, ln in find_undef(t_new) if (fn, nm) not in old_pairs]
