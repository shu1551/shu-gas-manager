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


def test_guard_stops_hand_edits_and_installs_only_when_asked(tmp_path):
    """道具の .py を手で書き換える手だけを止める。読むだけ・写し・よそは通す（2026-12-25）。"""
    ps = str(gas_hooks.ROOT)
    unix, name = ps.replace("\\", "/"), gas_hooks.ROOT.name
    bash = lambda c: gas_hooks.hand_edit("Bash", {"command": c}, "C:/x")
    for c in (f"cd \"{unix}\"; py - <<'E'\np='gas_client.py'; open(p,'w').write('')\nE",
              f"cd \"$P/{name}\" && sed -i 's/a/b/' gas_client.py", f"cp /tmp/a.py \"{unix}/gas_client.py\"",
              f"py - <<'E'\nimport pathlib\npathlib.Path(r'{ps}/gas_client.py').write_text('x')\nE"):
        assert bash(c) == "gas_client.py", c
    for c in (f"cd \"{unix}\"; grep -n x gas_client.py > /tmp/o.txt", "cd /tmp && sed -i 's/a/b/' gas_client.py",
              f"cp \"{unix}/gas_client.py\" /tmp/keep/", f"echo x > C:/tmp/{name}/gas_client.py"):
        assert bash(c) == "", c
    why = gas_hooks.guard_reason({"tool_name": "Edit", "tool_input": {"file_path": ps + "/gas_client.py"}})
    assert "py_fix(edits=" in why
    p = tmp_path / "settings.json"
    pre = lambda: json.loads(p.read_text(encoding="utf-8"))["hooks"].get("PreToolUse")
    gas_hooks.install(p)
    assert pre() is None
    gas_hooks.install(p, guard=True)
    gas_hooks.install(p)
    assert len(pre()) == 1 and pre()[0]["hooks"][0]["command"].endswith(" guard")
    gas_hooks.install(p, remove=True)
    assert pre() is None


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


def test_build_ignores_app_notices(tmp_path):
    (tmp_path / "mod_io.py").write_text("def save_conf(path, key):\n    return 'ok'\n", encoding="utf-8")
    assert "(save_conf)" in gas_hooks.build("mod_io.py の save_conf を直して", root=tmp_path)
    ev = "<side-sessions-event>報告: mod_io.py の save_conf を直しました</side-sessions-event>"
    assert gas_hooks.build(ev, root=tmp_path) == ""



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
