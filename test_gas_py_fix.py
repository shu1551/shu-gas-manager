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


def test_py_inspect_lists_tests_via_caller_when_no_direct_test(tmp_path):
    """直の試験が無い関数は、呼び元を試す試験を関連テストに出す（2026-12-09）。

    呼び元は一番外の関数（if の中の関数も）で数え、同じファイルの試験は呼び元ごとに全部数える。コメントの中の名前は数えない。
    """
    (tmp_path / "mod.py").write_text(
        "def inner():\n    return 1\n\n\n"
        "def outer():\n    def helper():\n        return inner()\n    return helper()\n\n\n"
        "if True:\n    def cond():\n        return inner()\n\n\n"
        "def noted():\n    # inner は呼ばない\n    return 2\n", encoding="utf-8")
    (tmp_path / "test_mod.py").write_text(
        "import mod\n\n\ndef test_outer():\n    assert mod.outer() == 1\n\n\n"
        "def test_cond():\n    assert mod.cond() == 1\n\n\n"
        "def test_noted():\n    assert mod.noted() == 2\n\n\n"
        "def test_other():\n    helper = 3\n    assert helper == 3\n", encoding="utf-8")
    out = srv._py_inspect_core(targets=["inner"], root=tmp_path)
    assert "関連テスト（2 件）" in out, out
    assert "test_mod.py（呼び元 outer・cond 経由・2件）" in out and "test_outer" in out and "test_cond" in out, out
    assert "test_noted" not in out and "test_other" not in out, out


def test_ai_turn_elapsed_restarts_after_idle_gap(monkeypatch):
    """呼び出しの間が 90 秒空いたら、経過と回数は次の頼みとして 0 から数える（2026-12-09）。"""
    t = [1000.0]
    monkeypatch.setattr("time.time", lambda: t[0])
    monkeypatch.setattr(srv, "_AI_TURN_STATE", {"start_ts": t[0], "last_ts": t[0], "inspect": 0, "fix": 0}, raising=False)
    srv._track_ai_turn("inspect")
    t[0] = 1035.0
    assert "経過 35s | inspect:1 / fix:1" in srv._track_ai_turn("fix")
    t[0] = 1035.0 + 121
    assert "経過 0s | inspect:1 / fix:0" in srv._track_ai_turn("inspect")


def test_ai_turn_counts_from_ask_mark(monkeypatch):
    """フックの「頼みを受けた」印があればそこから数え、90 秒考えても数え直さない（2026-12-09）。"""
    t = [2000.0]
    monkeypatch.setattr("time.time", lambda: t[0])
    monkeypatch.setattr(srv, "_AI_TURN_STATE", {"start_ts": t[0], "last_ts": t[0], "inspect": 0, "fix": 0}, raising=False)
    monkeypatch.setattr(srv, "_last_ask_ts", lambda: 1990.0)
    assert "経過 10s | inspect:1 / fix:0" in srv._track_ai_turn("inspect")
    t[0] = 2150.0
    assert "経過 160s | inspect:1 / fix:1" in srv._track_ai_turn("fix")
    monkeypatch.setattr(srv, "_last_ask_ts", lambda: 2200.0)
    t[0] = 2205.0
    assert "経過 5s | inspect:1 / fix:0" in srv._track_ai_turn("inspect")
    # 初めの呼び出しが頼みから 10 分を過ぎても、拾えた印から数える
    monkeypatch.setattr(srv, "_last_ask_ts", lambda: 2300.0)
    t[0] = 3000.0
    assert "経過 700s | inspect:1 / fix:0" in srv._track_ai_turn("inspect")


def test_last_ask_ts_skips_other_sessions(tmp_path, monkeypatch):
    """頼みの印は同じ会話の物だけを古くても拾う。sid の無い古い形の印は 10 分以内の物だけ（2026-12-09）。"""
    monkeypatch.setattr("time.time", lambda: 10000.0)
    p = tmp_path / "a.jsonl"
    p.write_text('{"ts": 8500.0, "kind": "ask", "sid": "aaaa"}\n{"ts": 9990.0, "kind": "ask", "sid": "bbbb"}\n'
                 '{"ts": 9995.0, "kind": "fix", "elapsed": 5}\n', encoding="utf-8")
    assert srv._last_ask_ts(p, "aaaa") == 8500.0
    assert srv._last_ask_ts(p, "bbbb") == 9990.0
    assert srv._last_ask_ts(p, "") is None
    q = tmp_path / "b.jsonl"
    q.write_text('{"ts": 8000.0, "kind": "ask"}\n', encoding="utf-8")
    assert srv._last_ask_ts(q, "aaaa") is None
    q.write_text('{"ts": 9970.0, "kind": "ask"}\n', encoding="utf-8")
    assert srv._last_ask_ts(q, "aaaa") == 9970.0
    q.write_text('{"ts": 8500.0, "kind": "ask", "sid": "aaaa"}\n{"ts": 8600.0, "kind": "ask"}\n', encoding="utf-8")
    assert srv._last_ask_ts(q, "aaaa") == 8500.0
    assert srv._last_ask_ts(tmp_path / "none.jsonl", "aaaa") is None


def test_no_undefined_names_in_tools():
    """道具の .py に定義されていない名前・構文の壊れが無い（呼ぶまで落ちないので全部まとめて見る・2026-12-11）。"""
    import subprocess
    from pathlib import Path
    import pytest
    cmd = srv._ruff_cmd()
    if not cmd:
        pytest.skip("ruff なし")
    here = Path(__file__).resolve().parent
    files = sorted(p.name for p in here.glob("*.py") if not p.name.startswith("_"))
    r = subprocess.run(cmd + ["check", "--isolated", "--no-cache", "--select", "F821,E9",
                              "--output-format", "concise", *files],
                       cwd=here, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stdout + r.stderr


def test_ruff_rows_split_lines_like_ruff(tmp_path):
    """改ページの字（x0c）がある本文でも Ruff と同じ行で数え、直した指摘も直した後の行番号で返す（2026-12-09）。"""
    import pytest
    if not srv._ruff_cmd():
        pytest.skip("ruff なし")
    cur = "a = 1\n\x0cb = 2\nimport os\nprint(y)\n"
    new, notes = srv._ruff_fix_changed_lines(tmp_path / "m.py", "x = 1\n", cur)
    assert new == "a = 1\n\x0cb = 2\nprint(y)\n", repr(new)
    assert any(n.startswith("Ruff が直した: L3 F401") for n in notes), notes
    assert any("未修正" in n and "L3 F821" in n for n in notes), notes


def test_ruff_edits_apply_in_ruff_order_and_skip_same_start(tmp_path, monkeypatch):
    """同じ所から始まる直しは Ruff と同じ順で当て、別の指摘の直しが同じ所から始まるなら当てない（2026-12-09）。"""
    import json as _j
    import subprocess as _sp

    def fake(diags):
        out = _j.dumps(diags).encode("utf-8")
        return lambda *a, **k: _sp.CompletedProcess(a, 0, out, b"")

    def edit(c0, c1, content):
        return {"location": {"row": 1, "column": c0}, "end_location": {"row": 1, "column": c1}, "content": content}

    def diag(code, edits):
        return {"code": code, "message": code, "location": {"row": 1, "column": 1},
                "end_location": {"row": 1, "column": 2}, "fix": {"applicability": "safe", "message": code, "edits": edits}}

    monkeypatch.setattr(srv, "_ruff_cmd", lambda: ["ruff"])
    monkeypatch.setattr(_sp, "run", fake([diag("X1", [edit(1, 1, "a"), edit(1, 2, "z")])]))
    new, _notes = srv._ruff_fix_changed_lines(tmp_path / "m.py", "y = 1\n", "x = 1\n")
    assert new == "az = 1\n", new
    monkeypatch.setattr(_sp, "run", fake([diag("X1", [edit(1, 1, "a")]), diag("X2", [edit(1, 2, "z")])]))
    new, notes = srv._ruff_fix_changed_lines(tmp_path / "m.py", "y = 1\n", "x = 1\n")
    assert new == "ax = 1\n", new
    assert any("未修正" in n and "L1 X2" in n for n in notes), notes


def test_publish_runs_full_tests_before_push(monkeypatch, tmp_path):
    """publish は全部の試験を通してから push する。落ちたら push せずに止める（2026-12-10 速さより質）。"""
    seen = []
    monkeypatch.setattr(srv, "_gas_dispatch", lambda c: seen.append(c) or "[OK] push 完了 (1.0 秒): main @ abc1234")
    out = srv._py_fix_then_publish("[OK] 直しました", "題")
    assert seen == ['publish --full --bg "題"'] and "全部の試験を通して push しました（abc1234）" in out, (seen, out)
    monkeypatch.setattr(srv, "_gas_dispatch", lambda c: "[OK] commit 済み (9.0 秒): main @ abc1234（1 ファイル）・push は裏で送っています")
    assert "push は裏で送っています（abc1234）" in srv._py_fix_then_publish("[OK] 直しました", "題")
    # 公開するときはおまかせの当たる試験を飛ばし、名指しの試験は回す
    assert [srv._py_fix_test_for(t, "題") for t in ("", "auto", "all")] == ["none", "none", "all"]
    assert srv._py_fix_test_for("", "") == ""
    monkeypatch.setattr(srv, "_gas_dispatch", lambda c: "[NG] 全部の試験\n1 failed")
    assert "[push せず]" in srv._py_fix_then_publish("[OK] 直しました", "題")
    monkeypatch.setattr(srv, "_gas_dispatch", lambda c: seen.append(c) or "[OK] push 完了 (1.0 秒): main @ abc1234")
    # 2 行目からは本文: Co-Authored-By などが題に混ざらない（2026-12-10・bd6ee32）
    seen.clear()
    out = srv._py_fix_then_publish("[OK] 直しました", "題の行\nCo-Authored-By: A <a@b.c>")
    parts = srv._split_gas_command(seen[0])
    assert parts[:3] == ["publish", "--full", "--bg"], parts
    assert srv._publish_commit_msg(parts[3:]) == "題の行\n\nCo-Authored-By: A <a@b.c>"
    assert "「題の行」を直して、全部の試験を通して push" in out, out
    assert srv._publish_commit_msg(["一行", "の題"]) == "一行 の題"
    assert srv._bg_test_note({"sha": "abc", "rc": 0, "test_rc": 0}) == ""
    assert srv._bg_test_note({"sha": "abc", "rc": 0, "test_rc": None}) == ""
    note = srv._bg_test_note({"sha": "abc", "rc": 0, "test_rc": 1, "test_tail": ["FAILED test_x.py::test_y", "1 failed"]})
    assert "abc" in note and "FAILED test_x.py::test_y" in note, note
    p = tmp_path / "bg.json"
    p.write_text('{"sha": "abc", "rc": 0, "test_rc": 1, "test_tail": ["1 failed"]}', encoding="utf-8")
    assert "1 failed" in srv._bg_publish_status_note(p)
    assert srv._bg_publish_status_note(tmp_path / "none.json") == ""
    p.write_text('{"sha": "abc", "rc": 1, "err": "rejected"}', encoding="utf-8")
    assert "裏の push が失敗" in srv._bg_publish_status_note(p)


def test_publish_watches_ci_in_background(monkeypatch, tmp_path):
    """push の後の CI は前で待たず裏で見張り、落ちたときだけ [注] を出す（2026-12-10）。"""
    started = []
    monkeypatch.setattr(srv, "_gas_dispatch", lambda c: "[OK] push 完了 (1.0 秒): main @ abc1234")
    monkeypatch.setattr(srv, "_start_ci_watch", lambda sha, root=None: started.append(sha) or True)
    out = srv._py_fix_then_publish("[OK] 直しました", "題")
    assert started == ["abc1234"] and "CI は裏で見張っています" in out, (started, out)
    monkeypatch.setattr(srv, "_start_ci_watch", lambda sha, root=None: False)
    assert "CI は裏で" not in srv._py_fix_then_publish("[OK] 直しました", "題")
    assert srv._bg_ci_note({"sha": "abc", "ci": None}) == ""
    assert srv._bg_ci_note({"sha": "abc", "ci": "success", "run": "9"}) == ""
    note = srv._bg_ci_note({"sha": "abc", "ci": "failure", "run": "9", "tail": ["FAILED test_x.py::test_y", "1 failed"]})
    assert "abc" in note and "FAILED test_x.py::test_y" in note and "gh run view 9 --log-failed" in note, note
    p = tmp_path / "ci.json"
    p.write_text('{"sha": "abc", "ci": "failure", "run": "9", "tail": ["1 failed"]}', encoding="utf-8")
    assert "1 failed" in srv._bg_ci_status_note(p)
    assert srv._bg_ci_status_note(tmp_path / "none.json") == ""
    assert srv._start_ci_watch("abc1234") is False  # 試験の中では裏を起こさない


def test_last_ask_ts_keeps_first_ask_until_done(tmp_path, monkeypatch):
    """頼みの途中の一言（ask）で数え直さず、終わりの印（done）の後の一番早い ask から数える（2026-12-09）。"""
    monkeypatch.setattr("time.time", lambda: 10000.0)
    p = tmp_path / "t.jsonl"
    p.write_text('{"ts": 9000.0, "kind": "ask", "sid": "aaaa"}\n{"ts": 9100.0, "kind": "done", "sid": "aaaa"}\n'
                 '{"ts": 9200.0, "kind": "ask", "sid": "aaaa"}\n{"ts": 9300.0, "kind": "fix", "elapsed": 100, "sid": "aaaa"}\n'
                 '{"ts": 9400.0, "kind": "ask", "sid": "aaaa"}\n{"ts": 9450.0, "kind": "done", "sid": "bbbb"}\n', encoding="utf-8")
    assert srv._last_ask_ts(p, "aaaa") == 9200.0
    assert srv._last_ask_ts(p, "bbbb") is None


def test_ruff_left_rows_follow_lines_after_ruff_fix(tmp_path):
    """Ruff が上の行を消したら、未修正の指摘は消した後の行番号で返す（2026-12-09）。"""
    import pytest
    if not srv._ruff_cmd():
        pytest.skip("ruff なし")
    new, notes = srv._ruff_fix_changed_lines(tmp_path / "m.py", "x = 1\n", "import os\nprint(y)\n")
    assert new == "print(y)\n", new
    left = [n for n in notes if "未修正" in n]
    assert left and "L1 F821" in left[0], notes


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


def test_run_shoots_a_script_after_the_fix(tmp_path):
    good, bad = tmp_path / "hi.py", tmp_path / "ng.py"
    good.write_text("import sys\nprint('ran', sys.argv[1:])\n", encoding="utf-8")
    bad.write_text("raise SystemExit(1)\n", encoding="utf-8")
    out = srv._py_fix_then_publish("使い方: x", "", f'"{good.as_posix()}" 1')
    assert "[OK] 試し撃ち hi.py" in out and "ran ['1']" in out and "使い方" not in out, out
    out = srv._py_fix_then_publish("[OK] 直しました", "", f'"{bad.as_posix()}"')
    assert "試し撃ちが通っていません" in out, out


def test_missing_import_is_added_and_missed_edit_resends_alone(tmp_path, monkeypatch):
    """足りない import は道具が足す。外れた 1 本だけ redo で送り直せる（2026-12-25）。"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    kw = {"test": "none", "root": tmp_path, "reload_fn": rf, "run_tests": rt}
    ng = srv._py_fix_core([{"file": "mod_a.py", "old": "return 1", "new": "return time.time()"},
                           {"file": "other.py", "old": "x = 7", "new": "x = 2"}], **kw)
    assert ng.startswith("[NG]") and "redo" in ng, ng
    ok = srv._py_fix_core([{"redo": 2, "old": "x = 1", "new": "x = 2"}], **kw)
    assert ok.startswith("[OK]") and "import time" in ok, ok
    assert (tmp_path / "mod_a.py").read_text(encoding="utf-8").startswith("import time\n")
    assert (tmp_path / "other.py").read_text(encoding="utf-8") == "x = 2\n"


def test_without_edits_runs_only_the_tests(tmp_path, monkeypatch):
    """直す物なしで test を渡すと試験だけ回す。書かない・読み直さない・前の直しの控えも残す（2026-12-24）。"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    kw = {"root": tmp_path, "reload_fn": rf, "run_tests": rt}
    srv._py_fix_core([{"file": "other.py", "old": "x = 1", "new": "x = 5"}], test="none", **kw)
    calls["reload"] = 0
    for edits in ("", [], "[]"):
        out = srv._py_fix_core(edits, test="all", **kw)
        assert out.startswith("[OK] 試験") and "何も直していません" in out and "undo" not in out, out
    srv._py_fix_core(test='test_mod_a.py -k "f or g"', **kw)
    srv._py_fix_batch_core([], test="all", **kw)
    assert calls == {"reload": 0, "tests": [[], [], [], ["test_mod_a.py", "-k", "f or g"], []]}
    assert srv._py_fix_core(test="all", root=tmp_path, run_tests=lambda a: "[NG] 試験").startswith("[NG]")
    for out in (srv._py_fix_core([], test="", **kw), srv._py_fix_core([], test="none", **kw)):
        assert out.startswith("使い方") and 'test="all"' in out, out
    assert srv._py_fix_batch_core([], test="auto", **kw).startswith("使い方: py_fix_batch") and len(calls["tests"]) == 5
    assert srv._py_fix_core(undo=True, root=tmp_path, reload_fn=rf).startswith("[OK]")
    assert (tmp_path / "other.py").read_text(encoding="utf-8") == "x = 1\n"


def test_tools_do_not_say_fixed_when_only_testing(monkeypatch):
    """窓口も、試験だけ・使い方だけのときは「直しました」と言わない。公開だけなら試験を二度回さない（2026-12-24）。"""
    ran, sent = [], []
    monkeypatch.setattr(srv, "_gas_dispatch", lambda c: sent.append(c) or "[OK] push 完了 (1.0 秒): main @ abc1234")
    for tool in (srv.py_fix, srv.py_fix_batch):
        for head in ("[OK] 試験\n3 passed", "[NG] 試験\n1 failed"):
            monkeypatch.setattr(srv, "_py_fix_run_tests", lambda a, h=head: ran.append(a) or h)
            out = tool(test="all")
            assert out.startswith(head) and "直しました" not in out and "push" not in out, out
        assert "直しました" not in tool()
    assert ran == [[]] * 4 and sent == []
    for tool in (srv.py_fix, srv.py_fix_batch):
        assert "push しました" in tool(publish="題", test="all")
    assert len(ran) == 4 and sent == ['publish --full --bg "題"'] * 2


def test_func_scoped_short_patch_and_publish_guard(tmp_path, monkeypatch):
    """func 指定で他関数の同一行と衝突せず1行置換でき、公開禁止語は書込前に即ブロックされること"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    (tmp_path / "multi.py").write_text(
        "def alpha():\n    val = 10\n    return val\n\ndef beta():\n    val = 10\n    return val\n",
        encoding="utf-8",
    )
    # func 未指定だと val = 10 が 2 か所あるため拒否される
    ambig = srv._py_fix_core([{"file": "multi.py", "old": "val = 10", "new": "val = 99"}], test="none", root=tmp_path)
    assert ambig.startswith("[NG]") and "2 か所" in ambig
    # func="beta" 指定なら beta 内だけが 1 行パッチで確実に書き換わる
    ok = srv._py_fix_core([{"file": "multi.py", "func": "beta", "old": "val = 10", "new": "val = 99"}], test="none", root=tmp_path, reload_fn=rf)
    assert ok.startswith("[OK]"), ok
    res_txt = (tmp_path / "multi.py").read_text(encoding="utf-8")
    assert "def alpha():\n    val = 10" in res_txt and "def beta():\n    val = 99" in res_txt

    # publish_check.py があるリポジトリでは公開禁止語を書込前（0.01秒）に弾くこと
    (tmp_path / "publish_check.py").write_text(
        "def check_text_problems(rel_path, text):\n"
        "    return ['禁止語エラー'] if 'FORBIDDEN_TOKEN' in text else []\n",
        encoding="utf-8",
    )
    blk = srv._py_fix_core([{"file": "other.py", "old": "x = 1", "new": "x = 'FORBIDDEN_TOKEN'"}], test="none", root=tmp_path)
    assert blk.startswith("[NG]") and "公開前検査" in blk
    assert (tmp_path / "other.py").read_text(encoding="utf-8") == "x = 1\n"


def test_line_edits_descending_insert_expect_first_and_near_miss(tmp_path, monkeypatch):
    """line_edits の複数降順適用・挿入のみ・expect_first 不一致・ニアミス±5行自動返却を検証する"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    src = "\n".join([
        "def alpha():",
        "    a = 1",
        "    b = 2",
        "    return a + b",
        "",
        "def beta():",
        "    x = 10",
        "    y = 20",
        "    return x + y",
        "",
        "def gamma():",
        "    z = 30",
        "    return z",
    ]) + "\n"
    (tmp_path / "sample.py").write_text(src, encoding="utf-8")

    # 複数箇所を昇順で渡しても降順適用されて行番号ズレが起きないこと＋挿入のみ (end_line = start_line - 1)
    ok = srv._py_fix_core(
        edits="",
        line_edits=[
            {"file": "sample.py", "start_line": 2, "end_line": 3, "expect_first": "a = 1", "new_text": "    a = 100\n    b = 200\n    c = 300"},
            {"file": "sample.py", "start_line": 7, "end_line": 7, "expect_first": "x = 10", "new_text": "    x = 999"},
            {"file": "sample.py", "start_line": 12, "end_line": 11, "new_text": "    # inserted"},
        ],
        test="none", root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert ok.startswith("[OK]"), ok
    out_txt = (tmp_path / "sample.py").read_text(encoding="utf-8")
    assert "    a = 100\n    b = 200\n    c = 300\n    return a + b" in out_txt
    assert "    x = 999\n    y = 20" in out_txt
    assert "def gamma():\n    # inserted\n    z = 30" in out_txt

    # expect_first 不一致時はエラー停止し、ニアミス箇所（行番号付き）が返ること
    bad_exp = srv._py_fix_core(
        edits="",
        line_edits=[{"file": "sample.py", "start_line": 1, "end_line": 1, "expect_first": "def beta(", "new_text": "def beta2():"}],
        test="none", root=tmp_path,
    )
    assert bad_exp.startswith("[NG]") and "expect_first 不一致" in bad_exp
    assert "最類似箇所" in bad_exp and "L7:" in bad_exp

    # 既存 old_text マッチ失敗時もニアミス（行番号付き前後5行）が自動返却されること
    bad_old = srv._py_fix_core(
        edits=[{"file": "sample.py", "old": "    x = 998\n    y = 20", "new": "    x = 0\n    y = 0"}],
        test="none", root=tmp_path,
    )
    assert bad_old.startswith("[NG]") and "0 か所" in bad_old
    assert "最類似箇所" in bad_old and "L8:" in bad_old


def test_large_replacement_guard_blocks_and_force_large_passes(tmp_path, monkeypatch):
    """40行以上の巨大置換が [巨大置換ガード] でブロックされ、force_large=True で通過すること"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    body_lines = [f"v{i} = {i}" for i in range(1, 51)]
    (tmp_path / "big.py").write_text("\n".join(body_lines) + "\n", encoding="utf-8")

    old_block = "\n".join(body_lines[:42])
    new_block = "\n".join(["v1 = 999"] + body_lines[1:42])

    # old_text 42行はデフォルトでブロック
    blocked = srv._py_fix_core(
        [{"file": "big.py", "old": old_block, "new": new_block}],
        test="none", root=tmp_path, reload_fn=rf,
    )
    assert blocked.startswith("[NG]") and "[巨大置換ガード]" in blocked and "42行" in blocked
    assert (tmp_path / "big.py").read_text(encoding="utf-8").startswith("v1 = 1\n")

    # line_edits で42行対象かつ変更率低い場合もブロック
    blocked_le = srv._py_fix_core(
        line_edits=[{"file": "big.py", "start_line": 1, "end_line": 42, "new_text": new_block}],
        test="none", root=tmp_path, reload_fn=rf,
    )
    assert blocked_le.startswith("[NG]") and "[巨大置換ガード]" in blocked_le

    # force_large=True なら通過する
    passed = srv._py_fix_core(
        [{"file": "big.py", "old": old_block, "new": new_block}],
        test="none", root=tmp_path, reload_fn=rf, force_large=True,
    )
    assert passed.startswith("[OK]"), passed
    assert (tmp_path / "big.py").read_text(encoding="utf-8").startswith("v1 = 999\n")


def test_py_fix_batch_multi_file_success_and_rollback(tmp_path, monkeypatch):
    """py_fix_batch で複数ファイル一括成功（1回リロード・1回テスト）と途中失敗時の全ロールバックを検証する"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    (tmp_path / "f1.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
    (tmp_path / "f2.py").write_text("c = 3\nd = 4\n", encoding="utf-8")
    (tmp_path / "test_f1.py").write_text("import f1\n", encoding="utf-8")

    # 1. 複数ファイル一括成功（replacements + line_edits 混在、リロード1回・テスト1回）
    ok = srv._py_fix_batch_core(
        edits=[
            {"path": "f1.py", "replacements": [{"old": "a = 1", "new": "a = 10"}]},
            {"path": "f2.py", "line_edits": [{"start_line": 2, "end_line": 2, "expect_first": "d = 4", "new_text": "d = 40"}]},
        ],
        test="auto", root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert ok.startswith("[OK]"), ok
    assert (tmp_path / "f1.py").read_text(encoding="utf-8") == "a = 10\nb = 2\n"
    assert (tmp_path / "f2.py").read_text(encoding="utf-8") == "c = 3\nd = 40\n"
    assert calls["reload"] == 1
    assert calls["tests"] == [["test_f1.py"]]

    # 2. 2ファイル目でマッチ失敗 → 1ファイル目も含めて一切書き換わらないこと（ニアミス付き）
    ng_match = srv._py_fix_batch_core(
        edits=[
            {"path": "f1.py", "replacements": [{"old": "a = 10", "new": "a = 999"}]},
            {"path": "f2.py", "replacements": [{"old": "d = 9999", "new": "d = 0"}]},
        ],
        test="auto", root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert ng_match.startswith("[NG]") and "f2.py" in ng_match and "最類似箇所" in ng_match
    assert (tmp_path / "f1.py").read_text(encoding="utf-8") == "a = 10\nb = 2\n"
    assert (tmp_path / "f2.py").read_text(encoding="utf-8") == "c = 3\nd = 40\n"
    assert calls["reload"] == 1

    # 3. 2ファイル目で構文エラー → 1ファイル目も含めて一切書き換わらないこと
    ng_syn = srv._py_fix_batch_core(
        edits=[
            {"path": "f1.py", "replacements": [{"old": "a = 10", "new": "a = 777"}]},
            {"path": "f2.py", "line_edits": [{"start_line": 1, "end_line": 1, "new_text": "c = ("}]},
        ],
        test="auto", root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert ng_syn.startswith("[NG]") and "構文" in ng_syn
    assert (tmp_path / "f1.py").read_text(encoding="utf-8") == "a = 10\nb = 2\n"
    assert (tmp_path / "f2.py").read_text(encoding="utf-8") == "c = 3\nd = 40\n"


def test_py_inspect_definitions_callers_and_tests(tmp_path):
    """py_inspect が定義（行番号付き・長大関数省略表示）・呼び出し元・関連テストを1回で返すこと"""
    long_body = "\n".join(f"    v{i} = {i}" for i in range(1, 25))
    (tmp_path / "core_mod.py").write_text(
        f"def target_fn(x):\n{long_body}\n    return x + v1\n\nclass HelperCls:\n    pass\n",
        encoding="utf-8",
    )
    (tmp_path / "caller_mod.py").write_text(
        "from core_mod import target_fn\n\ndef run():\n    return target_fn(5)\n",
        encoding="utf-8",
    )
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_core_sub.py").write_text(
        "import core_mod\n\ndef test_target_fn_basic():\n    assert core_mod.target_fn(1) == 2\n",
        encoding="utf-8",
    )
    (tmp_path / "test_root_core.py").write_text(
        "from core_mod import target_fn\n\ndef test_root_call():\n    assert target_fn(2) == 3\n",
        encoding="utf-8",
    )

    out = srv._py_inspect_core(
        targets=["target_fn", "HelperCls"],
        include_tests=True,
        max_lines_per_hit=10,
        root=tmp_path,
    )
    assert "## Target: target_fn" in out
    assert "### core_mod.py:L1-L26 (def target_fn)" in out
    assert "L1: def target_fn(x):" in out
    assert "続きは L11〜L26" in out
    assert "caller_mod.py:L4: return target_fn(5)" in out
    assert "test_root_core.py:L3 test_root_call" in out
    assert "tests/test_core_sub.py:L3 test_target_fn_basic" in out
    assert "## Target: HelperCls" in out
    assert "### core_mod.py:L28-L29 (class HelperCls)" in out



def test_py_inspect_filters_noise_and_outlines_nested_defs(tmp_path):
    """py_inspect がコメント行・自己定義内参照を除外し、長大関数の省略区間内 def 目次を付与すること"""
    (tmp_path / "mod.py").write_text(
        "\n".join([
            "def big_fn():",
            "    # big_fn 自身のコメント",
            "    a = 1",
            "    b = 2",
            "    c = 3",
            "    def _inner_helper():",
            "        return big_fn",
            "    return _inner_helper()",
            "# big_fn の外部コメント",
            "res = big_fn()",
        ]) + "\n",
        encoding="utf-8",
    )
    out = srv._py_inspect_core(targets=["big_fn"], include_tests=False, max_lines_per_hit=5, root=tmp_path)
    assert "内部定義: L6 def _inner_helper" in out
    assert "呼び出し元・参照箇所（1 件）" in out
    assert "mod.py:L10: res = big_fn()" in out
    assert "外部コメント" not in out


def test_py_fix_skips_reload_for_test_only_edits_and_indented_expect_first(tmp_path, monkeypatch):
    """テストファイルのみ修正時は不要な reload をスキップし、インデント付き expect_first も許容すること"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    out = srv._py_fix_core(
        [{"file": "test_mod_a.py", "old": "import mod_a", "new": "import mod_a  # edited"}],
        test="none", root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert out.startswith("[OK]"), out
    assert calls["reload"] == 0

    ok_ind = srv._py_fix_core(
        line_edits=[{"file": "mod_a.py", "start_line": 2, "end_line": 2, "expect_first": "    return 1", "new_text": "    return 42"}],
        test="none", root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert ok_ind.startswith("[OK]"), ok_ind
    assert calls["reload"] == 1





def test_py_inspect_range_and_keyword_extraction(tmp_path):
    """py_inspect が file:Lstart-Lend 行範囲指定と symbol@keyword ピンポイント抽出を1回で返すこと"""
    src_lines = [
        "def huge_func(x):",
        "    a = 1",
        "    b = 2",
        "    c = 3",
        "    d = 4",
        "    e = 5",
        "    special_token = x * 2",
        "    return special_token",
        "",
        "def other():",
        "    return 0",
    ]
    (tmp_path / "demo.py").write_text("\n".join(src_lines) + "\n", encoding="utf-8")
    out = srv._py_inspect_core(
        targets=["demo.py:L2-L4", "huge_func@special_token"],
        include_tests=False,
        root=tmp_path,
    )
    assert "## Range: demo.py:L2-L4" in out
    assert "L2:     a = 1" in out and "L4:     c = 3" in out and "L5:" not in out.split("## Target:")[0]
    assert "## Target: huge_func@special_token" in out
    assert "L7:     special_token = x * 2" in out


def test_py_inspect_range_of_missing_file_says_so(tmp_path):
    out = srv._py_inspect_core(targets=["no_file.py:L1-L5"], root=tmp_path)
    assert "ファイルがありません: no_file.py" in out, out


def test_py_inspect_missing_file_name_and_lines_say_so(tmp_path):
    (tmp_path / "mod_m.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    out = srv._py_inspect_core(targets=["no_file.py:alpha"], root=tmp_path)
    assert "ファイルがありません: no_file.py" in out and "return 1" not in out, out
    for rng in ("mod_m.py:L50-L60", "mod_m.py:L2-L1", "mod_m.py:L50"):
        out = srv._py_inspect_core(targets=[rng], root=tmp_path)
        assert "その行はありません: mod_m.py は全 2 行" in out, out


def test_detect_changed_top_defs_and_smart_server_test_selection(tmp_path):
    """gas_mcp_server.py の py_fix 領域のみの変更では test_gas_py_fix.py のみにスマート絞り込みされること"""
    for tf in ("test_gas_py_fix.py", "test_gas_ws_browser.py", "test_gas_mcp_tiers.py"):
        (tmp_path / tf).write_text("", encoding="utf-8")
    orig = "def _py_fix_core():\n    return 1\n\ndef other_fn():\n    return 2\n"
    new_pyfix = "def _py_fix_core():\n    return 99\n\ndef other_fn():\n    return 2\n"
    new_other = "def _py_fix_core():\n    return 1\n\ndef other_fn():\n    return 99\n"

    cf_pyfix = srv._detect_changed_top_defs(orig, new_pyfix)
    assert cf_pyfix == {"_py_fix_core"}
    assert srv._select_related_tests_for_paths(
        tmp_path, ["gas_mcp_server.py"], changed_funcs_map={"gas_mcp_server.py": cf_pyfix}
    ) == ["test_gas_py_fix.py"]

    cf_other = srv._detect_changed_top_defs(orig, new_other)
    assert cf_other == {"other_fn"}
    assert srv._select_related_tests_for_paths(
        tmp_path, ["gas_mcp_server.py"], changed_funcs_map={"gas_mcp_server.py": cf_other}
    ) == ["test_gas_py_fix.py", "test_gas_ws_browser.py", "test_gas_mcp_tiers.py"]


def test_select_related_tests_picks_test_gas_hooks_for_gas_hooks(tmp_path):
    """gas_hooks.py を直したら test_gas_hooks.py が当たる試験に選ばれること（2026-12-10）"""
    (tmp_path / "gas_hooks.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "test_gas_hooks.py").write_text("", encoding="utf-8")
    (tmp_path / "test_other.py").write_text("", encoding="utf-8")
    assert srv._select_related_tests_for_paths(tmp_path, ["gas_hooks.py"]) == ["test_gas_hooks.py"]


def test_py_inspect_budget_grouping_and_docstring_filter(tmp_path):
    """py_inspect が max_chars 上限・ファイル単位集約・docstring/長文定数ノイズ除外・include_callers=False を守ること"""
    (tmp_path / "src_mod.py").write_text(
        "\n".join([
            'HELP_TEXT = """',
            "target_sym は説明文の中",
            "target_sym は2行目",
            "target_sym は3行目",
            '"""',
            "def target_sym(x):",
            '    """target_sym の docstring"""',
            "    return x + 1",
            "",
            "def user_a():",
            "    return target_sym(1)",
            "",
            "def user_b():",
            "    return target_sym(2)",
            "",
            "def user_c():",
            "    return target_sym(3)",
        ]) + "\n",
        encoding="utf-8",
    )
    (tmp_path / "test_src_mod.py").write_text(
        "\n".join([
            "import src_mod",
            "def test_case_one():",
            "    assert src_mod.target_sym(1) == 2",
            "def test_case_two():",
            "    assert src_mod.target_sym(2) == 3",
        ]) + "\n",
        encoding="utf-8",
    )
    out = srv._py_inspect_core(targets=["target_sym"], root=tmp_path)
    # docstring や 3行定数リテラル内の出現はノイズ除外され、コード2件だけ集約表示される
    assert "呼び出し元・参照箇所（3 件）" in out
    assert "- src_mod.py (3件): L11: return target_sym(1) | L14: return target_sym(2) | L17: return target_sym(3)" in out
    assert "説明文の中" not in out
    # 関連テストは1ファイル1行に集約される
    assert "- test_src_mod.py (2件): L2 test_case_one, L4 test_case_two" in out

    # include_callers=False なら呼び出し元セクション自体を省く
    no_callers = srv._py_inspect_core(targets=["target_sym"], include_callers=False, include_tests=False, root=tmp_path)
    assert "呼び出し元" not in no_callers

    # max_chars を小さくすると上限内に安全に収まる
    capped = srv._py_inspect_core(targets=["target_sym", "user_a", "user_b"], max_chars=260, root=tmp_path)
    assert len(capped) <= 450 and "max_chars=260 上限" in capped


def test_line_edits_auto_snap_within_5_lines(tmp_path, monkeypatch):
    """expect_first が ±5行以内で一意ズレなら自動補正適用し、6行以上のズレは安全のためエラー停止すること"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    lines = [
        "def f1():",
        "    a = 1",
        "    unique_target_line = 10",
        "    b = 2",
        "    c = 3",
        "    d = 4",
        "    e = 5",
        "    far_target_line = 99",
    ]
    (tmp_path / "snap.py").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 実際は L3 にあるが start_line=6（+3行ズレ）指定 → ±5行以内かつ一意なので自動補正して成功
    ok = srv._py_fix_core(
        line_edits=[{"file": "snap.py", "start_line": 6, "end_line": 6, "expect_first": "unique_target_line = 10", "new_text": "    unique_target_line = 777"}],
        test="none", root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert ok.startswith("[OK]"), ok
    assert "自動行補正" in ok and "L6→L3" in ok
    assert "unique_target_line = 777" in (tmp_path / "snap.py").read_text(encoding="utf-8")

    # 実際は L8 にあるが start_line=1（-7行ズレ）→ ±5行外なので自動補正せずエラー停止
    ng = srv._py_fix_core(
        line_edits=[{"file": "snap.py", "start_line": 1, "end_line": 1, "expect_first": "far_target_line = 99", "new_text": "    far_target_line = 0"}],
        test="none", root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert ng.startswith("[NG]") and "expect_first 不一致" in ng


def test_py_fix_blocks_newly_undefined_name_before_write(tmp_path, monkeypatch):
    """代入行をうっかり消して NameError になる修正を書込前にブロックし、既存の動的変数は誤爆しないこと"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    (tmp_path / "safe_mod.py").write_text(
        "def run(x):\n    rel_paths = [x]\n    return len(rel_paths) + len(EXISTING_DYNAMIC)\n",
        encoding="utf-8",
    )
    # rel_paths の代入行を消すと書込前にブロックされる
    ng = srv._py_fix_core(
        line_edits=[{"file": "safe_mod.py", "start_line": 2, "end_line": 2, "expect_first": "rel_paths = [x]", "new_text": ""}],
        test="none", root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert ng.startswith("[NG]") and "未定義変数" in ng and "rel_paths" in ng
    assert "rel_paths = [x]" in (tmp_path / "safe_mod.py").read_text(encoding="utf-8")

    # 元々存在する動的変数 EXISTING_DYNAMIC がある関数の正常修正は誤爆しない
    ok = srv._py_fix_core(
        line_edits=[{"file": "safe_mod.py", "start_line": 2, "end_line": 2, "expect_first": "rel_paths = [x]", "new_text": "    rel_paths = [x, x]"}],
        test="none", root=tmp_path, reload_fn=rf, run_tests=rt,
    )
    assert ok.startswith("[OK]"), ok


def test_py_fix_rolls_back_on_reload_error_and_ws_smart_tests_and_append(tmp_path, monkeypatch):
    """reload_fn 例外時に全ロールバックされ、ws_do 変更時は ws 契約テスト選定、append=True で末尾追記できること"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    (tmp_path / "mod_r.py").write_text("x = 1\n", encoding="utf-8")

    def boom_reload():
        raise RuntimeError("reload failed")

    ng = srv._py_fix_core(
        [{"file": "mod_r.py", "old": "x = 1", "new": "x = 99"}],
        test="none", root=tmp_path, reload_fn=boom_reload,
    )
    assert ng.startswith("[NG]") and "ロールバック" in ng
    assert (tmp_path / "mod_r.py").read_text(encoding="utf-8") == "x = 1\n"

    ok_app = srv._py_fix_core(
        line_edits=[{"file": "mod_r.py", "append": True, "new_text": "y = 2"}],
        test="none", root=tmp_path,
    )
    assert ok_app.startswith("[OK]"), ok_app
    assert (tmp_path / "mod_r.py").read_text(encoding="utf-8") == "x = 1\ny = 2\n"

    for tf in ("test_gas_ws_167.py", "test_gas_ws_api.py", "test_gas_mcp_tiers.py"):
        (tmp_path / tf).write_text("", encoding="utf-8")
    picked = srv._select_related_tests_for_paths(
        tmp_path, ["gas_mcp_server.py"], changed_funcs_map={"gas_mcp_server.py": {"ws_do"}}
    )
    assert picked == ["test_gas_ws_167.py", "test_gas_ws_api.py", "test_gas_mcp_tiers.py"]


def test_expect_last_auto_snap_and_mismatch_context(tmp_path):
    """expect_last の ±5 行安全自動スナップと、不一致時の前後±3行コンテキスト提示を検証する。"""
    p = tmp_path / "mod.py"
    p.write_text(
        "def calc():\n"
        "    a = 1\n"
        "    b = 2\n"
        "    c = a + b\n"
        "    return c\n",
        encoding="utf-8",
    )
    # 1. end_line が 1 行ズレ（L4 指定だが expect_last は L5 の return c）→ 自動補正で成功
    out_ok = srv._py_fix_core(
        edits=[],
        line_edits=[{
            "file": "mod.py",
            "start_line": 2,
            "end_line": 4,
            "expect_first": "a = 1",
            "expect_last": "return c",
            "new_text": "    return 99",
        }],
        test="none",
        root=tmp_path,
        reload_fn=lambda: "ok",
    )
    assert out_ok.startswith("[OK]"), out_ok
    assert "終了行自動補正 L4→L5" in out_ok
    assert "return 99" in p.read_text(encoding="utf-8")

    # 2. expect_last が存在しない文字 → ブロックされ前後行プレビューが返る
    out_ng = srv._py_fix_core(
        edits=[],
        line_edits=[{
            "file": "mod.py",
            "start_line": 1,
            "end_line": 2,
            "expect_first": "def calc():",
            "expect_last": "nonexistent_line",
            "new_text": "def calc():\n    return 0",
        }],
        test="none",
        root=tmp_path,
        reload_fn=lambda: "ok",
    )
    assert out_ng.startswith("[NG]"), out_ng
    assert "expect_last 不一致" in out_ng
    assert ">> L2:" in out_ng


def test_multi_match_preview_and_batch_flat_normalization(tmp_path):
    """複数一致時のヒット箇所プレビューと py_fix_batch のフラット形式自動正規化を検証する。"""
    p = tmp_path / "dup.py"
    p.write_text(
        "def f1():\n"
        "    x = 10\n"
        "    return x\n"
        "\n"
        "def f2():\n"
        "    x = 10\n"
        "    return x + 1\n",
        encoding="utf-8",
    )
    # 1. 2か所一致時は L2 と L6 の前後文脈プレビューが返る
    out_dup = srv._py_fix_core(
        edits=[{"file": "dup.py", "old": "    x = 10", "new": "    x = 20"}],
        test="none",
        root=tmp_path,
        reload_fn=lambda: "ok",
    )
    assert out_dup.startswith("[NG]"), out_dup
    assert "2 か所" in out_dup
    assert "L2:" in out_dup and "L6:" in out_dup

    # 2. py_fix_batch にフラットな old/new を渡しても自動正規化されて成功する
    out_batch = srv._py_fix_batch_core(
        edits=[{"path": "dup.py", "old": "def f1():\n    x = 10", "new": "def f1():\n    x = 20"}],
        test="none",
        root=tmp_path,
        reload_fn=lambda: "ok",
    )
    assert out_batch.startswith("[OK]"), out_batch
    assert "x = 20" in p.read_text(encoding="utf-8")


def test_py_inspect_auto_finds_test_functions_without_files(tmp_path):
    """py_inspect が files 未指定・include_tests=False でも test_ 関数定義を自動発見すること。"""
    (tmp_path / "app.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text("def test_hello_case():\n    assert 1 == 1\n", encoding="utf-8")
    out = srv._py_inspect_core(
        targets=["test_hello_case"],
        include_tests=False,
        include_callers=False,
        root=tmp_path,
    )
    assert "test_app.py:L1-L2 (def test_hello_case)" in out
    assert "assert 1 == 1" in out



def test_undef_shows_imports_and_missing_test_fallback(tmp_path):
    """未定義変数ブロック時の import 併記と、存在しないテスト名指定の自動補正を検証する。"""
    p = tmp_path / "m.py"
    p.write_text("import json as js\n\ndef f():\n    return 1\n", encoding="utf-8")
    (tmp_path / "test_m.py").write_text("import m\ndef test_ok(): assert m.f() == 1\n", encoding="utf-8")

    # 1. 未定義変数ブロック時に import 一覧が併記される
    out_ng = srv._py_fix_core(
        edits=[{"file": "m.py", "old": "    return 1", "new": "    return json.dumps({})"}],
        test="none",
        root=tmp_path,
        reload_fn=lambda: "ok",
    )
    assert out_ng.startswith("[NG]") and "import json as js" in out_ng

    # 2. 存在しないテストファイル名が混ざっても除外して実行される
    ran = []
    out_ok = srv._py_fix_core(
        edits=[{"file": "m.py", "old": "    return 1", "new": "    return js.dumps({})"}],
        test="test_m.py test_nonexistent_xyz.py",
        root=tmp_path,
        reload_fn=lambda: "ok",
        run_tests=lambda args: (ran.append(list(args)), "[OK] 試験")[1],
    )
    assert out_ok.startswith("[OK]")
    assert "test_nonexistent_xyz.py" in out_ok
    assert ran == [["test_m.py"]]


def test_py_inspect_includes_import_summary_and_expands_lines(tmp_path):
    """py_inspect が import 1行サマリーを添付し、予算に余裕があれば 80 行超も1回で返すこと。"""
    body = "\n".join(f"    x_{i} = {i}" for i in range(100))
    (tmp_path / "big.py").write_text(f"import math as mt\n\ndef long_fn():\n{body}\n    return x_99\n", encoding="utf-8")
    out = srv._py_inspect_core(targets=["long_fn"], include_callers=False, include_tests=False, root=tmp_path)
    assert "[imports: import math as mt]" in out
    assert "return x_99" in out



def test_review_note_lists_callers_of_fixed_funcs(tmp_path):
    (tmp_path / "m.py").write_text("def f(x):\n    return x\n\n\ndef g():\n    return f(1)\n", encoding="utf-8")
    (tmp_path / "n.py").write_text("import m\n\nY = m.f(2)\n", encoding="utf-8")
    note = srv._py_fix_review_note("[OK] 直しました（1 ファイル）\n- m.py: 2 行目（+1 −1）", root=tmp_path)
    assert "f（m.py）" in note and "m.py:L6 return f(1)" in note and "n.py:L3 Y = m.f(2)" in note, note
    assert srv._py_fix_review_note("[OK] 直しました", root=tmp_path) == ""


def test_py_fix_symbol_edits_and_count_guard(tmp_path, monkeypatch):
    """名前で直す（差し替え・足す）と count（数が合えば全部・違えば場所を返して書かない。2026-12-10 Serena に学んだ）。"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    (tmp_path / "m.py").write_text(
        "def f(x):\n    return x\n\n\ndef g():\n    a = 1\n    b = 1\n    return f(a) + f(b)\n", encoding="utf-8")
    ok = srv._py_fix_batch_core([{"path": "m.py", "replacements": [
        {"symbol": "f", "body": "def f(x):\n    return x * 2\n"},
        {"after": "g", "body": "def h():\n    return g() + 1\n"},
        {"old": "= 1", "new": "= 2", "count": 2, "func": "g"}]}], test="none", root=tmp_path)
    assert ok.startswith("[OK]") and "名前で: f を差し替えた" in ok, ok
    txt = (tmp_path / "m.py").read_text(encoding="utf-8")
    assert "    return x * 2\n" in txt and "    a = 2\n    b = 2\n" in txt and "\n\n\ndef h():\n    return g() + 1\n" in txt, txt
    ng = srv._py_fix_core([{"file": "m.py", "old": "= 2", "new": "= 3", "count": 3}], test="none", root=tmp_path)
    assert ng.startswith("[NG]") and "2 か所（L6・L7）" in ng and "count の 3" in ng, ng


def test_py_fix_stops_when_callers_no_longer_fit(tmp_path, monkeypatch):
    """引数を足した・消した関数の呼び元が合わなくなるなら書かない（同じ回で呼び元も直せば通る・force で外せる。2026-12-10）。"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    (tmp_path / "m.py").write_text("def f(x):\n    return x\n", encoding="utf-8")
    (tmp_path / "n.py").write_text("import m\n\n\ndef use():\n    return m.f(1)\n", encoding="utf-8")
    ng = srv._py_fix_core([{"file": "m.py", "symbol": "f", "body": "def f(x, y):\n    return x + y\n"}],
                          test="none", root=tmp_path)
    assert ng.startswith("[NG]") and "呼び元と合わなくなる" in ng and "n.py:L5（use）" in ng and "y が渡っていない" in ng, ng
    assert (tmp_path / "m.py").read_text(encoding="utf-8") == "def f(x):\n    return x\n"
    ok = srv._py_fix_batch_core([
        {"path": "m.py", "symbol": "f", "body": "def f(x, y):\n    return x + y\n"},
        {"path": "n.py", "old": "m.f(1)", "new": "m.f(1, 2)"}], test="none", root=tmp_path)
    assert ok.startswith("[OK]"), ok
    ok2 = srv._py_fix_core([{"file": "m.py", "symbol": "f", "body": "def f(x, y, z=0):\n    return x + y + z\n"}],
                           test="none", root=tmp_path)
    assert ok2.startswith("[OK]") and "[呼び元] 引数が変わった" in ok2 and "呼び元 1 件はそのまま合う" in ok2, ok2
    gone = srv._py_fix_core([{"file": "m.py", "symbol": "f", "delete": True}], test="none", root=tmp_path)
    assert gone.startswith("[NG]") and "「f」はもう無い" in gone, gone
    forced = srv._py_fix_core([{"file": "m.py", "symbol": "f", "delete": True, "force": True}], test="none", root=tmp_path)
    assert forced.startswith("[OK]") and "force で進めた" in forced, forced


def test_py_inspect_outline_for_bare_file_target(tmp_path):
    """ファイル名だけを渡すと見取り図（クラス・関数と行の範囲）を返す（2026-12-10）。"""
    (tmp_path / "m.py").write_text(
        'def f(x):\n    """足す。"""\n    return x\n\n\nclass A:\n    def g(self):\n        return 1\n', encoding="utf-8")
    out = srv._py_inspect_core(targets=["m.py"], root=tmp_path)
    assert "## m.py の見取り図（全 8 行・関数 2・クラス 1）" in out and "L1-3 f — 足す。" in out and "  L7-8 A.g" in out, out


def test_py_inspect_searches_code_and_shows_enclosing_function(tmp_path):
    """定義の無い語と /正規表現/ はコードを探し、どの関数の中かと中身を返す（探してから読み直す往復を消す・2026-12-11）。"""
    (tmp_path / "mod_s.py").write_text(
        "def greet(name):\n    msg = 'こんにちは ' + name\n    return msg\n\n\ndef other():\n    return 0\n",
        encoding="utf-8")
    (tmp_path / "part.gs").write_text("function show() {\n  Logger.log('こんにちは');\n}\n", encoding="utf-8")
    long_body = "".join(f"    x{i} = {i}\n" for i in range(60))
    (tmp_path / "mod_l.py").write_text(f"def long_one():\n{long_body}    return 'needle'\n", encoding="utf-8")

    out = srv._py_inspect_core(targets=["こんにちは"], root=tmp_path)
    assert "（定義なし。本文を探しました: 2 件）" in out, out
    assert "mod_s.py — greet（L1-L3）" in out and "return msg" in out, out  # 短い関数は丸ごと
    assert "part.gs" in out and "def other" not in out, out

    # 文字列 1 つで渡した正規表現は、中のカンマで割らない
    out = srv._py_inspect_core(targets="/こんにち{1,2}は/", root=tmp_path)
    assert "## 検索: /こんにち{1,2}は/（2 件）" in out, out

    out = srv._py_inspect_core(targets=["/needle/"], root=tmp_path)
    assert "long_one（L1-L62）" in out and "L62> " in out and "x0 = 0" not in out, out  # 長い関数は当たりの前後だけ


def test_py_inspect_accepts_file_colon_name_and_module_dot_name(tmp_path):
    """「ファイル.py:関数名」「モジュール.関数名」でも定義が出る（前は「定義なし」で撃ち直しになった・2026-12-11）。"""
    (tmp_path / "mod_a.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (tmp_path / "mod_b.py").write_text("def run():\n    return 2\n", encoding="utf-8")
    for spec in ("mod_b.py:run", "mod_b.run"):
        out = srv._py_inspect_core(targets=[spec], include_tests=False, include_callers=False, root=tmp_path)
        assert "### mod_b.py:L1-L2 (def run)" in out and "mod_a.py" not in out, out


def test_py_inspect_returns_long_def_and_named_range_in_one_call(tmp_path):
    """長い関数と、名指しした行の範囲は、途中で切らずに 1 回で返す（2026-12-11）。"""
    body = "".join(f"    value_number_{i} = {i}  # 長めの説明の文を行の後ろに書いておく\n" for i in range(220))
    (tmp_path / "big.py").write_text(f"def big_fn():\n{body}    return 0\n", encoding="utf-8")
    out = srv._py_inspect_core(targets=["big_fn"], include_tests=False, include_callers=False, root=tmp_path)
    assert "L222:     return 0" in out and "続きは" not in out, out[-300:]
    rows = "".join(f"row_{i} = '{'あ' * 60}'\n" for i in range(300))
    (tmp_path / "rows.py").write_text(rows, encoding="utf-8")
    out = srv._py_inspect_core(targets=["rows.py:L1-L300"], root=tmp_path)
    assert "L300: row_299" in out and "続きは" not in out, out[-300:]
    short = "".join(f"    y{i} = {i}\n" for i in range(28))
    (tmp_path / "almost.py").write_text(f"def almost():\n{short}    return 1\n", encoding="utf-8")
    out = srv._py_inspect_core(targets=["almost"], include_tests=False, include_callers=False, max_chars=1775, root=tmp_path)
    assert "L30:     return 1" in out and "続きは" not in out, out  # 残りが数行なら出し切る


def test_py_fix_creates_new_file_from_content_and_edits_gitignore(tmp_path, monkeypatch):
    """{"file", "content"} で新しいファイルを作る。あるファイルは上書きせず、公開の一覧に無ければ一言添える（2026-12-11）。"""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    calls, rf, rt = _setup(tmp_path)
    (tmp_path / "publish_check.py").write_text('PUBLIC_FILES = ["mod_a.py"]\n', encoding="utf-8")
    (tmp_path / ".gitignore").write_text("a.txt\n", encoding="utf-8")
    out = srv._py_fix_batch_core([{"path": "new_tool.py", "content": "def hi():\n    return 'hi'\n"},
                                  {"path": ".gitignore", "old": "a.txt\n", "new": "a.txt\nb.txt\n"}],
                                 test="none", root=tmp_path, reload_fn=rf, run_tests=rt)
    assert out.startswith("[OK]"), out
    assert (tmp_path / "new_tool.py").read_text(encoding="utf-8") == "def hi():\n    return 'hi'\n"
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == "a.txt\nb.txt\n"
    assert "[公開の一覧に無い] new_tool.py" in out, out
    out = srv._py_fix_core([{"file": "mod_a.py", "content": "x = 1\n"}], root=tmp_path, reload_fn=rf, run_tests=rt)
    assert out.startswith("[NG]") and "もうあるファイルです" in out, out
    assert (tmp_path / "mod_a.py").read_bytes() == b"def f():\r\n    return 1\r\n"


def test_ai_turn_tracker_and_budget_warning():
    """_track_ai_turn が経過秒数・呼出回数を出力し、inspect>=4 で警告を出すこと。"""
    srv._track_ai_turn(reset=True)
    s1 = srv._track_ai_turn("inspect")
    assert "inspect:1 / fix:0" in s1 and "ターン過多注意" not in s1
    srv._track_ai_turn("inspect")
    srv._track_ai_turn("inspect")
    s4 = srv._track_ai_turn("inspect")
    assert "inspect:4 / fix:0" in s4 and "ターン過多注意" not in s4  # 読むのを急かさない（2026-12-10）
    srv._track_ai_turn(reset=True)

