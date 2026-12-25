"""py_symbols（名前で直す・呼び元を確かめる部品）の試験。通信なし（2026-12-10）。"""
import ast
import textwrap

import pytest

import py_symbols as ps

SRC = textwrap.dedent('''\
    import os


    def helper(a, b=1):
        """足す。"""
        return a + b


    class Box:
        """箱。"""

        def __init__(self, size):
            self.size = size

        # 大きさを返す
        @property
        def area(self):
            return self.size * self.size

        def grow(self, n):
            return Box(self.size + n)


    def run():
        return helper(1) + Box(2).grow(1).size
    ''')


def _write(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).write_text(textwrap.dedent(text), encoding="utf-8")


# ---------------------------------------------------------------- 名前で探す

def test_find_def_by_name_class_method_and_slash():
    tree = ast.parse(SRC)
    assert ps.find_def(tree, "helper").node.lineno == 4
    assert ps.find_def(tree, "Box.grow").qual == "Box.grow"
    assert ps.find_def(tree, "Box/grow").qual == "Box.grow"
    assert ps.find_def(tree, "grow").qual == "Box.grow"
    for spec in ("def helper", "helper()", "s.py:helper", "async def helper"):
        assert ps.find_def(tree, spec).qual == "helper", spec


def test_find_def_lists_candidates_and_near_names():
    src = "def f():\n    pass\n\n\nclass A:\n    def f(self):\n        pass\n\n\nclass B:\n    def f(self):\n        pass\n"
    tree = ast.parse(src)
    assert ps.find_def(tree, "f").qual == "f"  # モジュール直下が 1 つならそれ
    with pytest.raises(ps.SymbolEditError) as ei:
        ps.find_def(ast.parse(src.replace("def f():\n    pass\n\n\n", "", 1)), "f")
    assert "A.f（L" in str(ei.value) and "B.f（L" in str(ei.value)
    with pytest.raises(ps.SymbolEditError) as ei2:
        ps.find_def(tree, "Bx.f")
    assert "近い名前" in str(ei2.value) and "B.f" in str(ei2.value)


def test_def_char_span_covers_decorators():
    s, e = ps.def_char_span(SRC, "Box.area")
    assert SRC[s:e].startswith("    @property\n    def area") and SRC[s:e].endswith("self.size\n")


# ---------------------------------------------------------------- 名前で直す

def test_replace_def_keeps_indent_decorators_and_newlines():
    src = SRC.replace("\n", "\r\n")
    out, note = ps.replace_def(src, "Box.area", "def area(self):\n    return self.size ** 2\n", nl="\r\n")
    assert "    @property\r\n    def area(self):\r\n        return self.size ** 2\r\n" in out
    assert "# 大きさを返す" in out and "Box.area を差し替えた" in note
    ast.parse(out)
    out2, _ = ps.replace_def(SRC, "Box.area", "        @staticmethod\n        def area():\n            return 0\n")
    assert "    @staticmethod\n    def area():\n        return 0\n" in out2 and "@property" not in out2


def test_replace_def_refuses_elided_body_unless_forced():
    body = "def run():\n    # ... 既存のまま ...\n    return 0\n"
    with pytest.raises(ps.SymbolEditError, match="省いた印"):
        ps.replace_def(SRC, "run", body)
    with pytest.raises(ps.SymbolEditError, match="省いた印"):
        ps.replace_def(SRC, "run", "def run():\n    ...\n")
    out, _ = ps.replace_def(SRC, "run", body, force=True)
    assert "# ... 既存のまま ..." in out
    for mark in ("# (略)", "# 以下、元のコードと同じ", "# (既存の処理はそのまま)", "# rest of function unchanged"):
        with pytest.raises(ps.SymbolEditError, match="省いた印"):
            ps.replace_def(SRC, "run", f"def run():\n    {mark}\n    return 0\n")
    for plain in ("# 略称を正式名に直す", "# TODO: 省略可能な引数を足す", "# 以下の行を同じ形にそろえる",
                  "# the rest of the code handles errors"):
        ps.replace_def(SRC, "run", f"def run():\n    {plain}\n    return 1\n")  # ふつうのコメントは止めない
    ps.replace_def(SRC, "run", 'def run():\n    """例:\n    # ...\n    """\n    return 1\n')  # 文字列の中は見ない


def test_replace_def_keeps_string_contents_but_moves_docstrings():
    src = "class A:\n    def f(self):\n        return 1\n"
    body = ('def f(self):\n    """説明。\n\n    詳しく。\n    """\n'
            '    sql = """\nSELECT 1\n  FROM t\n"""\n    note = f"""\n{sql}\n"""\n    return sql + note\n')
    out, _ = ps.replace_def(src, "A.f", body)
    assert '        """説明。\n\n        詳しく。\n        """\n' in out, out
    assert '        sql = """\nSELECT 1\n  FROM t\n"""\n' in out, out
    assert '        note = f"""\n{sql}\n"""\n' in out, out
    ast.parse(out)


def test_replace_def_body_comments_replace_attached_comments():
    src = "x = 1\n\n\n# 古い説明\n@dec\ndef f():\n    return 1\n"
    out, _ = ps.replace_def(src, "f", "# 新しい説明\ndef f():\n    return 2\n")
    assert "# 古い説明" not in out and "# 新しい説明\n@dec\ndef f():\n    return 2\n" in out, out
    out2, _ = ps.replace_def(src, "f", "def f():\n    return 3\n")
    assert "# 古い説明\n@dec\ndef f():\n    return 3\n" in out2, out2


def test_lines_follow_ast_even_with_form_feed():
    src = "x = '\x0c'\n\n\ndef f():\n    return 1\n"
    out, _ = ps.replace_def(src, "f", "def f():\n    return 2\n")
    assert out == "x = '\x0c'\n\n\ndef f():\n    return 2\n", repr(out)


def test_replace_def_needs_exactly_one_def_and_valid_syntax():
    with pytest.raises(ps.SymbolEditError, match="1 つだけ"):
        ps.replace_def(SRC, "run", "def run():\n    return 1\n\n\ndef run():\n    return 2\n")
    with pytest.raises(ps.SymbolEditError, match="構文が壊れて"):
        ps.replace_def(SRC, "run", "def run(:\n    return 1\n")


def test_replace_def_notes_rename_and_small_change_in_long_body():
    long_src = "def big(x):\n" + "".join(f"    x += {i}\n" for i in range(40)) + "    return x\n"
    _out, note = ps.replace_def(long_src, "big", long_src.replace("x += 3\n", "x += 30\n"))
    assert "変わったのは 1 行" in note, note
    _out2, note2 = ps.replace_def(SRC, "helper", "def add(a, b=1):\n    return a + b\n")
    assert "helper → add" in note2, note2


def test_insert_after_and_before_use_pep8_blank_lines():
    out, note = ps.insert_near(SRC, "helper", "def twice(a):\n    return helper(a) * 2\n", "after")
    assert "    return a + b\n\n\ndef twice(a):\n    return helper(a) * 2\n\n\nclass Box:" in out, out
    assert "twice" in note
    out2, _ = ps.insert_near(SRC, "Box.__init__", "def shrink(self):\n    return self.size - 1\n", "after")
    assert "        self.size = size\n\n    def shrink(self):\n        return self.size - 1\n\n    # 大きさを返す" in out2, out2
    out3, _ = ps.insert_near(SRC, "Box.area", "def shrink(self):\n    return self.size - 1\n", "before")
    assert "        self.size = size\n\n    def shrink(self):\n        return self.size - 1\n\n    # 大きさを返す\n    @property" in out3, out3
    out4, _ = ps.insert_near("def a():\n    return 1", "a", "def b():\n    return 2\n", "after")
    assert out4 == "def a():\n    return 1\n\n\ndef b():\n    return 2\n"
    with pytest.raises(ps.SymbolEditError, match="もうあります"):
        ps.insert_near(SRC, "helper", "def run():\n    return 0\n", "after")


def test_delete_def_takes_attached_comment_and_trailing_blanks():
    out, note = ps.delete_def(SRC, "Box.area")
    assert "大きさを返す" not in out and "@property" not in out and "def area" not in out
    assert "        self.size = size\n\n    def grow(self, n):" in out, out
    assert "Box.area を消した" in note
    ast.parse(out)
    out2, _ = ps.delete_def(SRC, "run")
    assert out2.endswith("        return Box(self.size + n)\n"), out2


def test_delete_def_keeps_file_header_and_blank_lines_between_levels():
    src = ("# 見出し\ndef first():\n    return 1\n\n\nclass A:\n    def x(self):\n        return 1\n\n"
           "    def y(self):\n        return 2\n\n\ndef z():\n    return 3\n")
    out, _ = ps.delete_def(src, "first")
    assert out.startswith("# 見出し\nclass A:"), out
    out2, _ = ps.delete_def(src, "A.y")
    assert "        return 1\n\n\ndef z():" in out2, out2


def test_apply_symbol_edit_dispatches_and_explains():
    out, _ = ps.apply_symbol_edit(SRC, {"symbol": "helper", "body": "def helper(a, b=2):\n    return a - b\n"})
    assert "return a - b" in out
    out2, _ = ps.apply_symbol_edit(SRC, {"before": "run", "body": "X = 1\n"})
    assert "X = 1\n\n\ndef run" in out2, out2
    out3, _ = ps.apply_symbol_edit(SRC, {"symbol": "run", "delete": True})
    assert "def run" not in out3
    with pytest.raises(ps.SymbolEditError, match="body"):
        ps.apply_symbol_edit(SRC, {"symbol": "run"})
    assert ps.is_symbol_edit({"after": "x"}) and not ps.is_symbol_edit({"old": "a", "new": "b"})


# ---------------------------------------------------------------- 呼び元を確かめる

def test_check_callers_stops_new_required_arg_and_passes_defaults(tmp_path):
    _write(tmp_path, {
        "m.py": "def fetch(a):\n    return a\n",
        "n.py": "import m\n\n\ndef use():\n    return m.fetch(1)\n",
        "o.py": "from m import fetch as get_it\n\nY = get_it(a=2)\n",
    })
    old = (tmp_path / "m.py").read_text(encoding="utf-8")
    hard, _ = ps.check_callers(tmp_path, [("m.py", old, "def fetch(a, key):\n    return a\n")])
    assert len(hard) == 2, hard
    assert any("n.py:L5（use）" in h and "key が渡っていない" in h for h in hard), hard
    assert any("o.py:L3" in h for h in hard), hard
    hard2, soft2 = ps.check_callers(tmp_path, [("m.py", old, "def fetch(a, key=None):\n    return a\n")])
    assert hard2 == [] and any("呼び元 2 件はそのまま合う" in s for s in soft2), soft2
    assert ps.check_callers(tmp_path, [("m.py", old, old.replace("return a", "return a * 2"))]) == ([], [])


def test_check_callers_catches_renamed_keyword_and_respects_shadowing(tmp_path):
    _write(tmp_path, {
        "m.py": "def fetch(path, mode='r'):\n    return path\n\n\ndef caller(fetch=None):\n    return fetch(mode='w')\n",
        "n.py": "import m\n\nZ = m.fetch('a', mode='w')\n",
    })
    old = (tmp_path / "m.py").read_text(encoding="utf-8")
    new = old.replace("def fetch(path, mode='r')", "def fetch(path, how='r')")
    hard, _ = ps.check_callers(tmp_path, [("m.py", old, new)], overrides={"m.py": new})
    assert len(hard) == 1 and "n.py:L3" in hard[0] and "mode= という引数が無い" in hard[0], hard


def test_check_callers_stops_removed_name_still_imported(tmp_path):
    _write(tmp_path, {
        "m.py": "def fetch():\n    return 1\n\n\ndef gather():\n    return 2\n",
        "n.py": "from m import fetch\n\nTOOLS = ('gather',)\n",
    })
    old = (tmp_path / "m.py").read_text(encoding="utf-8")
    hard, _ = ps.check_callers(tmp_path, [("m.py", old, "def gather():\n    return 2\n")])
    assert len(hard) == 1 and "n.py:L1" in hard[0] and "「fetch」はもう無い" in hard[0], hard
    hard2, soft2 = ps.check_callers(tmp_path, [("m.py", old, "def fetch():\n    return 1\n")])
    assert hard2 == [] and any("消した「gather」" in s and "n.py:L3" in s for s in soft2), soft2


def test_check_callers_methods_self_is_sure_other_objects_are_maybe(tmp_path):
    _write(tmp_path, {"m.py": '''\
        class Box:
            def grow(self, n):
                return n

            def twice(self):
                return self.grow(2)


        def other(x):
            return x.grow(3)
        '''})
    old = (tmp_path / "m.py").read_text(encoding="utf-8")
    new = old.replace("def grow(self, n):", "def grow(self, n, step):")
    hard, soft = ps.check_callers(tmp_path, [("m.py", old, new)], overrides={"m.py": new})
    assert len(hard) == 1 and "m.py:L6（Box.twice）" in hard[0] and "step が渡っていない" in hard[0], hard
    assert any("合わないかもしれない" in s and "m.py:L10" in s for s in soft), soft


def test_check_callers_common_method_names_only_look_where_the_class_is(tmp_path):
    _write(tmp_path, {
        "m.py": "class Box:\n    def get(self, k):\n        return k\n\n    def use(self):\n        return self.get(1)\n",
        "n.py": "D = {}\nV = D.get(1)\n",
    })
    old = (tmp_path / "m.py").read_text(encoding="utf-8")
    new = old.replace("def get(self, k):", "def get(self, k, d):")
    hard, soft = ps.check_callers(tmp_path, [("m.py", old, new)], overrides={"m.py": new})
    assert len(hard) == 1 and "m.py:L6（Box.use）" in hard[0], hard
    assert not any("n.py" in s for s in soft), soft


def test_check_callers_method_kept_as_class_attribute_is_not_removed(tmp_path):
    _write(tmp_path, {"m.py": "class Box:\n    def grow(self):\n        return 1\n\n    def use(self):\n        return self.grow()\n"})
    old = (tmp_path / "m.py").read_text(encoding="utf-8")
    new = "def _grow(self):\n    return 1\n\n\nclass Box:\n    grow = _grow\n\n    def use(self):\n        return self.grow()\n"
    assert ps.check_callers(tmp_path, [("m.py", old, new)], overrides={"m.py": new})[0] == []


def test_check_callers_checks_class_construction_against_init(tmp_path):
    _write(tmp_path, {
        "m.py": "class Box:\n    def __init__(self, size):\n        self.size = size\n",
        "n.py": "from m import Box\n\nB = Box(3)\n",
    })
    old = (tmp_path / "m.py").read_text(encoding="utf-8")
    hard, _ = ps.check_callers(tmp_path, [("m.py", old, old.replace("(self, size)", "(self, size, color)"))])
    assert len(hard) == 1 and "n.py:L3" in hard[0] and "color が渡っていない" in hard[0], hard


def test_check_callers_ignores_calls_it_cannot_judge_and_uses_unwritten_texts(tmp_path):
    _write(tmp_path, {
        "m.py": "def fetch(a):\n    return a\n",
        "n.py": "import m\n\nargs = (1,)\nA = m.fetch(*args)\nB = m.fetch(**{'a': 1})\n",
        "o.py": "import m\n\nX = m.fetch(1)\n",
    })
    old = (tmp_path / "m.py").read_text(encoding="utf-8")
    new = "def fetch(a, b):\n    return a\n"
    hard, _ = ps.check_callers(tmp_path, [("m.py", old, new)])
    assert len(hard) == 1 and "o.py:L3" in hard[0], hard  # * と ** の呼び方は数えない
    hard2, _ = ps.check_callers(tmp_path, [("m.py", old, new)], overrides={"o.py": "import m\n\nX = m.fetch(1, 2)\n"})
    assert hard2 == [], hard2  # 同じ回で呼び元も直していれば止めない


def test_find_refs_sees_imports_in_functions_and_try_blocks(tmp_path):
    _write(tmp_path, {
        "m.py": "def fetch(a):\n    return a\n",
        "n.py": "try:\n    import m as mm\nexcept ImportError:\n    mm = None\n\n\ndef use():\n    return mm.fetch(1)\n",
        "test_m.py": "def test_x():\n    import m as srv\n    assert srv.fetch(1) == 1\n",
    })
    old = (tmp_path / "m.py").read_text(encoding="utf-8")
    hard, _ = ps.check_callers(tmp_path, [("m.py", old, "def fetch(a, b):\n    return a\n")])
    assert any("n.py:L8（use）" in h for h in hard) and any("test_m.py:L3（test_x）" in h for h in hard), hard


def test_hot_lines_follow_aliases_and_whole_words():
    src = "from m import fetch as get_it\nfetch_all = 1\nY = get_it(2)\nZ = m.fetch\n"
    assert ps._hot_lines(src, {"fetch"}) == [1, 3, 4]
    assert ps._hot_lines("a = 1\rb = fetch\n", {"fetch"}) is None  # \\r だけの改行は全部見る


def test_check_callers_follows_star_imports_and_reexports(tmp_path):
    """from X import * でつないだモジュール（Excel マネージャーの組み方）でも、取り込みの先の呼び元を見つける。"""
    _write(tmp_path, {
        "core.py": "def get_wb(path):\n    return path\n\n\ndef _hidden(a):\n    return a\n",
        "view.py": "from core import *  # noqa\n\n\ndef show():\n    return get_wb('a')\n",
        "mgr.py": "from core import *  # noqa\nfrom view import *  # noqa\nfrom core import _hidden\n",
        "test_mgr.py": "import mgr as vm\n\n\ndef test_x():\n    assert vm.get_wb('b') == 'b'\n    assert vm._hidden(1) == 1\n",
        "other.py": "from view import show\n\n\ndef get_wb(path, mode):\n    return path\n\n\ndef use():\n    return get_wb('c', 1) + show()\n",
    })
    old = (tmp_path / "core.py").read_text(encoding="utf-8")
    new = old.replace("def get_wb(path):", "def get_wb(path, mode):").replace("def _hidden(a):", "def _hidden(a, b):")
    for _ in range(2):  # 2 回目は、1 回目に覚えた文の区切りで、名前が出てくる最上位の文だけを読む
        ps._TREE_CACHE.clear()
        hard, _soft = ps.check_callers(tmp_path, [("core.py", old, new)])
        assert len(hard) == 3 and any("view.py:L5（show）" in h and "mode が渡っていない" in h for h in hard), hard
        assert any("test_mgr.py:L5（test_x）" in h for h in hard) and any("test_mgr.py:L6（test_x）" in h for h in hard), hard


def test_module_view_reads_only_statements_with_the_name_after_the_first_time():
    src = "import os\n\n\ndef a():\n    return 1\n\n\n@dec\ndef b():\n    return fetch(2)\n\n\nX = 3; Y = 4\n"
    hot = ps._hot_lines(src, {"fetch"})
    ps._TREE_CACHE.clear()
    ps._INFO_CACHE.clear()
    info, nodes = ps._module_view(src, hot)
    assert len(nodes) == 5 and info.spans == [(1, 1), (4, 5), (8, 10), (13, 13)]  # 1 回目は全部を読んで区切りを覚える
    ps._TREE_CACHE.clear()
    info2, nodes2 = ps._module_view(src, hot)
    assert info2 is info and [n.name for n in nodes2] == ["b"], nodes2
    assert nodes2[0].lineno == 9 and nodes2[0].decorator_list[0].lineno == 8 and nodes2[0].end_lineno == 10


# ---------------------------------------------------------------- 見直し・見取り図・未定義の名前

def test_review_note_marks_where_and_skips_other_objects(tmp_path):
    _write(tmp_path, {
        "m.py": "def grow(x):\n    return x\n\n\ndef g():\n    return grow(1)\n",
        "n.py": "import m\n\n\nclass Plant:\n    def grow(self):\n        return 0\n\n\ndef h(p):\n    p.grow()\n    return m.grow(2)\n",
    })
    note = ps.review_note("[OK] 直しました\n- m.py: 2 行目（+1 −1）", tmp_path)
    assert "grow（m.py）" in note and "呼び元 2 件" in note, note
    assert "m.py:L6 return grow(1)（g の中）" in note and "n.py:L11 return m.grow(2)（h の中）" in note, note
    assert "p.grow()" not in note, note
    assert ps.review_note("[OK] 直しました", tmp_path) == ""
    assert ps.review_note("[OK] 直しました\n- m.py: 5(−3) 行目（+0 −3）", tmp_path) == ""  # 消しただけの所


def test_review_note_skips_calls_inside_the_fixed_function(tmp_path):
    _write(tmp_path, {"r.py": "def walk(n):\n    return 0 if n == 0 else walk(n - 1)\n\n\ndef top():\n    return walk(3)\n"})
    note = ps.review_note("[OK] 直しました\n- r.py: 2 行目（+1 −1）", tmp_path)
    assert "呼び元 1 件" in note and "r.py:L6 return walk(3)（top の中）" in note and "walk(n - 1)" not in note, note


def test_outline_lists_defs_and_shrinks_to_fit():
    full = ps.outline(SRC, "s.py")
    assert "L4-6 helper — 足す。" in full and "  L12-13 Box.__init__" in full and "L9-21 class Box — 箱。" in full, full
    for cap in (len(full) - 1, 100, 85):
        out = ps.outline(SRC, "s.py", max_chars=cap)
        assert len(out) <= cap and "— 足す。" not in out, (cap, out)
    assert "class Box（中に 3）" in ps.outline(SRC, "s.py", max_chars=100)
    assert "…ほか" in ps.outline(SRC, "s.py", max_chars=85)


def test_missing_imports_are_added_and_helpers_ride_along():
    old = '"""doc"""\nimport os\n\n\ndef f():\n    return os.sep\n'
    new = old.replace("os.sep\n", "os.sep + str(time.time()) + str(Path('.')) + nope\n")
    got, added = ps.add_missing_imports(old, new)
    assert sorted(added) == ["from pathlib import Path", "import time"] and got.startswith('"""doc"""\nimport os\n')
    assert got.index("import time") < got.index("def f")
    assert [u.split("'")[1] for u in ps.undefined_names(old, got)] == ["nope"]
    out, _note = ps.replace_def(old, "f", "def f():\n    return g()\n\n\ndef g():\n    return 2\n")
    assert "def g():" in out and "return g()" in out


def test_expand_edits_opens_the_short_forms(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n\n\ndef f():\n    a = 1\n    b = 2\n    return a + b\n", encoding="utf-8")
    out, errs, _ = ps.expand_edits([
        {"file": "a.py", "start": "a = 1", "end": "b = 2", "new": "    a = b = 3"},
        {"file": "a.py", "after_line": "x = 1", "new": "y = 2"},
        {"file": "b.py", "after": "g", "from": "a.py:f", "replace": {"def f": "def h"}},
        {"file": "a.py", "start": "nothing", "new": ""}], tmp_path)
    assert out[0]["old"] == "    a = 1\n    b = 2" and out[0]["line"] == 5
    assert out[1]["new"] == "x = 1\ny = 2" and out[2]["body"].startswith("def h():\n    a = 1")
    assert len(errs) == 1 and errs[0].startswith("4 本目")


def test_undefined_names_reports_only_new_ones():
    old = "import os\n\n\ndef f():\n    return os.sep\n"
    new = "import os\n\n\ndef f():\n    return os.sep + missing_name\n"
    assert ps.undefined_names(old, new) == ["L5 f(): 未定義変数 'missing_name'"]
    assert ps.undefined_names(old, old) == []
