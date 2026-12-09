#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gas_mcp_tiers.py - gas-manager ツール階層化（Core / Extended / Complete）および --read-only 防御モジュール
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

MANIFEST_PATH = Path(__file__).resolve().parent / "gas_mcp_tool_tiers.json"
VALID_TIERS = ("core", "extended", "complete")
VALID_DOMAINS = ("gas", "ws", "py", "system")
VALID_ACCESS = ("read", "write", "destructive", "mixed")

READ_ONLY_BANNER = (
    "[READ-ONLY モード有効] 現在は読み取り専用モードで起動しています。\n"
    "コードの書き換え・デプロイ・シート編集・ファイル削除などの変更操作はすべて無効化されており、"
    "書き込み系ツールを呼び出しても [READ-ONLY] エラーで遮断されます。\n\n"
)

_MANIFEST_CACHE: dict[str, Any] | None = None


@dataclass(frozen=True)
class TierConfig:
    """MCP サーバーのツール公開・読み取り専用設定"""

    tier: str = "core"
    read_only: bool = False
    domains: tuple[str, ...] | None = None
    explicit_tier: bool = False
    list_tools: bool = False


def load_tier_manifest(path: Path | None = None, force_reload: bool = False) -> dict[str, Any]:
    """ツール階層マニフェスト JSON を読み込む（デフォルトはキャッシュ利用）"""
    global _MANIFEST_CACHE
    target_path = Path(path) if path is not None else MANIFEST_PATH
    if not force_reload and path is None and _MANIFEST_CACHE is not None:
        return _MANIFEST_CACHE
    data = json.loads(target_path.read_text(encoding="utf-8"))
    if path is None:
        _MANIFEST_CACHE = data
    return data


def validate_manifest(registered_tool_names: Iterable[str], manifest: dict[str, Any] | None = None) -> list[str]:
    """登録済みツール集合とマニフェストの整合性を検証し、問題点のリストを返す"""
    data = manifest if manifest is not None else load_tier_manifest()
    tools_map = data.get("tools", {})
    registered = set(registered_tool_names)
    problems: list[str] = []

    if not isinstance(tools_map, dict) or not tools_map:
        problems.append("マニフェストの 'tools' が空または辞書ではありません。")
        return problems

    for name in sorted(registered):
        if name not in tools_map:
            problems.append(f"登録済みツール '{name}' がマニフェストに未登録です。")

    for name, meta in tools_map.items():
        if not isinstance(meta, dict):
            problems.append(f"ツール '{name}' の定義が辞書ではありません。")
            continue
        tier = meta.get("tier")
        domain = meta.get("domain")
        access = meta.get("access")
        if tier not in VALID_TIERS:
            problems.append(f"ツール '{name}' の tier '{tier}' が不正です。")
        if domain not in VALID_DOMAINS:
            problems.append(f"ツール '{name}' の domain '{domain}' が不正です。")
        if access not in VALID_ACCESS:
            problems.append(f"ツール '{name}' の access '{access}' が不正です。")
        if not meta.get("optional", False) and name not in registered:
            problems.append(f"必須ツール '{name}' が MCP サーバーに登録されていません。")

    return problems


def _is_truthy(val: str | None) -> bool:
    """環境変数の真偽値文字列を判定する"""
    if val is None:
        return False
    return val.strip().lower() in ("1", "true", "yes", "on")


def _parse_domains(raw_values: list[str] | str | None) -> tuple[str, ...] | None:
    """--tools / GAS_MCP_TOOLS の値を正規化されたドメインタプルへ変換する"""
    if raw_values is None:
        return None
    items: list[str] = []
    if isinstance(raw_values, str):
        raw_list = [raw_values]
    else:
        raw_list = list(raw_values)
    for chunk in raw_list:
        for part in str(chunk).split(","):
            tok = part.strip().lower()
            if tok:
                items.append(tok)
    if not items:
        return None
    if "all" in items:
        return None
    invalid = [d for d in items if d not in VALID_DOMAINS]
    if invalid:
        raise ValueError(
            f"無効なドメイン指定です: {', '.join(invalid)} (有効値: {', '.join(VALID_DOMAINS)}, all)"
        )
    # 順序を保ちつつ重複除去
    seen: set[str] = set()
    unique: list[str] = []
    for d in items:
        if d not in seen:
            seen.add(d)
            unique.append(d)
    return tuple(unique)


def parse_cli_args(argv: list[str] | None = None) -> argparse.Namespace:
    """MCP サーバー起動用の CLI 引数を解析する"""
    parser = argparse.ArgumentParser(
        prog="gas_mcp_server.py",
        description="gas-manager MCP server",
        add_help=True,
    )
    parser.add_argument(
        "--tool-tier",
        dest="tool_tier",
        default=None,
        help="公開するツール階層 (core / extended / complete)",
    )
    parser.add_argument(
        "--tools",
        dest="tools",
        action="append",
        default=None,
        help="公開するドメインを限定 (gas, ws, py, system, all。カンマ区切り可)",
    )
    parser.add_argument(
        "--read-only",
        dest="read_only",
        action="store_true",
        default=False,
        help="読み取り専用モードで起動する",
    )
    parser.add_argument(
        "--list-tools",
        dest="list_tools",
        action="store_true",
        default=False,
        help="有効になるツール一覧を表示して終了する",
    )
    args, _unknown = parser.parse_known_args(argv if argv is not None else [])
    return args


def resolve_runtime_config(
    argv: list[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> TierConfig:
    """CLI 引数 > 新環境変数 > 旧環境変数 > デフォルトの優先順位で設定を解決する"""
    env = environ if environ is not None else os.environ
    args = parse_cli_args(argv)

    # 1. tier の決定
    explicit_tier = False
    raw_tier: str | None = None
    if args.tool_tier is not None and str(args.tool_tier).strip():
        raw_tier = str(args.tool_tier).strip().lower()
        explicit_tier = True
    elif env.get("GAS_MCP_TOOL_TIER", "").strip():
        raw_tier = env["GAS_MCP_TOOL_TIER"].strip().lower()
        explicit_tier = True
    elif _is_truthy(env.get("GAS_MCP_ALL_TOOLS")):
        raw_tier = "complete"
    else:
        raw_tier = "core"

    if raw_tier not in VALID_TIERS:
        raise ValueError(
            f"無効なツール階層指定です: '{raw_tier}' (有効値: {', '.join(VALID_TIERS)})"
        )

    # 2. domains の決定
    domains: tuple[str, ...] | None = None
    if args.tools:
        domains = _parse_domains(args.tools)
    elif env.get("GAS_MCP_TOOLS", "").strip():
        domains = _parse_domains(env["GAS_MCP_TOOLS"])
    elif env.get("GAS_MCP_ONLY", "").strip().lower() == "ws":
        domains = ("ws",)

    # 3. read_only の決定
    read_only = bool(args.read_only) or _is_truthy(env.get("GAS_MCP_READ_ONLY"))

    return TierConfig(
        tier=raw_tier,
        read_only=read_only,
        domains=domains,
        explicit_tier=explicit_tier,
        list_tools=bool(args.list_tools),
    )


def resolve_allowed_tools(
    registered_names: Iterable[str],
    config: TierConfig,
    manifest: dict[str, Any] | None = None,
) -> set[str]:
    """設定とマニフェストに基づいて公開を許可するツール名集合を返す"""
    data = manifest if manifest is not None else load_tier_manifest()
    tools_map = data.get("tools", {})
    tier_order = list(data.get("tier_order", VALID_TIERS))
    tier_rank = {name: idx for idx, name in enumerate(tier_order)}

    # --tools のみ指定（--tool-tier 未明示）時は、そのドメイン内の全ティアを許可する
    if config.domains is not None and not config.explicit_tier:
        max_rank = len(tier_order) - 1
    else:
        max_rank = tier_rank.get(config.tier, 0)

    allowed: set[str] = set()
    for name in registered_names:
        meta = tools_map.get(name)
        if meta is None:
            # 未知ツールは安全側へ倒す（read-only 時は常に除外、通常時は complete のみ許可）
            if not config.read_only and max_rank >= tier_rank.get("complete", 2) and config.domains is None:
                allowed.add(name)
            continue

        t_rank = tier_rank.get(meta.get("tier", "complete"), len(tier_order))
        if t_rank > max_rank:
            continue

        if config.domains is not None and meta.get("domain") not in config.domains:
            continue

        access = meta.get("access", "write")
        if config.read_only and access not in ("read", "mixed"):
            continue

        allowed.add(name)

    return allowed


def build_tool_annotations(
    tool_name: str,
    read_only: bool = False,
    manifest: dict[str, Any] | None = None,
) -> Any:
    """ツールの access 分類に応じた MCP ToolAnnotations を生成する"""
    try:
        from mcp.types import ToolAnnotations
    except Exception:
        return None

    data = manifest if manifest is not None else load_tier_manifest()
    meta = data.get("tools", {}).get(tool_name)
    access = meta.get("access", "write") if meta else "write"

    if access == "read":
        return ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
        )
    if access == "destructive":
        return ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=True,
            idempotentHint=False,
        )
    if access == "mixed":
        if read_only:
            return ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=False,
            )
        return ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
        )
    # write
    return ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
    )


def _update_server_instructions(mcp_server: Any, instructions_text: str) -> None:
    """mcp 1.x / 2.x 両対応でサーバーの instructions を更新する"""
    for attr in ("_lowlevel_server", "_mcp_server"):
        lowlevel = getattr(mcp_server, attr, None)
        if lowlevel is not None and hasattr(lowlevel, "instructions"):
            lowlevel.instructions = instructions_text


def apply_server_tool_policy(
    mcp_server: Any,
    config: TierConfig,
    all_tools_snapshot: Mapping[str, Any],
    base_instructions: str,
    manifest: dict[str, Any] | None = None,
) -> list[str]:
    """スナップショットからツール一覧を復元し、ティア・ドメイン・read-only ポリシーを適用する"""
    data = manifest if manifest is not None else load_tier_manifest()
    tool_mgr = mcp_server._tool_manager

    # 元のツール登録状態を復元してからポリシー適用（テストや再設定でもべき等に動く）
    if hasattr(tool_mgr, "_tools") and isinstance(tool_mgr._tools, dict):
        tool_mgr._tools.clear()
        tool_mgr._tools.update(all_tools_snapshot)

    registered_names = [t.name for t in tool_mgr.list_tools()]
    allowed = resolve_allowed_tools(registered_names, config, manifest=data)

    for name in registered_names:
        if name not in allowed:
            mcp_server.remove_tool(name)

    active_tools = list(tool_mgr.list_tools())
    for tool in active_tools:
        ann = build_tool_annotations(tool.name, read_only=config.read_only, manifest=data)
        if ann is not None:
            tool.annotations = ann

    new_instructions = (READ_ONLY_BANNER + base_instructions) if config.read_only else base_instructions
    _update_server_instructions(mcp_server, new_instructions)

    return [t.name for t in active_tools]


def check_tool_execution_allowed(
    tool_name: str,
    read_only: bool,
    manifest: dict[str, Any] | None = None,
) -> str | None:
    """第3層ガード: read-only モード時の直接ツール呼び出しを検証する"""
    if not read_only:
        return None
    data = manifest if manifest is not None else load_tier_manifest()
    meta = data.get("tools", {}).get(tool_name)
    if meta is None:
        return f"[READ-ONLY] 読み取り専用モードのため未分類ツール '{tool_name}' は実行できません。"
    access = meta.get("access", "write")
    if access not in ("read", "mixed"):
        return f"[READ-ONLY] 読み取り専用モードのため書き込み系ツール '{tool_name}' ({access}) は実行できません。"
    return None


def check_gas_subcommand_allowed(
    parts: list[str],
    read_only: bool,
    manifest: dict[str, Any] | None = None,
) -> str | None:
    """第3層ガード: read-only モード時の gas(command) サブコマンドをホワイトリスト検証する"""
    if not read_only or not parts:
        return None

    data = manifest if manifest is not None else load_tier_manifest()
    if not (isinstance(data, dict)
            and isinstance(data.get("gas_combo_read_only_actions", []), list)
            and isinstance(data.get("gas_mixed_subcommands", {}), dict)
            and all(
                isinstance(_v1, dict)
                and isinstance(_v1.get("forbidden_flags", []), list)
                for _v1 in data.get("gas_mixed_subcommands", {}).values())
            and isinstance(data.get("gas_read_only_subcommands", []), list)):
        return "[READ-ONLY] ティアの目録の形が違うので実行できません。"
    sub = parts[0].lower()

    if sub in set(data.get("gas_read_only_subcommands", [])):
        return None

    mixed_map = data.get("gas_mixed_subcommands", {})
    if sub in mixed_map:
        forbidden = set(mixed_map[sub].get("forbidden_flags", []))
        for tok in parts[1:]:
            flag_name = tok.split("=", 1)[0].lower()
            if flag_name in forbidden:
                return (
                    f"[READ-ONLY] 読み取り専用モードのため 'gas {sub}' に変更フラグ "
                    f"'{tok}' は指定できません（プレビュー/診断のみ実行可能です）。"
                )
        return None

    if sub == "combo":
        ro_actions = set(data.get("gas_combo_read_only_actions", ["help", "-h", "--help"]))
        if len(parts) < 2 or parts[1].lower() in ro_actions:
            return None
        return (
            f"[READ-ONLY] 読み取り専用モードのため 'gas combo {parts[1]}' は実行できません"
            "（combo help のみ許可）。"
        )

    return f"[READ-ONLY] 読み取り専用モードのためサブコマンド 'gas {sub}' は実行できません。"


def format_tools_summary(
    active_names: Iterable[str],
    all_names: Iterable[str],
    config: TierConfig,
    manifest: dict[str, Any] | None = None,
) -> str:
    """現在のツール階層・読み取り専用状態・有効ツール一覧を整形して返す"""
    data = manifest if manifest is not None else load_tier_manifest()
    tools_map = data.get("tools", {})
    active_list = list(active_names)
    all_list = list(all_names)

    domain_str = ", ".join(config.domains) if config.domains else "all"
    mode_str = "READ-ONLY (読み取り専用)" if config.read_only else "READ-WRITE (通常)"
    tier_note = config.tier
    if config.domains is not None and not config.explicit_tier:
        tier_note = f"{config.tier} (ドメイン指定により対象ドメイン内の全階層を展開)"

    lines = [
        "=== gas-manager MCP ツール構成 ===",
        f"階層 (Tier): {tier_note}",
        f"モード: {mode_str}",
        f"対象ドメイン: {domain_str}",
        f"公開ツール数: {len(active_list)} / 全登録 {len(all_list)} 本",
        "",
        "--- 有効ツール一覧 ---",
    ]
    for name in active_list:
        meta = tools_map.get(name, {})
        t_tier = meta.get("tier", "unknown")
        t_domain = meta.get("domain", "unknown")
        t_access = meta.get("access", "unknown")
        note = meta.get("read_only_note", "") if config.read_only else ""
        suffix = f" — {note}" if note else ""
        lines.append(f"- {name} [{t_tier} | {t_domain} | {t_access}]{suffix}")

    return "\n".join(lines)
