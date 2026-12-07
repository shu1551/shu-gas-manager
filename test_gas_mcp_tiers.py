#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_gas_mcp_tiers.py - ツール階層化（Core / Extended / Complete）と --read-only 4層防御の単体・結合テスト
"""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gas_mcp_server
import gas_mcp_tiers


@pytest.fixture(autouse=True)
def restore_mcp_runtime():
    """テスト終了時に MCP サーバーのツール構成・read-only 状態を必ず元へ戻す"""
    prev_config = gas_mcp_server.get_runtime_config()
    try:
        yield
    finally:
        # reload_tools テスト後も最新の TierConfig クラスで復元する
        restored = gas_mcp_tiers.TierConfig(
            tier=prev_config.tier,
            read_only=prev_config.read_only,
            domains=prev_config.domains,
            explicit_tier=prev_config.explicit_tier,
            list_tools=prev_config.list_tools,
        )
        gas_mcp_server.apply_runtime_config(restored)


def _active_tool_map():
    return {t.name: t for t in gas_mcp_server.mcp._tool_manager.list_tools()}


# ----------------------------------------------------------------
# 1. マニフェスト整合性・階層包含関係テスト
# ----------------------------------------------------------------

def test_manifest_matches_registered_tools():
    """マニフェストが全登録ツールを網羅し、不整合がないこと"""
    all_names = list(gas_mcp_server._INITIAL_TOOL_SNAPSHOT.keys())
    problems = gas_mcp_tiers.validate_manifest(all_names)
    assert problems == [], f"マニフェスト不整合: {problems}"
    assert len(all_names) in (61, 62)


def test_core_matches_legacy_core_constant():
    """core ティアが従来の CORE_MCP_TOOLS と完全一致すること"""
    manifest = gas_mcp_tiers.load_tier_manifest()
    core_in_manifest = {
        name for name, meta in manifest["tools"].items() if meta["tier"] == "core"
    }
    assert core_in_manifest == set(gas_mcp_server.CORE_MCP_TOOLS)
    assert len(core_in_manifest) == 13


def test_tier_cumulative_counts():
    """core < extended < complete の累積包含関係と件数が仕様通りであること"""
    all_names = list(gas_mcp_server._INITIAL_TOOL_SNAPSHOT.keys())
    has_optional = "add_channel" in all_names

    core_set = gas_mcp_tiers.resolve_allowed_tools(all_names, gas_mcp_tiers.TierConfig(tier="core"))
    ext_set = gas_mcp_tiers.resolve_allowed_tools(all_names, gas_mcp_tiers.TierConfig(tier="extended"))
    comp_set = gas_mcp_tiers.resolve_allowed_tools(all_names, gas_mcp_tiers.TierConfig(tier="complete"))

    assert len(core_set) == 13
    assert len(ext_set) == 34
    assert len(comp_set) == (62 if has_optional else 61)
    assert core_set < ext_set < comp_set


# ----------------------------------------------------------------
# 2. 設定解決優先順位・ドメイン絞り込み・後方互換テスト
# ----------------------------------------------------------------

def test_config_resolution_priority_and_legacy_env():
    """CLI > 新環境変数 > 旧環境変数 > デフォルトの優先順位を検証する"""
    # デフォルト
    cfg_def = gas_mcp_tiers.resolve_runtime_config(argv=[], environ={})
    assert cfg_def.tier == "core"
    assert cfg_def.read_only is False
    assert cfg_def.domains is None

    # 旧環境変数
    cfg_all = gas_mcp_tiers.resolve_runtime_config(argv=[], environ={"GAS_MCP_ALL_TOOLS": "1"})
    assert cfg_all.tier == "complete"

    cfg_ws_old = gas_mcp_tiers.resolve_runtime_config(argv=[], environ={"GAS_MCP_ONLY": "ws"})
    assert cfg_ws_old.domains == ("ws",)
    assert cfg_ws_old.explicit_tier is False

    # 新環境変数は旧環境変数より優先
    cfg_new_over_old = gas_mcp_tiers.resolve_runtime_config(
        argv=[],
        environ={
            "GAS_MCP_ALL_TOOLS": "1",
            "GAS_MCP_ONLY": "ws",
            "GAS_MCP_TOOL_TIER": "extended",
            "GAS_MCP_TOOLS": "gas,py",
            "GAS_MCP_READ_ONLY": "true",
        },
    )
    assert cfg_new_over_old.tier == "extended"
    assert cfg_new_over_old.domains == ("gas", "py")
    assert cfg_new_over_old.read_only is True
    assert cfg_new_over_old.explicit_tier is True

    # CLI は新環境変数より優先
    cfg_cli = gas_mcp_tiers.resolve_runtime_config(
        argv=["--tool-tier", "core", "--tools", "ws", "--read-only", "--list-tools"],
        environ={
            "GAS_MCP_TOOL_TIER": "complete",
            "GAS_MCP_TOOLS": "gas",
            "GAS_MCP_READ_ONLY": "0",
        },
    )
    assert cfg_cli.tier == "core"
    assert cfg_cli.domains == ("ws",)
    assert cfg_cli.read_only is True
    assert cfg_cli.explicit_tier is True
    assert cfg_cli.list_tools is True


def test_invalid_tier_or_domain_raises_value_error():
    """不正なティア・ドメイン指定で分かりやすい ValueError が出ること"""
    with pytest.raises(ValueError, match="無効なツール階層"):
        gas_mcp_tiers.resolve_runtime_config(argv=["--tool-tier", "unknown"], environ={})
    with pytest.raises(ValueError, match="無効なドメイン"):
        gas_mcp_tiers.resolve_runtime_config(argv=["--tools", "invalid_domain"], environ={})


def test_domain_filtering_without_explicit_tier_includes_all_tiers():
    """--tools のみ指定時は該当ドメインの全ティアが含まれ、--read-only と併用できること"""
    all_names = list(gas_mcp_server._INITIAL_TOOL_SNAPSHOT.keys())

    # --tools ws → 4本
    cfg_ws = gas_mcp_tiers.resolve_runtime_config(argv=["--tools", "ws"], environ={})
    assert gas_mcp_tiers.resolve_allowed_tools(all_names, cfg_ws) == {"ws_look", "ws_find", "ws_do", "ws_undo"}

    # --tools ws --read-only → 2本
    cfg_ws_ro = gas_mcp_tiers.resolve_runtime_config(argv=["--tools", "ws", "--read-only"], environ={})
    assert gas_mcp_tiers.resolve_allowed_tools(all_names, cfg_ws_ro) == {"ws_look", "ws_find"}

    # --tools py → 3本（complete にある py_* が空にならない）
    cfg_py = gas_mcp_tiers.resolve_runtime_config(argv=["--tools", "py"], environ={})
    assert gas_mcp_tiers.resolve_allowed_tools(all_names, cfg_py) == {"py_outline", "py_get_function", "py_patch_function"}

    # --tools py --read-only → 2本
    cfg_py_ro = gas_mcp_tiers.resolve_runtime_config(argv=["--tools", "py", "--read-only"], environ={})
    assert gas_mcp_tiers.resolve_allowed_tools(all_names, cfg_py_ro) == {"py_outline", "py_get_function"}


# ----------------------------------------------------------------
# 3. --read-only 4層防御テスト
# ----------------------------------------------------------------

def test_layer1_registry_exposure_in_read_only_modes(monkeypatch):
    """第1層: read-only 時の公開ツール数が各ティア期待値と一致し、書き込み系が除去されること"""
    monkeypatch.delenv("GAS_MCP_PY_FIX", raising=False)
    # core + read-only = 6本
    active_core_ro = gas_mcp_server.apply_runtime_config(
        gas_mcp_tiers.TierConfig(tier="core", read_only=True)
    )
    assert set(active_core_ro) == {"gas_shelf", "gas", "get_function", "reload_tools", "ws_look", "ws_find"}

    # extended + read-only = 21本
    active_ext_ro = gas_mcp_server.apply_runtime_config(
        gas_mcp_tiers.TierConfig(tier="extended", read_only=True)
    )
    assert len(active_ext_ro) == 21
    for blocked in ("patch_function", "deploy", "ws_do", "ws_undo", "patch_code", "push_project", "pull_project"):
        assert blocked not in active_ext_ro

    # complete + read-only = 32本
    active_comp_ro = gas_mcp_server.apply_runtime_config(
        gas_mcp_tiers.TierConfig(tier="complete", read_only=True)
    )
    assert len(active_comp_ro) == 32
    for blocked in ("delete_file", "delete_function", "delete_alias", "run_function", "py_patch_function", "add_channel"):
        assert blocked not in active_comp_ro


def test_layer2_tool_annotations():
    """第2層: MCP ToolAnnotations がアクセス区分と read-only 状態に応じて付与されること"""
    # 通常 complete モード
    gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="complete", read_only=False))
    tmap = _active_tool_map()
    assert tmap["get_function"].annotations.read_only_hint is True
    assert tmap["get_function"].annotations.destructive_hint is False
    assert tmap["patch_function"].annotations.read_only_hint is False
    assert tmap["patch_function"].annotations.destructive_hint is False
    assert tmap["delete_file"].annotations.read_only_hint is False
    assert tmap["delete_file"].annotations.destructive_hint is True
    assert tmap["gas"].annotations.read_only_hint is False

    # read-only モード時は mixed ツールも readOnlyHint=True になる
    gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="complete", read_only=True))
    tmap_ro = _active_tool_map()
    assert tmap_ro["gas"].annotations.read_only_hint is True
    assert tmap_ro["gas_shelf"].annotations.read_only_hint is True
    assert tmap_ro["gas_recipe"].annotations.read_only_hint is True


def test_layer3_direct_write_and_destructive_tools_blocked():
    """第3層: read-only 時に write / destructive ツールを直接呼んでも遮断され、クライアントに触れないこと"""
    gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="complete", read_only=True))

    with patch("gas_mcp_server.get_client", side_effect=AssertionError("get_client should not be called")), \
         patch("gas_mcp_server.get_ws", side_effect=AssertionError("get_ws should not be called")):
        for res in (
            gas_mcp_server.patch_function("proj", "Code", "fn", "a", "b"),
            gas_mcp_server.deploy("proj"),
            gas_mcp_server.ws_do(ask="テスト"),
            gas_mcp_server.ws_undo(),
            gas_mcp_server.delete_file("proj", "Code"),
            gas_mcp_server.py_patch_function("gas_client.py", "foo", "a", "b"),
        ):
            assert res.startswith("[READ-ONLY]"), res


def test_layer3_mixed_tools_argument_guards():
    """第3層: mixed 4ツールで書き込み指定は遮断され、gas_shelf(apply=None) は apply=False に強制されること"""
    gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="complete", read_only=True))

    mock_client = MagicMock()
    mock_client.gas_shelf.return_value = {"markdown_report": "preview ok"}
    mock_client.gas_recipe.return_value = {"markdown_report": "recipe preview"}
    mock_client.gas_scaffold.return_value = {"markdown_report": "scaffold preview"}
    mock_client.clean_dead.return_value = {"markdown_report": "clean_dead preview"}

    with patch("gas_mcp_server.get_client", return_value=mock_client):
        # 書き込み/デプロイ指定は遮断
        assert gas_mcp_server.gas_shelf("p", "文字替え", apply=True).startswith("[READ-ONLY]")
        assert gas_mcp_server.gas_shelf("p", "文字替え", deploy=True).startswith("[READ-ONLY]")
        assert gas_mcp_server.gas_recipe("p", apply=True).startswith("[READ-ONLY]")
        assert gas_mcp_server.gas_recipe("p", deploy=True).startswith("[READ-ONLY]")
        assert gas_mcp_server.gas_scaffold("p", apply=True).startswith("[READ-ONLY]")
        assert gas_mcp_server.gas_scaffold("p", deploy=True).startswith("[READ-ONLY]")
        assert gas_mcp_server.clean_dead("p", dry_run=False).startswith("[READ-ONLY]")
        assert gas_mcp_server.clean_dead("p", deploy=True).startswith("[READ-ONLY]")
        assert mock_client.gas_shelf.call_count == 0

        # gas_shelf(apply=None) は apply=False に強制ダウングレードされて実行される
        out_shelf = gas_mcp_server.gas_shelf("p", "文字を直す")
        assert out_shelf == "preview ok"
        assert mock_client.gas_shelf.call_args.kwargs["apply"] is False

        # プレビュー呼び出しは許可
        assert gas_mcp_server.gas_recipe("p", apply=False) == "recipe preview"
        assert gas_mcp_server.gas_scaffold("p", apply=False) == "scaffold preview"
        assert gas_mcp_server.clean_dead("p", dry_run=True) == "clean_dead preview"


def test_layer3_gas_dispatch_whitelist_in_read_only():
    """第3層: gas() 統合窓口が read-only 時にホワイトリストで安全に制御されること"""
    gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="core", read_only=True))

    # 書き込み系・実行系・未知コマンドは遮断
    blocked_cmds = [
        "patch proj Code a b",
        "patch-func proj Code fn a b",
        "add-func proj Code 'function x(){}'",
        "del-func proj Code fn",
        "batch proj '[]'",
        "replace proj Code 'code'",
        "add proj NewFile SERVER_JS",
        "delete proj OldFile",
        "push proj .",
        "pull proj .",
        "deploy proj",
        "run proj myFunc",
        "bench proj myFunc",
        "clean-runner proj",
        "restore proj bak1",
        "restore-version proj 1",
        "alias myname sid123",
        "del-alias myname",
        "skin proj linear",
        "clone-web https://example.com",
        "webapp proj",
        "py-patch file.py fn a b",
        "combo ask sid テスト",
        "combo look sid",
        "combo quick sid list",
        "combo push",
        "shelf proj テスト --apply",
        "shelf proj テスト --deploy",
        "recipe proj --apply",
        "scaffold proj --apply",
        "clean-dead proj --apply",
        "unknown-future-cmd arg1",
    ]
    with patch("gas_mcp_server.get_client", side_effect=AssertionError("blocked command must not call get_client")):
        for cmd in blocked_cmds:
            out = gas_mcp_server.gas(cmd)
            assert out.startswith("[READ-ONLY]"), f"遮断されるべきコマンドが通過: {cmd} -> {out}"

    # 読み取り系とプレビューのみ許可
    assert "gas 統合コマンド一覧" in gas_mcp_server.gas("help")
    assert "READ-ONLY" in gas_mcp_server.gas("tools")
    assert "gas combo 使い方" in gas_mcp_server.gas("combo help")

    mock_client = MagicMock()
    mock_client.list_files.return_value = [{"name": "Code", "type": "SERVER_JS", "length": 100}]
    mock_client.gas_shelf.return_value = {"markdown_report": "shelf dry ok"}
    with patch("gas_mcp_server.get_client", return_value=mock_client):
        assert "Code.SERVER_JS" in gas_mcp_server.gas("files proj")
        assert gas_mcp_server.gas("shelf proj 文字替え") == "shelf dry ok"
        assert mock_client.gas_shelf.call_args.kwargs["apply"] is False


def test_layer4_instructions_banner_toggles():
    """第4層: read-only 有効時に instructions に通知バナーが付き、解除すると戻ること"""
    gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="core", read_only=True))
    assert "[READ-ONLY モード有効]" in gas_mcp_server.mcp.instructions

    gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="core", read_only=False))
    assert "[READ-ONLY モード有効]" not in gas_mcp_server.mcp.instructions
    assert gas_mcp_server.mcp.instructions == gas_mcp_server.GAS_MANAGER_INSTRUCTIONS


def test_py_fix_hidden_unless_env(monkeypatch):
    """py_fix は既定で出さず、GAS_MCP_PY_FIX=1 のときだけ出ること"""
    monkeypatch.delenv("GAS_MCP_PY_FIX", raising=False)
    assert "py_fix" not in gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="core"))
    monkeypatch.setenv("GAS_MCP_PY_FIX", "1")
    assert "py_fix" in gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="core"))
    monkeypatch.delenv("GAS_MCP_PY_FIX")
    gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="core"))


# ----------------------------------------------------------------
# 4. CLI サブプロセス動作確認
# ----------------------------------------------------------------

_CLI_LIST_TOOLS_CASES = [
    (["--tool-tier", "core", "--list-tools"], "公開ツール数: 10 /", ["patch_function", "ws_do"], ["list_files", "py_fix"]),
    (["--tool-tier", "core", "--read-only", "--list-tools"], "公開ツール数: 6 /", ["get_function", "ws_look"], ["patch_function", "ws_do"]),
    (["--tool-tier", "extended", "--read-only", "--list-tools"], "公開ツール数: 21 /", ["diagnose", "list_files"], ["patch_code", "push_project"]),
    (["--tools", "ws", "--read-only", "--list-tools"], "公開ツール数: 2 /", ["ws_look", "ws_find"], ["ws_do", "get_function"]),
]


@pytest.fixture(scope="module")
def _cli_list_tools_outputs():
    """クリーン環境の1サブプロセスで全 CLI パターンの --list-tools 出力をまとめて取得する"""
    import json
    env = dict(os.environ)
    for k in ("GAS_MCP_ALL_TOOLS", "GAS_MCP_ONLY", "GAS_MCP_TOOL_TIER", "GAS_MCP_TOOLS", "GAS_MCP_READ_ONLY", "GAS_MCP_PY_FIX"):
        env.pop(k, None)
    cases_json = json.dumps([c[0] for c in _CLI_LIST_TOOLS_CASES])
    script = (
        "import json, os, sys\n"
        "sys.stdout.reconfigure(encoding='utf-8')\n"
        "import gas_mcp_server as s, gas_mcp_tiers as t\n"
        "cases = json.loads(sys.argv[1])\n"
        "out = []\n"
        "for argv in cases:\n"
        "    cfg = t.resolve_runtime_config(argv=argv, environ=os.environ)\n"
        "    active = s.apply_runtime_config(cfg)\n"
        "    out.append(t.format_tools_summary(active, s._INITIAL_TOOL_SNAPSHOT.keys(), cfg))\n"
        "print(json.dumps(out, ensure_ascii=False))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script, cases_json],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize(
    "case_idx,expected_count_str,expected_present,expected_absent",
    [(i, c[1], c[2], c[3]) for i, c in enumerate(_CLI_LIST_TOOLS_CASES)],
)
def test_cli_list_tools_subprocess(_cli_list_tools_outputs, case_idx, expected_count_str, expected_present, expected_absent):
    """CLI 引数指定で起動した --list-tools が期待通りの件数・ツール一覧を返すこと"""
    stdout = _cli_list_tools_outputs[case_idx]
    assert expected_count_str in stdout
    for name in expected_present:
        assert f"- {name} " in stdout
    for name in expected_absent:
        assert f"- {name} " not in stdout


# ----------------------------------------------------------------
# 5. エッジケース追加テスト（短縮フラグ・mixed Annotation・reload_tools）
# ----------------------------------------------------------------

def test_mixed_subcommands_block_short_and_force_flags():
    """read-only 時に mixed サブコマンドの短縮フラグ・強制フラグ・no-dry-run を遮断すること"""
    gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="core", read_only=True))

    with patch("gas_mcp_server.get_client", side_effect=AssertionError("blocked command must not call get_client")):
        for cmd in (
            "shelf p q -a",
            "shelf p q -d",
            "shelf p q --force",
            "clean-dead p --force",
            "clean-dead p -a",
            "recipe p --no-dry-run",
            "scaffold p -d",
        ):
            out = gas_mcp_server.gas(cmd)
            assert out.startswith("[READ-ONLY]"), f"遮断されるべきコマンドが通過: {cmd} -> {out}"


def test_mixed_tool_annotations_idempotent_false_in_read_only():
    """read-only 時の mixed ツールが readOnlyHint=True かつ idempotentHint=False になること"""
    gas_mcp_server.apply_runtime_config(gas_mcp_tiers.TierConfig(tier="complete", read_only=True))
    tmap = _active_tool_map()
    for name in ("gas", "gas_shelf", "gas_recipe", "gas_scaffold", "clean_dead"):
        assert tmap[name].annotations.read_only_hint is True
        assert tmap[name].annotations.destructive_hint is False
        assert tmap[name].annotations.idempotent_hint is False


def test_reload_tools_preserves_runtime_config_and_reapplies_policy():
    """reload_tools() 後も _RUNTIME_CONFIG の型・値とツールポリシー・read-only ガードが維持されること"""
    cfg = gas_mcp_tiers.TierConfig(tier="extended", read_only=True, domains=("gas",), explicit_tier=True)
    before_tools = set(gas_mcp_server.apply_runtime_config(cfg))

    msg = gas_mcp_server.reload_tools()
    assert msg.startswith("[SUCCESS]")

    cur = gas_mcp_server.get_runtime_config()
    assert isinstance(cur, gas_mcp_tiers.TierConfig)
    assert cur.tier == "extended"
    assert cur.read_only is True
    assert cur.domains == ("gas",)
    assert cur.explicit_tier is True

    after_tools = {t.name for t in gas_mcp_server.mcp._tool_manager.list_tools()}
    assert after_tools == before_tools
    assert "patch_code" not in after_tools
    assert "ws_look" not in after_tools
    assert gas_mcp_server.gas("push p .").startswith("[READ-ONLY]")
