import importlib
import inspect
import json
import re
import sys

import pytest

import gas_hooks


def test_build_inserts_def_and_tests(tmp_path):
    (tmp_path / "mod.py").write_text(
        "def wrap_it(x):\n    return inner_one(x)\n\n\ndef inner_one(x):\n    return x + 1\n", encoding="utf-8")
    (tmp_path / "test_mod.py").write_text("def test_wrap():\n    assert wrap_it(1) == 2\n", encoding="utf-8")
    out = gas_hooks.build("wrap_it を直して", root=tmp_path)
    assert "[先回り]" in out and "wrap_it" in out and "inner_one" in out
    assert "test_mod.py:test_wrap" in out
    assert gas_hooks.build("表を整えて", root=tmp_path) == ""


def test_build_cuts_long_def_instead_of_dropping(tmp_path):
    body = "".join(f"    x{i} = '{'a' * 70}'\n" for i in range(55))
    (tmp_path / "big.py").write_text("def long_func_here():\n" + body, encoding="utf-8")
    out = gas_hooks.build("long_func_here を直して", root=tmp_path)
    assert "### big.py:L1-L56 (long_func_here)" in out and "続きは big.py:L" in out
    assert "省略" not in out and len(out) <= gas_hooks.LIMIT


def test_build_adds_one_test_sample_with_imports(tmp_path):
    (tmp_path / "mod.py").write_text("def wrap_it(x):\n    return x\n", encoding="utf-8")
    (tmp_path / "test_other.py").write_text("def test_other():\n    assert wrap_it(1) == 1\n", encoding="utf-8")
    (tmp_path / "test_mod.py").write_text(
        "import mod\n\n\ndef test_wrap_long():\n    v = 1\n    assert mod.wrap_it(v) == 1\n", encoding="utf-8")
    out = gas_hooks.build("wrap_it を直して", root=tmp_path)
    assert "当たる試験の 1 本" in out and "test_mod.py:L4-L6" in out
    assert "L1: import mod" in out and "L6:     assert mod.wrap_it(v) == 1" in out


def test_build_orders_by_prompt_and_prefers_named_file(tmp_path):
    (tmp_path / "a.py").write_text("def same_name():\n    return 1\n\n\ndef zeta_func():\n    return 2\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("def same_name():\n    return 3\n", encoding="utf-8")
    out = gas_hooks.build("zeta_func と b.py の same_name を直して", root=tmp_path)
    assert out.index("(zeta_func)") < out.index("(same_name)")
    assert "### b.py:L1-L2 (same_name)" in out and "a.py:L1-L2" not in out


def test_build_skips_other_tools_request(tmp_path):
    (tmp_path / "mod.py").write_text("def wrap_it(x):\n    return x\n", encoding="utf-8")
    assert gas_hooks.build("excel_hooks.py の wrap_it を直して", root=tmp_path) == ""
    assert gas_hooks.build("Excel マネージャーの wrap_it を直して", root=tmp_path) == ""
    assert "(wrap_it)" in gas_hooks.build("GAS マネージャーの mod.py の wrap_it を直して", root=tmp_path)


def test_mark_writes_sid(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abcdef1234")
    log = tmp_path / "t.jsonl"
    gas_hooks.mark("ask", log)
    rec = json.loads(log.read_text(encoding="utf-8"))
    assert rec["kind"] == "ask" and rec["sid"] == "abcdef12"


def test_install_is_idempotent_and_keeps_others(tmp_path):
    p = tmp_path / "settings.json"
    other = {"hooks": [{"type": "command", "command": "other.py"}]}
    p.write_text(json.dumps({"hooks": {"UserPromptSubmit": [other]}, "x": 1}), encoding="utf-8")
    gas_hooks.install(p)
    gas_hooks.install(p)
    d = json.loads(p.read_text(encoding="utf-8"))
    ups = d["hooks"]["UserPromptSubmit"]
    assert d["x"] == 1 and ups[0] == other and len(ups) == 2
    assert d["hooks"]["Stop"][0]["hooks"][0]["command"].endswith(" done")
    gas_hooks.install(p, remove=True)
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["hooks"]["UserPromptSubmit"] == [other] and "Stop" not in d["hooks"]


def test_install_skips_broken_json(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{broken", encoding="utf-8")
    out = gas_hooks.install(p)
    assert "settings.json が読めないので書きませんでした" in out
    assert p.read_text(encoding="utf-8") == "{broken"


def test_install_remove_without_settings_writes_nothing(tmp_path):
    p = tmp_path / "sub" / "settings.json"
    out = gas_hooks.install(p, remove=True)
    assert "登録はありませんでした" in out
    assert not p.parent.exists()


def test_install_readonly_settings_says_cannot_write(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text('{"model": "x"}', encoding="utf-8")
    p.chmod(0o444)
    try:
        out = gas_hooks.install(p)
    finally:
        p.chmod(0o644)
    assert "settings.json に書けませんでした" in out
    assert json.loads(p.read_text(encoding="utf-8")) == {"model": "x"}


def test_install_already_registered_writes_nothing(tmp_path):
    p = tmp_path / "settings.json"
    gas_hooks.install(p)
    before = p.read_text(encoding="utf-8")
    out = gas_hooks.install(p)
    assert "もう登録されています" in out
    assert p.read_text(encoding="utf-8") == before
    assert not (tmp_path / "settings.json.bak").exists()


def test_install_remove_without_our_hooks_writes_nothing(tmp_path):
    p = tmp_path / "settings.json"
    text = json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other"}]}]}})
    p.write_text(text, encoding="utf-8")
    out = gas_hooks.install(p, remove=True)
    assert "登録はありませんでした" in out
    assert p.read_text(encoding="utf-8") == text
    assert not (tmp_path / "settings.json.bak").exists()


def test_install_skips_wrong_shape(tmp_path):
    p = tmp_path / "settings.json"
    for text in ("[]", '{"hooks": []}'):
        p.write_text(text, encoding="utf-8")
        out = gas_hooks.install(p)
        assert "settings.json の形が違うので書きませんでした" in out
        assert p.read_text(encoding="utf-8") == text
        assert not (tmp_path / "settings.json.bak").exists()


# ---- 直しの先撃ち（下書きを写しに当て、足した試験と元の試験を本当に走らせて確かめる）----
MOD_IO = (
    "import json\nfrom pathlib import Path\n\n\n"
    "def save_conf(path: Path, key: str) -> str:\n"
    '    """設定に鍵を足す。"""\n'
    "    data = {}\n"
    "    if path.exists():\n"
    '        raw = path.read_text(encoding="utf-8")\n'
    '        data = json.loads(raw or "{}")\n'
    "    data[key] = True\n"
    '    path.write_text(json.dumps(data), encoding="utf-8")\n'
    '    return f"書きました: {path}"\n'
)
TEST_MOD_IO = (
    "import json\n\nimport mod_io\n\n\n"
    "def test_save_conf_adds_key(tmp_path):\n"
    '    p = tmp_path / "c.json"\n'
    '    p.write_text(json.dumps({"a": 1}), encoding="utf-8")\n'
    '    out = mod_io.save_conf(p, "b")\n'
    '    assert "書きました" in out\n'
)


MOD_NEST = (
    "import json\nfrom pathlib import Path\n\n\n"
    "def add_hook(path: Path, cmd: str) -> str:\n"
    '    """設定の hooks にコマンドを足す。"""\n'
    "    data = {}\n"
    "    if path.exists():\n"
    '        data = json.loads(path.read_text(encoding="utf-8") or "{}")\n'
    "        if not isinstance(data, dict):\n"
    '            return f"形が違います: {path}"\n'
    '    for e in ("Start", "Stop"):\n'
    '        for g in data.get("hooks", {}).get(e, []):\n'
    '            if cmd in [h.get("command") for h in g.get("hooks", [])]:\n'
    '                return f"もうあります: {path}"\n'
    '    data.setdefault("hooks", {}).setdefault("Start", []).append({"hooks": [{"command": cmd}]})\n'
    '    path.write_text(json.dumps(data), encoding="utf-8")\n'
    '    return f"足しました: {path}"\n'
)
TEST_MOD_NEST = (
    "import json\n\nimport mod_io\n\n\n"
    "def test_add_hook_adds(tmp_path):\n"
    '    p = tmp_path / "c.json"\n'
    '    p.write_text(json.dumps({"hooks": {"Stop": [{"hooks": []}]}}), encoding="utf-8")\n'
    '    out = mod_io.add_hook(p, "x.py")\n'
    '    assert "足しました" in out\n'
)


def _io_root(tmp_path, mod=MOD_IO, test=TEST_MOD_IO):
    root = tmp_path / "root"
    root.mkdir()
    (root / "mod_io.py").write_text(mod, encoding="utf-8")
    (root / "test_mod_io.py").write_text(test, encoding="utf-8")
    return root


def _run_draft(root, monkeypatch, out, fill=None, sample="test_save_conf_adds_key"):
    d = gas_hooks.take_draft(re.search(r'draft="(d[0-9a-f]+)"', out).group(1), fill, root=root)
    assert isinstance(d, dict), d
    for e in d["edits"]:
        p = root / e["path"]
        t = p.read_text(encoding="utf-8")
        for r in e["replacements"]:
            assert t.count(r["old"]) == 1
            t = t.replace(r["old"], r["new"])
        p.write_text(t, encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    for m in ("mod_io", "test_mod_io"):
        sys.modules.pop(m, None)
    importlib.invalidate_caches()
    try:
        tm = importlib.import_module("test_mod_io")
        for name in (sample, d["test_name"]):
            work = root.parent / name
            work.mkdir()
            fn = getattr(tm, name)
            with pytest.MonkeyPatch.context() as mp:
                fn(**{k: {"tmp_path": work, "monkeypatch": mp}[k] for k in inspect.signature(fn).parameters})
    finally:
        for m in ("mod_io", "test_mod_io"):
            sys.modules.pop(m, None)
    return d


@pytest.mark.parametrize("sit,say,slug", [
    ("c.json に書けないときは", "書けませんでした: {path}", "cannot_write"),
    ("c.json を読み込めないときは", "読めませんでした: {path}", "cannot_read"),
    ("JSON が壊れているときは", "壊れています: {path}", "broken_json"),
    ("中身の形が違うときは", "形が違います: {path}", "wrong_shape"),
])
def test_draft_full_kinds_pass_their_own_test(tmp_path, monkeypatch, sit, say, slug):
    root = _io_root(tmp_path)
    out = gas_hooks.build(f"mod_io.py の save_conf で、{sit}「{say}」と返す。試験も足す", root=root)
    assert out.startswith("[先撃ち]") and "### mod_io.py" not in out
    d = _run_draft(root, monkeypatch, out)
    assert d["test_name"] == f"test_save_conf_{slug}" and d["title"].startswith("mod_io save_conf: ")


def test_draft_shape_builds_nested_guard_from_how_it_reads(tmp_path, monkeypatch):
    root = _io_root(tmp_path, MOD_NEST, TEST_MOD_NEST)
    ask = "mod_io.py の add_hook で、hooks の中身の形が違うときは「形が違います: {path}」と返す。試験も足す"
    out = gas_hooks.build(ask, root=root)
    assert out.startswith("[先撃ち]") and "⟪" not in out and "直す所・試験・題まで" in out
    assert "直す所・題まで" in gas_hooks.build(ask.replace("。試験も足す", ""), root=root)
    _run_draft(root, monkeypatch, out, sample="test_add_hook_adds")
    src = (root / "mod_io.py").read_text(encoding="utf-8")
    assert 'for g in data.get("hooks", {}).get("Stop", [])' in src and src.count("isinstance(data, dict)") == 1
    assert 'json.dumps({"hooks": {"Start": [{"hooks": ["x"]}]}})' in (root / "test_mod_io.py").read_text(encoding="utf-8")


def test_title_keeps_period_inside_quote():
    p = "mod_io.py の save_conf で、書けないときは「書けません。」と返す。試験も足す"
    m = gas_hooks.FIX_RE.search(p)
    assert gas_hooks._title(p, m, "save_conf", "mod_io.py") == "mod_io save_conf: 書けないときは「書けません。」と返す"


def test_draft_hole_fill_then_learned(tmp_path, monkeypatch):
    root = _io_root(tmp_path)
    ask = "mod_io.py の save_conf で、鍵が長すぎるときは「鍵が長すぎます」と返す。試験も足す"
    out = gas_hooks.build(ask, root=root)
    assert out.startswith("[組みかけ]") and "⟪cond⟫" in out and "### mod_io.py" in out
    did = re.search(r'draft="(d[0-9a-f]+)"', out).group(1)
    assert "穴が残っています: cond" in gas_hooks.take_draft(did, None, root=root)
    fill = {"cond": "len(key) > 10", "call": 'mod_io.save_conf(p, "x" * 11)'}
    gas_hooks.learn(gas_hooks.take_draft(did, fill, root=root)["key"], fill, root=root)
    again = gas_hooks.build(ask, root=root)
    assert again.startswith("[先撃ち]") and "前に埋めた穴" in again
    _run_draft(root, monkeypatch, again)


def test_draft_empty_arg_builds_cond_and_call(tmp_path, monkeypatch):
    root = _io_root(tmp_path)
    out = gas_hooks.build("mod_io.py の save_conf で、鍵が空のときは「鍵がありません」と返す。試験も足す", root=root)
    assert out.startswith("[先撃ち]") and "⟪" not in out
    d = _run_draft(root, monkeypatch, out)
    assert d["test_name"] == "test_save_conf_empty_value"
    assert "if not key:" in (root / "mod_io.py").read_text(encoding="utf-8")
    assert 'mod_io.save_conf(p, "")' in (root / "test_mod_io.py").read_text(encoding="utf-8")
    out = gas_hooks.build("mod_io.py の save_conf で、色が空のときは「色がありません」と返す。試験も足す", root=_io_root(tmp_path / "b") if (tmp_path / "b").mkdir() is None else None)
    assert out.startswith("[組みかけ]")  # 引数に当たらない言葉は穴のまま


def test_draft_targets_func_in_the_saying_sentence(tmp_path):
    root = _io_root(tmp_path, MOD_IO + MOD_NEST.split("\n\n\n", 1)[1])
    ask = "背景: add_hook は別の話です。\nTask:\nmod_io.py の save_conf で、鍵が空のときは「鍵がありません」と返す"
    out = gas_hooks.build(ask, root=root)
    assert out.startswith("[先撃ち]") and "+    if not key:" in out and "save_conf: " in out
    p = root / "mod_io.py"
    p.write_text(p.read_text(encoding="utf-8").replace('    data = {}\n    if path.exists():\n        raw',
                                                      '    if not key:\n        return "鍵がありません"\n    data = {}\n    if path.exists():\n        raw'), encoding="utf-8")
    out = gas_hooks.build(ask, root=root)
    assert "[先撃ち]" not in out and "もう同じ守りがある" in (root / ".py_fix_misses.tsv").read_text(encoding="utf-8")


def test_draft_skips_questions_and_records_misses(tmp_path):
    root = _io_root(tmp_path)
    out = gas_hooks.build("mod_io.py の save_conf は、書けないときに「書けませんでした」と返す？", root=root)
    assert "[先撃ち]" not in out and "[組みかけ]" not in out and "(save_conf)" in out
    assert "問いの頼み" in (root / ".py_fix_misses.tsv").read_text(encoding="utf-8")
    ev = "<side-sessions-event>報告: mod_io.py の save_conf で、書けないときは「書けませんでした」と返す</side-sessions-event>"
    assert gas_hooks.build(ev, root=root) == ""


def test_after_draft_undoes_failed_tests_and_learns_fill(tmp_path):
    called = []
    d = {"id": "d0000", "key": "k", "fill": {"cond": "x"}, "title": "t"}
    res = gas_hooks.after_draft(d, "直しました\n[NG] 試験（1.0 秒）", root=tmp_path, undo=lambda: called.append(1))
    assert called == [1] and "下書きを戻しました" in res
    res = gas_hooks.after_draft(d, "[NG] 1 文字も書いていません", root=tmp_path, undo=lambda: called.append(2))
    assert called == [1] and "合いません" in res
    gas_hooks.after_draft(d, "[OK] 試験", root=tmp_path)
    assert json.loads((tmp_path / ".py_kata.json").read_text(encoding="utf-8"))["k"]["fill"] == {"cond": "x"}


def test_install_cannot_read(tmp_path, monkeypatch):
    p = tmp_path / "settings.json"
    other = {"hooks": [{"type": "command", "command": "other.py"}]}
    p.write_text(json.dumps({"hooks": {"UserPromptSubmit": [other]}, "x": 1}), encoding="utf-8")

    def _boom(*a, **k):
        raise OSError("読めない")
    monkeypatch.setattr("pathlib.Path.read_text", _boom)
    out = gas_hooks.install(p)
    assert "settings.json が読めないので書きませんでした" in out


def test_install_guard(tmp_path):
    p = tmp_path / "settings.json"
    other = {"hooks": [{"type": "command", "command": "other.py"}]}
    p.write_text(json.dumps({"hooks": {"UserPromptSubmit": [other]}, "x": 1}), encoding="utf-8")
    p.write_text(json.dumps({"hooks": {"UserPromptSubmit": [other], "Stop": other}}), encoding="utf-8")
    out = gas_hooks.install(p)
    assert "settings.json の形が違うので書きませんでした" in out
