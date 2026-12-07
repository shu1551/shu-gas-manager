"""py_fix（直す・構文の確かめ・読み直し・当たる試験を 1 回で）の試験。通信なし。"""
import gas_mcp_server as srv


def _setup(tmp_path):
    (tmp_path / "mod_a.py").write_bytes(b"def f():\r\n    return 1\r\n")
    (tmp_path / "test_mod_a.py").write_text("import mod_a\n", encoding="utf-8")
    (tmp_path / "other.py").write_text("x = 1\n", encoding="utf-8")
    calls = {"reload": 0, "tests": []}

    def reload_fn():
        calls["reload"] += 1
        return "[SUCCESS] reloaded"

    def run_tests(args):
        calls["tests"].append(list(args))
        return "[OK] 試験"
    return calls, reload_fn, run_tests


def test_fix_keeps_crlf_reloads_and_runs_only_related_tests(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    out = srv._py_fix_core([{"file": "mod_a.py", "old": "    return 1", "new": "    return 2\n    # 二"}],
                           root=tmp_path, reload_fn=rf, run_tests=rt)
    assert out.startswith("[OK]"), out
    assert (tmp_path / "mod_a.py").read_bytes() == "def f():\r\n    return 2\r\n    # 二\r\n".encode("utf-8")
    assert calls["reload"] == 1
    assert calls["tests"] == [["test_mod_a.py"]]


def test_miss_or_syntax_error_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    before = (tmp_path / "mod_a.py").read_bytes()
    out = srv._py_fix_core([{"file": "other.py", "old": "x = 1", "new": "x = 2"},
                            {"file": "mod_a.py", "old": "return 9", "new": "return 3"}],
                           root=tmp_path, reload_fn=rf, run_tests=rt)
    assert out.startswith("[NG]") and "0 か所" in out
    assert (tmp_path / "other.py").read_text(encoding="utf-8") == "x = 1\n"
    out = srv._py_fix_core([{"file": "mod_a.py", "old": "return 1", "new": "return (1"}],
                           root=tmp_path, reload_fn=rf, run_tests=rt)
    assert out.startswith("[NG]") and "構文" in out
    assert (tmp_path / "mod_a.py").read_bytes() == before
    assert calls["reload"] == 0 and calls["tests"] == []


def test_refuses_outside_root_and_bas(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    sub = tmp_path / "root"
    sub.mkdir()
    (tmp_path / "outside.py").write_text("a = 1\n", encoding="utf-8")
    (sub / "m.bas").write_text("x", encoding="utf-8")
    out = srv._py_fix_core([{"file": str(tmp_path / "outside.py"), "old": "a = 1", "new": "a = 2"},
                            {"file": "m.bas", "old": "x", "new": "y"}], root=sub)
    assert out.startswith("[NG]") and "外" in out and ".bas" in out


def test_undo_restores_and_removes_created(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    out = srv._py_fix_core([{"file": "other.py", "old": "x = 1", "new": "x = 5"},
                            {"file": "new_mod.py", "old": "", "new": "y = 1\n"}],
                           test="none", root=tmp_path, reload_fn=rf, run_tests=rt)
    assert out.startswith("[OK]") and (tmp_path / "new_mod.py").exists()
    out = srv._py_fix_core(undo=True, root=tmp_path, reload_fn=rf)
    assert out.startswith("[OK]")
    assert (tmp_path / "other.py").read_text(encoding="utf-8") == "x = 1\n"
    assert not (tmp_path / "new_mod.py").exists()


def test_mixed_line_endings_and_accurate_line_numbers(tmp_path, monkeypatch):
    """LF/CRLF 混在ファイルでも複数行マッチが成功し、行番号が 1 行目に潰れないこと"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    mixed = b"line1 = 1\r\nline2 = 2\r\n" + "".join(f"v{i} = {i}\n" for i in range(3, 25)).encode("utf-8")
    (tmp_path / "mixed.py").write_bytes(mixed)
    out = srv._py_fix_core(
        [{"file": "mixed.py", "old": "v20 = 20\nv21 = 21", "new": "v20 = 200\nv21 = 210"}],
        test="none", root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert out.startswith("[OK]"), out
    assert "20-21 行目" in out, out
    txt = (tmp_path / "mixed.py").read_text(encoding="utf-8")
    assert "v20 = 200\nv21 = 210" in txt


def test_combo_ui_parts_fragment_js_check_and_undo_template_sync(tmp_path, monkeypatch):
    """combo_ui_parts/*.js の <script> 分割断片が誤爆せず結合構文検査され、undo で生成テンプレートも元に戻ること"""
    import shutil
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    if shutil.which("node") is None:
        return
    ui_dir = tmp_path / "combo_ui_parts"
    ui_dir.mkdir()
    (ui_dir / "03_state_direct.js").write_text("<script>\n(function() {\n  var a = 1;\n", encoding="utf-8")
    (ui_dir / "04_actions_events.js").write_text("  var b = 2;\n", encoding="utf-8")
    (tmp_path / "gas_turbo_core.js").write_text("  var c = 3;\n", encoding="utf-8")
    (ui_dir / "05a_mymacro_runner.js").write_text("  var d = 4;\n", encoding="utf-8")
    (ui_dir / "05_mymacro_init.js").write_text("  var e = a + b + c + d;\n})();\n</script>\n</body>\n</html>\n", encoding="utf-8")
    (tmp_path / "build_combo_templates.py").write_text(
        "from pathlib import Path\n"
        "HERE = Path(__file__).resolve().parent\n"
        "def build_all():\n"
        "    s = (HERE / 'combo_ui_parts/03_state_direct.js').read_text(encoding='utf-8') + (HERE / 'combo_ui_parts/05_mymacro_init.js').read_text(encoding='utf-8')\n"
        "    (HERE / 'combo_sidebar_template.html').write_text(s, encoding='utf-8')\n",
        encoding="utf-8",
    )
    (tmp_path / "combo_sidebar_template.html").write_text("initial", encoding="utf-8")

    bad = srv._py_fix_core(
        [{"file": "combo_ui_parts/03_state_direct.js", "old": "  var a = 1;", "new": "  var a = (1;"}],
        test="none", root=tmp_path,
    )
    assert bad.startswith("[NG]") and "JS 構文が壊れる" in bad
    assert "var a = 1;" in (ui_dir / "03_state_direct.js").read_text(encoding="utf-8")

    ok = srv._py_fix_core(
        [{"file": "combo_ui_parts/03_state_direct.js", "old": "  var a = 1;", "new": "  var a = 99;"}],
        test="none", root=tmp_path,
    )
    assert ok.startswith("[OK]") and "テンプレート同期: 済み" in ok
    assert "var a = 99;" in (tmp_path / "combo_sidebar_template.html").read_text(encoding="utf-8")

    undone = srv._py_fix_core(undo=True, root=tmp_path)
    assert undone.startswith("[OK]") and "テンプレート同期: 済み" in undone
    assert "var a = 1;" in (tmp_path / "combo_sidebar_template.html").read_text(encoding="utf-8")
    assert "var a = 99;" not in (tmp_path / "combo_sidebar_template.html").read_text(encoding="utf-8")


def test_quoted_pytest_k_expression_is_unquoted(tmp_path, monkeypatch):
    """test='test_mod_a.py -k \"foo or bar\"' のクォートが剥がされて run_tests に渡ること"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    out = srv._py_fix_core(
        [{"file": "other.py", "old": "x = 1", "new": "x = 9"}],
        test='test_mod_a.py -k "foo or bar"',
        root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert out.startswith("[OK]")
    assert calls["tests"] == [["test_mod_a.py", "-k", "foo or bar"]]


