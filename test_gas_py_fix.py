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
