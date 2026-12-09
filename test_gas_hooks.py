import json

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
