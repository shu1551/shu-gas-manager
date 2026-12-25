#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gas_mcp_server.py - ガスマネージャー (gas-manager) MCP サーバー
Google Apps Script (GAS) を AI から直接読み書き・ピンポイント差分置換するための MCP ツール群
"""

import sys
import os
import re
import shlex
import time
import json
from pathlib import Path

# 自モジュールのパスを通す
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

try:
    from mcp.server.fastmcp import FastMCP          # mcp 1.x
except ImportError:
    from mcp.server.mcpserver import MCPServer as FastMCP   # mcp 2.x（FastMCP が MCPServer に改名された）
# 直しの道具は会話の始めから読み込ませる（後読みだと毎回 1 ターン目が ToolSearch に消える）
import inspect as _inspect_meta
_ALWAYS_LOAD = ({"meta": {"anthropic/alwaysLoad": True}}
                if "meta" in _inspect_meta.signature(FastMCP.tool).parameters else {})
try:
    import gas_local_extras
except ImportError:
    gas_local_extras = None

from gas_client import GasClient
import gas_mcp_tiers

import functools

GAS_MANAGER_INSTRUCTIONS = (
    "秀GASマネージャー（gas-manager）。シート・文書は ws_look / ws_find / ws_do / ws_undo（控え・検算・前→後付き、ws_undo で戻せる）。"
    "相手は target（ID・URL・名前）、シートは sheet で毎回名指しする。\n"
    "見る・答える → ws_look(target, sheet, range='A1:Z60')（中身＋ブック全体の健診＝気づき）。根拠の番地・内訳・割合と、キャンセル/表記ゆれ/ずれ反映値も添える。前の手の後の数は読み直してから答える。\n"
    "直す・作る・整える・集計 → ws_look の実物（列値・範囲）から ops=[{\"shelf\":…,引数}] を組み ws_do(ops, sheet) で撃つ。"
    "札は ws_find、棚に無い設定は shelf='api'（batchUpdate）、それも無ければ shelf='script'（ss と sheet が使え、他シートも触るなら sheets に並べる。今シートのみ読み書き・消す手/時刻/他シート不使用の本文はPC実行→1回書込で1秒台）。"
    "定型・掃除・まとめ棚のように頼みがそのまま棚に決まる時は ws_do(ask='頼みの文そのまま', sheet) 1回可（撃てない所は組みかけ ops を返す）。\n"
    "人判断が要る物（どちらを残す・消す）は番地で聞く。撃った後は検算・前→後を読み、違えば ws_undo で戻す。報告は要点 3〜5 行（直した番地・検算・気づき）。"
    "「直して」「整えて」は崩れ（文字数・和暦・全角・表記ゆれ）も直し前→後を返す。消さない手は即撃つ。消す/上書きの ok=True は場所名指しか「消してよい」と言われた時のみ。"
    "頭は呼出AI自身（別AIは呼ばない）。マイマクロは shelf([{shelf:'...'}, ...]) で束ねられ、gas('combo quick <id> list|run <名>') で操作。健全性は gas('ws-check')・外れ集計は gas('ws-misses')。\n"
    "GASコード修正の1手目は gas_shelf(project, query=頼み文そのまま) のみ（E01は文字替え・対象削除対応、E01/E02はapply省略で即反映、Web画面修正は deploy=True。search_code等で先探ししない）。"
    "Webアプリ確認は /dev の番地（最新が即動く・デプロイ不要）。返事に /dev があれば添える（本番 /exec は裏で反映）。"
    "返事が[完了]なら読み直さず1行20文字以内で即答（例: コード doGet(L143) を変更しました。）。構文検査・裏送り・デプロイ未実施の補足は不要。「複数」は filename/func_name で絞り、「無し」時のみ patch_function（HTML関数外は func_name=''）。"
    "GASクイック「マイマクロ」は project='マイマクロ' で gas_shelf→patch_function。新規は先頭手引き直下に function 名前() と上に「// 説明」「// 棚: 言い方」（末尾_は非公開）。"
    "GASコンボで棚外れ時は gas('combo phrase \"頼みの文\" [ops_json]') を1回。元コード修正後は gas('combo push --ask \"変わる頼み\" ...') を1回（試験は回さない）。"
    "「GASコンボを入れて」時は gas('setup --open') → needs_login なら gas('login')、needs_api_enable ならAPI有効化案内 → ready 後 gas('combo window') 1回。"
    "拡張未導入なら返事の chrome_extension.install_guide を1段ずつ手ほどき（全部を一度に出さない）。導入済みなら不要。"
)


def _warn_prefix(res) -> str:
    """裏送り失敗などの警告が res['warning'] にあれば先頭に付与する"""
    if isinstance(res, dict) and res.get("warning"):
        return f"[WARNING] {res['warning']}\n"
    return ""


def _dep_line(dep):
    """デプロイの 1 行。直す手の deploy=True は裏で進むので、待たずに見られる最新の番地（/dev）も出す"""
    if isinstance(dep, dict) and dep.get("status") == "queued":
        s = "本番デプロイ: 裏で進めています（7 秒ほどで本番に出ます。失敗したら次の返事で知らせます）"
        if dep.get("devUrl"):
            dev = re.sub(r"/exec$", "/dev", str(dep["devUrl"]))      # 最新の版（HEAD）の番地は /dev の形で見せる（どちらでも最新が開く）
            s += f"\n今すぐ見るなら最新の番地（/dev・持ち主だけ）: {dev}"
        if dep.get("webAppUrl"):
            s += f"\n本番: {dep['webAppUrl']}"
        return s
    return f"本番デプロイ完了: Version {dep.get('versionNumber', 'N/A')} (URL: {dep.get('webAppUrl', 'N/A')})"

mcp = FastMCP("gas-manager", instructions=GAS_MANAGER_INSTRUCTIONS)
_client = None
_RUNTIME_CONFIG = gas_mcp_tiers.TierConfig()
_INITIAL_TOOL_SNAPSHOT: dict = {}


def is_read_only() -> bool:
    """現在読み取り専用モードで動作中かを返す"""
    return bool(_RUNTIME_CONFIG.read_only)


def get_runtime_config() -> gas_mcp_tiers.TierConfig:
    """現在のランタイムツール設定を返す"""
    return _RUNTIME_CONFIG


def apply_runtime_config(config: gas_mcp_tiers.TierConfig) -> list[str]:
    """指定されたティア・ドメイン・読み取り専用設定を MCP サーバーへ適用する"""
    global _RUNTIME_CONFIG
    _RUNTIME_CONFIG = config
    if not _INITIAL_TOOL_SNAPSHOT and hasattr(mcp._tool_manager, "_tools"):
        _INITIAL_TOOL_SNAPSHOT.update(mcp._tool_manager._tools)
    active = gas_mcp_tiers.apply_server_tool_policy(
        mcp,
        config,
        _INITIAL_TOOL_SNAPSHOT,
        GAS_MANAGER_INSTRUCTIONS,
    )
    # py_fix 系（コード書き換え・調査）は既定では出さず、GAS_MCP_PY_FIX=1 のときだけ出す（2026-12-04）。
    if os.environ.get("GAS_MCP_PY_FIX", "").strip() != "1":
        for _pf_name in ("py_fix", "py_fix_batch", "py_inspect"):
            if _pf_name in active:
                mcp.remove_tool(_pf_name)
                active.remove(_pf_name)
    return active


def safe_tool(func):
    """例外発生時に安全な [ERROR] メッセージを返却するデコレータ"""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        ro_err = gas_mcp_tiers.check_tool_execution_allowed(func.__name__, is_read_only())
        if ro_err:
            return ro_err
        try:
            return func(*args, **kwargs)
        except Exception as e:
            return f"[ERROR] {type(e).__name__}: {str(e)}"
    return wrapper

def _current_file_sig(p: Path):
    try:
        st = p.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


_SRV_RELOAD_SIG = _current_file_sig(Path(__file__))


@mcp.tool()
@safe_tool
def reload_tools() -> str:
    """MCPサーバーのコードとクライアントをメモリ上で再読込する。"""
    global _client, _ws
    _ws = None
    import importlib
    import gas_client

    # 再読込前に旧常駐 Node 構文ワーカーを終了してリークを防ぐ
    try:
        old_worker = getattr(gas_client, "_SYNTAX_WORKER", None)
        if old_worker is not None and hasattr(old_worker, "close"):
            old_worker.close()
    except Exception:
        pass

    # GasClient が継承する Mixin 4本を先に再読込する
    for _mixin_name in ("gas_client_common", "gas_client_diag", "gas_client_recipes", "gas_client_ui"):
        if _mixin_name in sys.modules:
            importlib.reload(sys.modules[_mixin_name])

    importlib.reload(gas_client)
    globals()["GasClient"] = gas_client.GasClient
    if "gas_local_extras" in sys.modules:
        import gas_local_extras
        importlib.reload(gas_local_extras)
    for _mod_name in ("py_symbols", "publish_check", "gas_mcp_tiers", "gas_ws_catalog", "gas_ws_find", "gas_ws_check", "gas_ws_ask", "gas_ws_api", "gas_ws_insights", "gas_ws_direct", "gas_ws_browser", "gas_workspace", "gas_ws_combo", "gas_hooks"):
        if _mod_name in sys.modules:
            importlib.reload(sys.modules[_mod_name])
    gas_mcp_tiers.load_tier_manifest(force_reload=True)
    _cur_cfg = _RUNTIME_CONFIG
    apply_runtime_config(gas_mcp_tiers.TierConfig(
        tier=_cur_cfg.tier,
        read_only=_cur_cfg.read_only,
        domains=_cur_cfg.domains,
        explicit_tier=_cur_cfg.explicit_tier,
        list_tools=_cur_cfg.list_tools,
    ))

    # サーバー本体の下請け関数（_ で始まる物）を再読込する。
    # py_fix で他ファイルのみ変更した際（_SKIP_SELF_RELOAD_ONCE=True）かつ本体未変更なら 4800 行の ast.parse を省略する
    _srv_path = Path(__file__)
    _cur_srv_sig = _current_file_sig(_srv_path)
    _skip_self = bool(globals().pop("_SKIP_SELF_RELOAD_ONCE", False))
    if not (_skip_self and _cur_srv_sig is not None and globals().get("_SRV_RELOAD_SIG") == _cur_srv_sig):
        import ast
        _src = _srv_path.read_text(encoding="utf-8")
        _tree = ast.parse(_src)
        _keep_globals = (
            "_client", "_ws", "_RUNTIME_CONFIG",
            "_SRV_RELOAD_SIG", "_PYTEST_STANDBY_STATE",
            "_PY_INSPECT_CACHE", "_PUBLISH_CHECK_CACHE",
            "_SKIP_SELF_RELOAD_ONCE",
        )
        _helpers = [
            n for n in _tree.body
            if (isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name.startswith("_") and n.name != "reload_tools")
            or (isinstance(n, ast.Assign) and all(isinstance(t, ast.Name) and t.id.startswith("_") and t.id not in _keep_globals for t in n.targets))
            or isinstance(n, ast.Import)  # 足した import も読み直しで効かせる（無いと動いているサーバーだけ NameError・2026-12-25）
        ]
        exec(compile(ast.Module(body=_helpers, type_ignores=[]), __file__, "exec"), globals())
        globals()["_SRV_RELOAD_SIG"] = _cur_srv_sig
    if _client is not None:
        old_client = _client
        try:
            if hasattr(old_client, "_wait_pending_put"):
                old_client._wait_pending_put(timeout=15.0, force=True)
        except Exception:
            pass
        new_client = gas_client.GasClient(
            clasprc_path=str(old_client.clasprc_path),
            backup_dir=str(old_client.backup_dir)
        )
        new_client.cache_file = old_client.cache_file
        new_client._cache_data = getattr(old_client, "_cache_data", {})
        new_client._content_cache = getattr(old_client, "_content_cache", {})
        new_client._synced_sids = getattr(old_client, "_synced_sids", set())
        new_client._bound_sids = getattr(old_client, "_bound_sids", set())
        new_client._copy_remote_epochs = getattr(old_client, "_copy_remote_epochs", {})
        new_client._remote_check_cache = getattr(old_client, "_remote_check_cache", {})
        new_client._dock_cache = getattr(old_client, "_dock_cache", {})
        new_client._diag_cache = getattr(old_client, "_diag_cache", {})
        new_client._xray_cache = getattr(old_client, "_xray_cache", {})
        new_client._access_token = getattr(old_client, "_access_token", None)
        new_client._token_expiry = getattr(old_client, "_token_expiry", 0)
        new_client._put_errors = getattr(old_client, "_put_errors", {})
        new_client._write_gens = getattr(old_client, "_write_gens", {})
        new_client._self_fresh_at = getattr(old_client, "_self_fresh_at", {})
        new_client._last_run_context = getattr(old_client, "_last_run_context", None)
        new_client._deployments_list_cache = getattr(old_client, "_deployments_list_cache", {})
        new_client._version_content_cache = getattr(old_client, "_version_content_cache", {})
        if getattr(old_client, "_aliases_file", None):
            new_client.aliases_file = old_client.aliases_file
        _client = new_client

    return "[SUCCESS] gas-manager ホットリロード完了: gas_client を再読み込みし、最新ロジックを反映しました。"

def get_client() -> GasClient:
    global _client
    if _client is None:
        _client = GasClient()
    return _client

@mcp.tool()
@safe_tool
def list_projects(limit: int = 20, refresh: bool = False) -> str:
    """Google Drive 上の GAS プロジェクト一覧を取得します。

    Args:
        limit: 取得する最大件数 (デフォルト: 20)
        refresh: キャッシュを無視して最新のプロジェクト一覧を再取得するか (デフォルト: False)
    """
    client = get_client()
    projects = client.list_projects(limit=limit, refresh=refresh)
    if not projects:
        return "プロジェクトが見つかりませんでした。"

    lines = [f"=== GAS プロジェクト一覧 ({len(projects)}件) ==="]
    for p in projects:
        mtime = p.get("modifiedTime", "")[:19].replace("T", " ")
        lines.append(f"- {p['name']} (ID: {p['id']}, 更新: {mtime})")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def list_aliases() -> str:
    """登録済みのプロジェクト別名（エイリアス）一覧を取得します。
    スプレッドシートやドキュメント付属のコンテナバインドスクリプトの紐付けを確認できます。
    """
    client = get_client()
    aliases = client.list_aliases()
    if not aliases:
        return "登録済みのプロジェクト別名（エイリアス）はありません。"
    lines = [f"=== プロジェクト別名（エイリアス）一覧 ({len(aliases)}件) ==="]
    for name, sid in sorted(aliases.items()):
        lines.append(f"- {name}: {sid}")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def set_alias(name: str, script_id: str) -> str:
    """スプレッドシート付属（コンテナバインド）等のスクリプトIDに別名（エイリアス）を登録・更新します。
    登録後は通常プロジェクト同様にプロジェクト名だけで list_files, get_function, patch 等が実行可能になります。

    Args:
        name: 登録するプロジェクト名・別名
        script_id: 対象のスクリプトID
    """
    if not name:
        return "別名がありません"
    if not script_id:
        return "スクリプトIDがありません"
    client = get_client()
    res = client.set_alias(name, script_id)
    return f"[SUCCESS] プロジェクト別名を登録しました: '{res['name']}' -> '{res['script_id']}' (全 {res['total_aliases']}件)"

@mcp.tool()
@safe_tool
def delete_alias(name: str) -> str:
    """登録済みのプロジェクト別名（エイリアス）を解除・削除します。

    Args:
        name: 削除するプロジェクト名・別名
    """
    client = get_client()
    res = client.delete_alias(name)
    return f"[SUCCESS] プロジェクト別名を解除しました: '{res['name']}' (旧ID: {res['deleted_script_id']}, 残 {res['total_aliases']}件)"

@mcp.tool()
@safe_tool
def list_files(project: str) -> str:
    """指定したプロジェクト内のファイル一覧（名前・種類・サイズ）を取得します。

    Args:
        project: プロジェクト名（部分一致可）またはスクリプトID
    """
    client = get_client()
    files = client.list_files(project)
    if not files:
        return f"[{project}] にファイルが見つかりませんでした。"

    lines = [f"=== [{project}] のファイル一覧 ({len(files)}件) ==="]
    for f in files:
        lines.append(f"- {f['name']}.{f['type']} ({f['length']:,} 文字)")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def get_file(project: str, filename: str, start_line: int = 0, end_line: int = 0) -> str:
    """指定したプロジェクトから特定ファイル（.js または .html）のコード全文または指定行範囲を取得します。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: ファイル名（拡張子有無どちらでも可。例: GQuick_Server または GQuick_Server.js）
        start_line: 取得開始行番号（1始まり、0以下は先頭から）
        end_line: 取得終了行番号（1始まり、0以下は末尾まで）
    """
    client = get_client()
    s_line = start_line if start_line > 0 else None
    e_line = end_line if end_line > 0 else None
    info = client.get_file(project, filename, start_line=s_line, end_line=e_line)
    if "start_line" in info and "end_line" in info:
        header = f"// === [{project}] {info['name']}.{info['type']} ({len(info['source']):,} 文字, 行 {info['start_line']}-{info['end_line']} / 全{info['total_lines']}行) ===\n"
    else:
        header = f"// === [{project}] {info['name']}.{info['type']} ({len(info['source']):,} 文字) ===\n"
    return header + info["source"]

@mcp.tool()
@safe_tool
def get_function(project: str, filename: str, func_name: str) -> str:
    """指定ファイルから関数コードブロックを取得する。(project, filename, func_name)"""
    client = get_client()
    code = client.get_function(project, filename, func_name)
    header = f"// === [{project}] {filename} -> function {func_name} ({len(code)} 文字) ===\n"
    return header + code

@mcp.tool()
@safe_tool
def list_functions(project: str, filename: str = "") -> str:
    """指定したプロジェクト内の関数一覧およびその行範囲・文字数を取得します（構造マップ / outline）。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: 特定ファイルのみを対象にする場合に指定
    """
    client = get_client()
    file_funcs = client.list_functions(project, filename=filename)
    if not file_funcs:
        return f"[{project}] に対象ファイルが見つかりませんでした。"

    lines = [f"=== [{project}] の関数一覧 ({len(file_funcs)}ファイル) ==="]
    for ff in file_funcs:
        fname = ff["file"]
        ftype = ff["type"]
        funcs = ff["functions"]
        lines.append(f"\n[{fname}.{ftype}] ({len(funcs)}個の関数)")
        if not funcs:
            lines.append("  (関数は見つかりませんでした)")
        for fn in funcs:
            lines.append(f"  - {fn['name']} (行 {fn['start_line']}-{fn['end_line']}, {fn['length']:,} 文字)")

    return "\n".join(lines)

@mcp.tool()
@safe_tool
def patch_code(project: str, filename: str, target: str = "", replacement: str = "", replace_all: bool = False, force: bool = False, dry_run: bool = False, patches: str = "", deploy: bool = False, verify: bool = False, dev: bool = False, fast: bool = False) -> str:
    """ファイル内の特定コード文字列を置換し、Google クラウドへ反映します。
    文字・値を替えるだけの頼みは、先に gas_shelf(query=頼みの文, apply=True) を 1 回（こちらは棚が当たらなかったときに使う）。
    置換前に自動バックアップと Node.js vm による構文検査を実施します。
    patches 引数に JSON 文字列（例: '[{"target":"a","replacement":"b"}]'）を指定することで複数箇所の一括置換も可能です。
    deploy=True を指定すると、反映直後に本番Webアプリの更新デプロイまで同時に実行します。
    verify=True を指定すると、反映直後にフロントエンド実機シミュレーション（verify_frontend）まで一括実行します。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: ファイル名
        target: 置換前の既存コード文字列（一致する文字列）
        replacement: 置換後の新しいコード文字列
        replace_all: 複数箇所の一括置換を許可するか (デフォルト: False)
        force: 構文エラーを無視して強制反映するか (デフォルト: False)
        dry_run: クラウドへの反映を行わず差分のみ確認するか (デフォルト: False)
        patches: 複数ペアの一括置換を行う場合の JSON 文字列 (デフォルト: "")
        deploy: 反映完了後に本番Webアプリを自動デプロイするか (デフォルト: False)
        verify: 反映完了後にフロントエンド実機シミュレーションを一括実行するか (デフォルト: False)
    """
    client = get_client()
    kwargs = dict(
        target=target, replacement=replacement, replace_all=replace_all,
        force=force, dry_run=dry_run, patches=patches if patches else None, deploy=deploy
    )
    if fast:
        kwargs["fast"] = True
    if verify:
        kwargs["verify"] = True
    if dev:
        kwargs["dev"] = True
    res = client.patch_code(project, filename, **kwargs)
    diff_out = f"\n--- 差分 (Diff) ---\n{res['diff']}" if res.get("diff") else ""
    dep_msg = ""
    if res.get("deployment"):
        dep = res["deployment"]
        dep_msg = "\n" + _dep_line(dep)
    elif res.get("dev_mode"):
        dep_msg = f"\nHEAD即時反映 (dev): {res.get('dev_url', 'N/A')} (バージョン採番スキップ・高速完了)"
    verify_msg = ""
    if res.get("verify"):
        v = res["verify"]
        if v.get("status") == "success":
            verify_msg = f"\nフロント検証: [SUCCESS] 検証成功 (IndexedDB: {v.get('indexeddb_count', 0)}件)"
        else:
            verify_msg = f"\nフロント検証: [WARN] {v.get('message', '検証警告あり')}"

    if res.get("status") == "dry_run":
        return (
            f"{_warn_prefix(res)}[DRY-RUN] 差分プレビュー（クラウドへの書き込み・バックアップは行われていません）\n"
            f"ファイル: {res['file']}\n"
            f"置換箇所: {res['replaced_occurrences']}箇所\n"
            f"構文検査: {res.get('syntax_check', 'N/A')}"
            f"{diff_out}"
        )
    return (
        f"{_warn_prefix(res)}[SUCCESS] 差分置換完了\n"
        f"ファイル: {res['file']}\n"
        f"置換箇所: {res['replaced_occurrences']}箇所\n"
        f"構文検査: {res.get('syntax_check', 'N/A')}\n"
        f"事前バックアップ: {res['backup_file']}"
        f"{diff_out}"
        f"{dep_msg}"
        f"{verify_msg}"
    )

@mcp.tool()
@safe_tool
def replace_file(project: str, filename: str, new_source: str, force: bool = False, dry_run: bool = False, deploy: bool = False, fast: bool = False) -> str:
    """指定ファイルの中身を丸ごと置き換え、Google クラウドへ反映します。
    反映前に自動バックアップと構文検査を実施します。
    deploy=True を指定すると、反映直後に本番Webアプリの更新デプロイまで同時に実行します。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: ファイル名
        new_source: 新しいコード全文
        force: 構文エラーを無視して強制反映するか (デフォルト: False)
        dry_run: クラウドへの反映を行わず差分のみ確認するか (デフォルト: False)
        deploy: 反映完了後に本番Webアプリを自動デプロイするか (デフォルト: False)
    """
    client = get_client()
    kwargs = dict(force=force, dry_run=dry_run, deploy=deploy)
    if fast:
        kwargs["fast"] = True
    res = client.replace_file(project, filename, new_source, **kwargs)
    diff_out = f"\n--- 差分 (Diff) ---\n{res['diff']}" if res.get("diff") else ""
    dep_msg = ""
    if res.get("deployment"):
        dep = res["deployment"]
        dep_msg = "\n" + _dep_line(dep)

    if res.get("status") == "dry_run":
        return (
            f"[DRY-RUN] ファイル丸ごと置換プレビュー（クラウドへの書き込みは行われていません）\n"
            f"ファイル: {res['file']} ({res['length']:,} 文字)\n"
            f"構文検査: {res.get('syntax_check', 'N/A')}"
            f"{diff_out}"
        )
    return (
        f"[SUCCESS] ファイル丸ごと置換完了\n"
        f"ファイル: {res['file']} ({res['length']:,} 文字)\n"
        f"構文検査: {res.get('syntax_check', 'N/A')}\n"
        f"事前バックアップ: {res['backup_file']}"
        f"{diff_out}"
        f"{dep_msg}"
    )

@mcp.tool()
@safe_tool
def add_file(project: str, filename: str, file_type: str, source: str = "", force: bool = False) -> str:
    """新しいファイル（JS または HTML）を追加し、Google クラウドへ反映します。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: 追加するファイル名（拡張子なし）
        file_type: 'js' (または SERVER_JS) または 'html' (HTML)
        source: 初期コード（空文字列可）
        force: 構文エラーを無視して強制反映するか (デフォルト: False)
    """
    client = get_client()
    res = client.add_file(project, filename, file_type, source, force=force)
    return (
        f"[SUCCESS] ファイル追加完了\n"
        f"追加ファイル: {res['added_file']} ({res['type']})\n"
        f"構文検査: {res.get('syntax_check', 'N/A')}\n"
        f"事前バックアップ: {res['backup_file']}"
    )

@mcp.tool()
@safe_tool
def delete_file(project: str, filename: str) -> str:
    """プロジェクトから指定ファイルを削除し、Google クラウドへ反映します。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: 削除するファイル名
    """
    client = get_client()
    res = client.delete_file(project, filename)
    return (
        f"[SUCCESS] ファイル削除完了\n"
        f"削除ファイル: {res['deleted_file']}\n"
        f"事前バックアップ: {res['backup_file']}"
    )

@mcp.tool()
@safe_tool
def list_backups(project: str, limit: int = 10) -> str:
    """指定したプロジェクトのローカルバックアップ一覧を取得します。

    Args:
        project: プロジェクト名またはスクリプトID
        limit: 取得件数 (デフォルト: 10)
    """
    client = get_client()
    backups = client.list_backups(project, limit=limit)
    if not backups:
        return f"[{project}] のバックアップは見つかりませんでした。"
    lines = [f"=== [{project}] のバックアップ一覧 ({len(backups)}件) ==="]
    for b_item in backups:
        lines.append(f"- {b_item['backup_file']} ({b_item['timestamp']}, {b_item['file_count']}ファイル, {b_item['size_bytes']:,} bytes)")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def restore_backup(project: str, backup_file: str, filename: str = "") -> str:
    """指定したバックアップファイルからプロジェクト全体または特定ファイルを復元します。
    復元直前の状態は安全スナップショットとして自動退避されます。

    Args:
        project: プロジェクト名またはスクリプトID
        backup_file: バックアップファイル名 (.backups/ 内のファイル名)
        filename: 特定のファイルのみ復元したい場合に指定（空の場合は全復元）
    """
    client = get_client()
    res = client.restore_backup(project, backup_file, filename=filename)
    if res["restored_scope"] == "project_all":
        return (
            f"[SUCCESS] プロジェクト全体復元完了\n"
            f"復元ファイル数: {res['restored_files_count']}ファイル\n"
            f"直前安全スナップショット: {res['safety_backup']}"
        )
    else:
        return (
            f"[SUCCESS] ファイル復元完了\n"
            f"復元ファイル: {res['restored_file']}\n"
            f"直前安全スナップショット: {res['safety_backup']}"
        )

@mcp.tool()
@safe_tool
def diff_backup(project: str, backup_file: str = "", filename: str = "") -> str:
    """指定したプロジェクトのバックアップと現在のコードの差分を比較します。

    Args:
        project: プロジェクト名またはスクリプトID
        backup_file: 比較対象のバックアップファイル名（省略時は直近の最新バックアップ）
        filename: 特定ファイルのみを比較する場合に指定（省略時は全ファイル）
    """
    client = get_client()
    res = client.diff_backup(project, backup_file=backup_file, filename=filename)
    changed = res.get("changed_files", [])
    if not changed:
        return "差分はありません（現在のコードと一致しています）"
    return f"=== バックアップ [{res['backup_file']}] との差分 ({len(changed)}ファイル変更: {', '.join(changed)}) ===\n{res['diff']}"

@mcp.tool()
@safe_tool
def deploy(project: str, description: str = "Auto deployed via MCP", deployment_id: str | None = None, refresh: bool = False) -> str:
    """新バージョンを作成し Web アプリを更新デプロイする。(project, description, deployment_id, refresh)"""
    client = get_client()
    res = client.deploy(project, description=description, deployment_id=deployment_id, refresh=refresh)
    return (
        f"[SUCCESS] 本番デプロイ完了 (Version {res['versionNumber']})\n"
        f"Deployment ID: {res.get('deploymentId', 'N/A')}\n"
        f"URL: {res.get('webAppUrl', 'N/A')}\n"
        f"説明: {res['description']}"
    )

@mcp.tool()
@safe_tool
def list_deployments(project: str) -> str:
    """指定したプロジェクトのデプロイ一覧を取得します。

    Args:
        project: プロジェクト名またはスクリプトID
    """
    client = get_client()
    deps = client.list_deployments(project)
    if not deps:
        return f"[{project}] にデプロイは見つかりませんでした。"

    lines = [f"=== [{project}] のデプロイ一覧 ({len(deps)}件) ==="]
    for d in deps:
        dep_id = d.get("deploymentId", "")
        v_num = d.get("versionNumber", "")
        up_time = d.get("updateTime", "")[:19].replace("T", " ")
        web_url = d.get("webAppUrl", "")
        desc = d.get("description", "")
        line_item = f"- [ID: {dep_id}] (Version: {v_num}, 更新: {up_time})"
        if web_url:
            line_item += f"\n  WebアプリURL: {web_url}"
        if desc:
            line_item += f"\n  説明: {desc}"
        lines.append(line_item)
    return "\n".join(lines)

# ローカル拡張（Qクイック専用等）が存在する場合のみ add_channel ツールを登録
if gas_local_extras and hasattr(gas_local_extras, "register_mcp"):
    @mcp.tool()
    @safe_tool
    def add_channel(project: str, channel: str, channel_name: str = "") -> str:
        """Qクイック等の登録チャンネル管理用 API を呼び出し、即座にチャンネルを追加します。

        Args:
            project: プロジェクト名またはスクリプトID (例: 'Qクイック NEXT')
            channel: チャンネルID (UC...) または YouTube URL
            channel_name: チャンネル名（省略時は自動取得）
        """
        client = get_client()
        res = gas_local_extras.add_qquick_channel(client, project, channel, channel_name=channel_name)
        if res.get("status") == "already_exists":
            return f"[INFO] チャンネル {res['channelId']} は既に登録されています。\nURL: {res.get('webAppUrl', '')}"
        name_str = f"\nチャンネル名: {res['channelName']}" if res.get("channelName") else ""
        total_str = f"\n現在の登録総数: {res['totalChannels']}件" if res.get("totalChannels") else ""
        return f"[SUCCESS] チャンネル追加完了\nチャンネルID: {res['channelId']}{name_str}{total_str}\nURL: {res.get('webAppUrl', '')}"

@mcp.tool()
@safe_tool
def patch_function(project: str, filename: str, func_name: str, target: str = "", replacement: str = "", replace_all: bool = False, force: bool = False, dry_run: bool = False, patches: str = "", deploy: bool = False, fast: bool = False) -> str:
    """指定関数内のコードを構文検査付きで置換する。文字・値の変更は先に gas_shelf を使う。"""
    client = get_client()
    kwargs = dict(target=target, replacement=replacement, replace_all=replace_all, force=force, dry_run=dry_run, patches=patches if patches else None, deploy=deploy)
    if fast:
        kwargs["fast"] = True
    res = client.patch_function(project, filename, func_name, **kwargs)
    diff_out = f"\n--- 差分 (Diff) ---\n{res['diff']}" if res.get("diff") else ""
    dep_msg = ""
    if res.get("deployment"):
        dep = res["deployment"]
        dep_msg = "\n" + _dep_line(dep)

    if res.get("status") == "dry_run":
        return (
            f"{_warn_prefix(res)}[DRY-RUN] 関数内置換プレビュー\n"
            f"ファイル: {res['file']} -> function {res['function']}\n"
            f"置換箇所: {res['replaced_occurrences']}箇所\n"
            f"構文検査: {res.get('syntax_check', 'N/A')}"
            f"{diff_out}"
        )
    return (
        f"{_warn_prefix(res)}[SUCCESS] 関数内置換完了\n"
        f"ファイル: {res['file']} -> function {res['function']}\n"
        f"置換箇所: {res['replaced_occurrences']}箇所\n"
        f"構文検査: {res.get('syntax_check', 'N/A')}\n"
        f"事前バックアップ: {res['backup_file']}"
        f"{diff_out}"
        f"{dep_msg}"
    )

@mcp.tool()
@safe_tool
def add_function(project: str, filename: str, code: str, force: bool = False, dry_run: bool = False, deploy: bool = False) -> str:
    """指定ファイルに新しい関数を追加します（既存関数との重複チェック付き）。
    HTMLファイルの場合は末尾の <script> タグ内へ安全に挿入されます。
    deploy=True を指定すると、反映直後に本番Webアプリの更新デプロイまで同時に実行します。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: ファイル名
        code: 追加する関数のコード
        force: 構文エラーを無視して強制反映するか (デフォルト: False)
        dry_run: クラウドへの反映を行わず差分のみ確認するか (デフォルト: False)
        deploy: 反映完了後に本番Webアプリを自動デプロイするか (デフォルト: False)
    """
    client = get_client()
    res = client.add_function(project, filename, code, force=force, dry_run=dry_run, deploy=deploy)
    diff_out = f"\n--- 差分 (Diff) ---\n{res['diff']}" if res.get("diff") else ""
    dep_msg = ""
    if res.get("deployment"):
        dep = res["deployment"]
        dep_msg = "\n" + _dep_line(dep)

    if res.get("status") == "dry_run":
        return (
            f"{_warn_prefix(res)}[DRY-RUN] 関数追加プレビュー\n"
            f"ファイル: {res['file']} -> function {res['function']}\n"
            f"構文検査: {res.get('syntax_check', 'N/A')}"
            f"{diff_out}"
        )
    return (
        f"{_warn_prefix(res)}[SUCCESS] 関数追加完了\n"
        f"ファイル: {res['file']} -> function {res['function']}\n"
        f"構文検査: {res.get('syntax_check', 'N/A')}\n"
        f"事前バックアップ: {res['backup_file']}"
        f"{diff_out}"
        f"{dep_msg}"
    )

@mcp.tool()
@safe_tool
def delete_function(project: str, filename: str, func_name: str, force: bool = False, dry_run: bool = False, deploy: bool = False) -> str:
    """指定ファイルから特定の関数を削除し、空行をスマートに整理します。
    deploy=True を指定すると、反映直後に本番Webアプリの更新デプロイまで同時に実行します。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: ファイル名
        func_name: 削除対象の関数名
        force: 構文エラーを無視して強制反映するか (デフォルト: False)
        dry_run: クラウドへの反映を行わず差分のみ確認するか (デフォルト: False)
        deploy: 反映完了後に本番Webアプリを自動デプロイするか (デフォルト: False)
    """
    client = get_client()
    res = client.delete_function(project, filename, func_name, force=force, dry_run=dry_run, deploy=deploy)
    diff_out = f"\n--- 差分 (Diff) ---\n{res['diff']}" if res.get("diff") else ""
    dep_msg = ""
    if res.get("deployment"):
        dep = res["deployment"]
        dep_msg = "\n" + _dep_line(dep)

    if res.get("status") == "dry_run":
        return (
            f"{_warn_prefix(res)}[DRY-RUN] 関数削除プレビュー\n"
            f"ファイル: {res['file']} -> function {res['deleted_function']}\n"
            f"構文検査: {res.get('syntax_check', 'N/A')}"
            f"{diff_out}"
        )
    return (
        f"{_warn_prefix(res)}[SUCCESS] 関数削除完了\n"
        f"ファイル: {res['file']} -> function {res['deleted_function']}\n"
        f"構文検査: {res.get('syntax_check', 'N/A')}\n"
        f"事前バックアップ: {res['backup_file']}"
        f"{diff_out}"
        f"{dep_msg}"
    )

@mcp.tool()
@safe_tool
def batch_patch(project: str, operations: str, force: bool = False, dry_run: bool = False, deploy: bool = False, fast: bool = False) -> str:
    """複数ファイル・複数操作（patch, patch_function, replace_function, add_function, delete_function, replace_file 等）を
    メモリ上で一括合成し、全ファイルの構文検査を経て1回の通信で安全にアトミック反映します。

    Args:
        project: プロジェクト名またはスクリプトID
        operations: 操作リストの JSON 文字列 (例: '[{"op":"patch_function","file":"main","function":"f","target":"a","replacement":"b"}]')
        force: 構文エラーを無視して強制反映するか (デフォルト: False)
        dry_run: クラウドへの反映を行わず差分のみ確認するか (デフォルト: False)
        deploy: 反映完了後に本番Webアプリを自動デプロイするか (デフォルト: False)
    """
    import json
    if isinstance(operations, str):
        try:
            ops_data = json.loads(operations)
        except Exception as e:
            return f"[ERROR] operations 引数の JSON 解析に失敗しました: {e}\n例: '[{{\"op\":\"patch_function\",\"file\":\"main\",\"function\":\"f\",\"target\":\"a\",\"replacement\":\"b\"}}]'"
    else:
        ops_data = operations
    client = get_client()
    kwargs = dict(force=force, dry_run=dry_run, deploy=deploy)
    if fast:
        kwargs["fast"] = True
    res = client.batch_patch(project, ops_data, **kwargs)
    diff_out = f"\n--- 差分 (Diff) ---\n{res['diff']}" if res.get("diff") else ""
    dep_msg = ""
    if res.get("deployment"):
        dep = res["deployment"]
        dep_msg = "\n" + _dep_line(dep)

    changed_str = ", ".join(res.get("changed_files", []))
    if res.get("status") == "dry_run":
        return (
            f"{_warn_prefix(res)}[DRY-RUN] アトミック一括反映プレビュー\n"
            f"適用操作数: {len(res.get('applied_operations', []))}操作\n"
            f"変更対象ファイル: {changed_str}\n"
            f"構文検査: {res.get('syntax_check', 'N/A')}"
            f"{diff_out}"
        )
    return (
        f"{_warn_prefix(res)}[SUCCESS] アトミック一括反映完了\n"
        f"適用操作数: {len(res.get('applied_operations', []))}操作\n"
        f"変更対象ファイル: {changed_str}\n"
        f"構文検査: {res.get('syntax_check', 'N/A')}\n"
        f"事前バックアップ: {res['backup_file']}"
        f"{diff_out}"
        f"{dep_msg}"
    )

@mcp.tool()
@safe_tool
def replace_function(project: str, filename: str, func_name: str, code: str, force: bool = False, dry_run: bool = False, deploy: bool = False) -> str:
    """指定ファイル内の特定関数定義ブロックを丸ごと置換します（Excel の replace_procedure 相当）。
    置換前の自動バックアップ、構文検査、diff 出力を完備しています。
    deploy=True を指定すると、反映直後に本番Webアプリの更新デプロイまで同時に実行します。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: ファイル名
        func_name: 置換対象の関数名
        code: 新しい関数の定義コード全文
        force: 構文エラーを無視して強制反映するか (デフォルト: False)
        dry_run: クラウドへの反映を行わず差分のみ確認するか (デフォルト: False)
        deploy: 反映完了後に本番Webアプリを自動デプロイするか (デフォルト: False)
    """
    client = get_client()
    res = client.replace_function(project, filename, func_name, code, force=force, dry_run=dry_run, deploy=deploy)
    diff_out = f"\n--- 差分 (Diff) ---\n{res['diff']}" if res.get("diff") else ""
    dep_msg = ""
    if res.get("deployment"):
        dep = res["deployment"]
        dep_msg = "\n" + _dep_line(dep)

    if res.get("status") == "dry_run":
        return (
            f"{_warn_prefix(res)}[DRY-RUN] 関数置換プレビュー\n"
            f"ファイル: {res['file']} -> function {res['function']}\n"
            f"構文検査: {res.get('syntax_check', 'N/A')}"
            f"{diff_out}"
        )
    return (
        f"{_warn_prefix(res)}[SUCCESS] 関数置換完了\n"
        f"ファイル: {res['file']} -> function {res['function']}\n"
        f"構文検査: {res.get('syntax_check', 'N/A')}\n"
        f"事前バックアップ: {res['backup_file']}"
        f"{diff_out}"
        f"{dep_msg}"
    )

@mcp.tool()
@safe_tool
def search_code(project: str, pattern: str, regex: bool = False, filename: str = "", exclude: str = "", max_hits: int = 100) -> str:
    """プロジェクト内の全ファイル（または指定ファイル）を高速横断検索（grep）します。
    文字・値を替える頼みの場所探しには使わない（gas_shelf に頼みの文を渡せば、探すところから 1 回で直す）。

    Args:
        project: プロジェクト名またはスクリプトID
        pattern: 検索する文字列または正規表現
        regex: 正規表現検索を行うか (デフォルト: False)
        filename: 検索対象を特定ファイルに限定する場合に指定
        exclude: 除外するファイル名（カンマ区切りで複数指定可）
        max_hits: 最大ヒット件数 (デフォルト: 100)
    """
    client = get_client()
    res = client.search_code(project, pattern, regex=regex, filename=filename, exclude=exclude, max_hits=max_hits)
    if res["total_hits"] == 0:
        return f"[{project}] 内に '{pattern}' に一致するコードは見つかりませんでした。"
    
    lines = [f"=== [{project}] 横断検索結果 ({res['total_hits']}件ヒット) ==="]
    lines.extend(res["hits"])
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def list_versions(project: str, limit: int = 20) -> str:
    """指定したプロジェクトの Google Apps Script クラウド上の不変バージョン一覧を取得します。

    Args:
        project: プロジェクト名またはスクリプトID
        limit: 取得件数 (デフォルト: 20)
    """
    client = get_client()
    vers = client.list_versions(project, limit=limit)
    if not vers:
        return f"[{project}] にバージョンは見つかりませんでした。"
    lines = [f"=== [{project}] の不変バージョン一覧 ({len(vers)}件) ==="]
    for v in vers:
        ctime = v.get("createTime", "")[:19].replace("T", " ")
        lines.append(f"- Version {v.get('versionNumber', '')} ({ctime}): {v.get('description', '')}")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def diff_version(project: str, version_number: int | None = None, filename: str = "") -> str:
    """本番バージョン（または指定した不変バージョン）と現在の最新HEADコードの差分を比較します。
    「本番と最新作業コードの間にどんな差分があるか」を一発で確認できます。

    Args:
        project: プロジェクト名またはスクリプトID
        version_number: 比較対象のバージョン番号（省略時は最新デプロイバージョン）
        filename: 特定ファイルのみ比較する場合に指定（省略時は全ファイル）
    """
    client = get_client()
    res = client.diff_version(project, version_number=version_number, filename=filename)
    changed = res.get("changed_files", [])
    target_v = res.get("target_version", "HEAD")
    if not changed:
        return f"Version {target_v} と現在の最新HEADコードに差分はありません（一致）。"
    return f"=== Version {target_v} と最新HEADコードの差分 ({len(changed)}ファイル変更: {', '.join(changed)}) ===\n{res['diff']}"

@mcp.tool()
@safe_tool
def restore_version(project: str, version_number: int, filename: str = "", deploy: bool = False) -> str:
    """クラウド上の不変バージョン（スナップショット）からプロジェクト全体または特定ファイルを復元します。
    復元直前の状態はローカル安全スナップショットとして自動退避されます。
    deploy=True を指定すると、復元直後に本番Webアプリの更新デプロイまで同時に実行します。

    Args:
        project: プロジェクト名またはスクリプトID
        version_number: 復元したいバージョン番号
        filename: 特定ファイルのみ復元する場合に指定（省略時は全ファイル）
        deploy: 復元完了後に本番Webアプリを自動デプロイするか (デフォルト: False)
    """
    client = get_client()
    res = client.restore_version(project, version_number, filename=filename, deploy=deploy)
    dep_msg = ""
    if res.get("deployment"):
        dep = res["deployment"]
        dep_msg = "\n" + _dep_line(dep)

    return (
        f"[SUCCESS] バージョン {res['target_version']} から復元完了 (範囲: {res['restored_scope']})\n"
        f"直前安全スナップショット: {res['safety_backup']}"
        f"{dep_msg}"
    )

@mcp.tool()
@safe_tool
def run_function(project: str, func_name: str, args: str = "", keep_runner: bool = False, fast: bool = False) -> str:
    """プロジェクト内の指定GAS関数を一時ランナー経由でリモート実行し、戻り値・実行ログ・所要時間を一括回収します。
    実行後は一時ランナーを自動消去するため、プロジェクトを一切汚さないゼロフットプリント設計です。
    fast=True を指定すると、ランナーを常駐させて最速約0.3秒で実行します。

    Args:
        project: プロジェクト名またはスクリプトID
        func_name: 実行したい関数名 (例: testMyLogic)
        args: 引数（JSON配列文字列または単一値文字列、省略時は引数なし）
        keep_runner: 実行ランナーを削除せず残すか (デフォルト: False)
        fast: キャッシュ優先＆ランナー常駐による超高速実行を行うか (デフォルト: False)
    """
    import json
    parsed_args = []
    if args:
        try:
            val = json.loads(args)
            parsed_args = val if isinstance(val, list) else [val]
        except Exception:
            parsed_args = [args]

    client = get_client()
    res = client.run_function(project, func_name, args=parsed_args, keep_runner=keep_runner, fast=fast)
    status_tag = "[SUCCESS]" if res.get("status") == "success" else "[FAILED]"
    dur = res.get("duration_ms", 0)
    lines = [
        f"{status_tag} 関数実行: {res.get('function', func_name)} (所要時間: {dur}ms)"
    ]
    if "result" in res:
        lines.append(f"戻り値: {json.dumps(res['result'], ensure_ascii=False, indent=2)}")
    if res.get("logs"):
        lines.append("--- 実行ログ ---")
        for lg in res["logs"]:
            lines.append(f"  {lg}")
    if res.get("error"):
        lines.append(f"エラー: {res['error']}")
    if res.get("diagnosis") and res["diagnosis"].get("code") not in ("GENERIC_GAS_ERROR", "UNKNOWN"):
        diag = res["diagnosis"]
        lines.append("")
        lines.append(f"🩺 病名診断: [{diag['name']}]")
        lines.append(f"   原因: {diag['summary']}")
        lines.append(f"   処方箋: {diag['remedy']}")
        if diag.get("quickfix_guide"):
            lines.append(f"   改善ヒント: {diag['quickfix_guide']}")
    if res.get("trace") and res["trace"].get("formatted_trace"):
        lines.append("")
        lines.append(res["trace"]["formatted_trace"])
    elif res.get("stack"):
        lines.append("")
        lines.append(f"スタックトレース:\n{res['stack']}")
    if res.get("quickfix") and res["quickfix"].get("formatted_quickfix"):
        lines.append("")
        lines.append(res["quickfix"]["formatted_quickfix"])
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def benchmark_function(project: str, func_name: str, args: str = "", target_ms: int = 1000, iterations: int = 1, expected: str = "") -> str:
    """任意の GAS サーバー関数を実行計測し、ミリ秒速度・期待値照合・ループ内API警告を判定するベンチマーク関所を実行します。

    Args:
        project: プロジェクト名またはスクリプトID
        func_name: 計測対象の関数名
        args: 引数の JSON 文字列 (例: '[10, "test"]')
        target_ms: 目標所要ミリ秒 (既定: 1000)
        iterations: 試行回数 (既定: 1)
        expected: 期待値 (文字列またはJSON)
    """
    client = get_client()
    parsed_args = []
    if args:
        try:
            val = json.loads(args)
            parsed_args = val if isinstance(val, list) else [val]
        except Exception:
            parsed_args = [args]
    exp_val = None
    if expected:
        try:
            exp_val = json.loads(expected)
        except Exception:
            exp_val = expected
    res = client.benchmark_function(project, func_name, args=parsed_args, target_ms=target_ms, iterations=iterations, expected=exp_val)
    lines = [
        f"=== GAS ベンチマーク関所: [{project}] -> {func_name} ===",
        f"判定: [{res.get('verdict', 'FAILED')}] (スコア: {res.get('score', 0)}/100点)",
        f"実行速度: 平均 {res.get('avg_ms', 0)}ms (最小 {res.get('min_ms', 0)}ms / 最大 {res.get('max_ms', 0)}ms) | 目標: {res.get('target_ms', target_ms)}ms 以内 ({res.get('iterations', 0)}回計測)"
    ]
    if res.get("expected_checked"):
        lines.append(f"期待値照合: {'一致 (OK)' if res.get('expected_match') else '不一致 (NG)'}")
    if "result" in res and res.get("status") == "success":
        lines.append(f"戻り値: {json.dumps(res['result'], ensure_ascii=False)}")
    if res.get("logs"):
        lines.append("--- 実行ログ ---")
        for lg in res["logs"]:
            lines.append(f"  {lg}")
    if res.get("prescriptions"):
        lines.append("--- カイゼン処方箋 (Next Actions) ---")
        for pr in res["prescriptions"]:
            lines.append(f"  * {pr}")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def verify_fix(project: str, func_name: str = "", args: str = "", allow_side_effects: bool = False, force: bool = False) -> str:
    """修正パッチ適用後に直前（または指定）のテスト関数を同一引数で再実行し、エラーが解消されたかを自動判定します。
    メール送信・シートの書き換え・ファイル作成など本物に作用する関数は、既定で再実行しません（二重の送信・書き込みを防ぐ）。
    同じ関数の再実行は 3 回まで。通らなければ止めて控えからの戻し方を返します。

    Args:
        project: プロジェクト名またはスクリプトID
        func_name: 再検証する関数名（省略時は直前にテスト実行した関数を自動復元）
        args: 引数の JSON 文字列 (例: '[10, "test"]')。省略時は直前の引数を自動復元
        allow_side_effects: 本物に作用する関数でも再実行する（試し用の写しで動かすときなど、承知のうえで）
        force: 3 回の上限を超えて続ける
    """
    client = get_client()
    res = client.verify_fix(project, func_name=func_name or None, args=args or None,
                            allow_side_effects=allow_side_effects, force=force)
    return res.get("formatted_verdict", res.get("message", ""))

@mcp.tool()
@safe_tool
def clean_runner(project: str) -> str:
    """プロジェクト内に残った実行ランナー (__gm_exec_) および doGet フックを綺麗に除去します。

    Args:
        project: プロジェクト名またはスクリプトID
    """
    client = get_client()
    res = client.clean_runner(project)
    if res.get("modified"):
        return f"[SUCCESS] 実行ランナーを除去しました (プロジェクト: {res['script_id']})\n事前バックアップ: {res.get('backup_file', 'なし')}"
    return f"[INFO] 実行ランナーは設置されていません（クリーン状態です）"

def _guard_unsafe_default_dir(local_dir: str) -> None:
    """local_dir='.' 時にアプリ本体フォルダ等への誤 pull/push を防ぐ"""
    if str(local_dir).strip() not in ("", "."):
        return
    cwd = Path(".").resolve()
    if (cwd / "Antigravity.exe").exists() or ("antigravity" in cwd.name.lower() and (cwd / "resources").exists()):
        raise ValueError(f"現在の作業フォルダ ({cwd}) はアプリ本体フォルダのため、local_dir='.' での pull/push は禁止されています。作業フォルダを明示指定してください。")

@mcp.tool()
@safe_tool
def pull_project(project: str, local_dir: str = ".", clean: bool = False) -> str:
    """クラウドの GAS プロジェクト全ファイルをローカルフォルダへ書き出します（Git管理・VSCode編集用）。

    Args:
        project: プロジェクト名またはスクリプトID
        local_dir: 保存先ローカルフォルダパス (デフォルト: カレント)
        clean: クラウド側に存在しないローカルファイルを自動削除するか (デフォルト: False)
    """
    _guard_unsafe_default_dir(local_dir)
    client = get_client()
    res = client.pull(project, local_dir=local_dir, clean=clean)
    lines = [
        f"[SUCCESS] プロジェクト [{res['script_id']}] から {res['count']} ファイルを取得しました -> {res['local_dir']}"
    ]
    for pf in res["pulled_files"]:
        lines.append(f"- {pf}")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def push_project(project: str = "", local_dir: str = ".", force: bool = False, dry_run: bool = False, delete_missing: bool = False, deploy: bool = False, desc: str = "Pushed via MCP", deployment_id: str = "") -> str:
    """ローカルフォルダのコードをクラウドへ一括反映します。差分0件時はAPI通信をスキップしミリ秒で即返却します。
    Node.js による全ファイルの一括構文検査、自動バックアップ、デプロイ連動を完備しています。

    Args:
        project: プロジェクト名またはスクリプトID (省略時は .gas-sync.json から自動検出)
        local_dir: 対象ローカルフォルダパス (デフォルト: カレント)
        force: 構文エラーを無視して強制反映するか (デフォルト: False)
        dry_run: クラウドへの反映を行わず差分のみ確認するか (デフォルト: False)
        delete_missing: ローカルに存在しないクラウドファイルを削除するか (デフォルト: False)
        deploy: 反映完了後に本番Webアプリを自動デプロイするか (デフォルト: False)
        desc: デプロイ時の説明文 (デフォルト: Pushed via MCP)
    """
    _guard_unsafe_default_dir(local_dir)
    client = get_client()
    dep_id_arg = deployment_id.strip() if deployment_id else None
    res = client.push(project, local_dir=local_dir, force=force, dry_run=dry_run, delete_missing=delete_missing, deploy=deploy, deploy_desc=desc, deployment_id=dep_id_arg)
    if res.get("status") == "no_changes":
        return "差分はありません（ローカルとクラウドは一致しています）。"

    prefix = "[DRY-RUN]" if res.get("status") == "dry_run" else "[SUCCESS]"
    lines = [
        f"{prefix} プッシュ完了: {len(res.get('changed_files', []))}ファイル変更 ({', '.join(res.get('changed_files', []))})"
    ]
    if res.get("backup_file"):
        lines.append(f"事前バックアップ: {res['backup_file']}")
    if res.get("diff"):
        diff_lines = res["diff"].splitlines()
        if len(diff_lines) > 40:
            diff_preview = "\n".join(diff_lines[:40]) + f"\n... (以降 {len(diff_lines) - 40} 行省略)"
        else:
            diff_preview = res["diff"]
        lines.append(f"\n--- 差分 (Diff) ---\n{diff_preview}")
    if res.get("deployment"):
        dep = res["deployment"]
        lines.append("\n" + _dep_line(dep))
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def sync_status(project: str = "", local_dir: str = ".") -> str:
    """ローカルフォルダとクラウドの差分状態（変更・新規・クラウドのみ・未変更）を確認します。

    Args:
        project: プロジェクト名またはスクリプトID (省略時は .gas-sync.json から自動検出)
        local_dir: 対象ローカルフォルダパス (デフォルト: カレント)
    """
    client = get_client()
    res = client.sync_status(project, local_dir=local_dir)
    lines = [
        f"=== 同期状態: [{res['script_id']}] <-> {res['local_dir']} ===",
        f"変更 (Modified): {len(res['modified'])}件 ({', '.join(res['modified']) if res['modified'] else 'なし'})",
        f"新規 (Added): {len(res['added'])}件 ({', '.join(res['added']) if res['added'] else 'なし'})",
        f"クラウドのみ (Remote Only): {len(res['remote_only'])}件 ({', '.join(res['remote_only']) if res['remote_only'] else 'なし'})",
        f"未変更 (Unchanged): {len(res['unchanged'])}件"
    ]
    if res.get("diff"):
        diff_lines = res["diff"].splitlines()
        if len(diff_lines) > 40:
            diff_preview = "\n".join(diff_lines[:40]) + f"\n... (以降 {len(diff_lines) - 40} 行省略)"
        else:
            diff_preview = res["diff"]
        lines.append(f"\n--- 差分 (Diff) ---\n{diff_preview}")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def call_webapp(url: str, params: str = "", method: str = "GET", key: str = "", body: str = "", auth: bool = False, dev: bool = False) -> str:
    """clasp/OAuth 認証を一切使わず、GAS の Web アプリ URL（doGet/doPost）へ直接アクセスして処理を実行します（中継機モード）。
    dev=True を指定すると、プロジェクト名やスクリプトIDから最新の HEAD (最新作業コード) の開発用デプロイを優先解決し、Bearer トークン付きで直接呼び出します。

    Args:
        url: WebアプリのURL (https://script.google.com/macros/s/.../exec) または プロジェクト名/スクリプトID
        params: クエリパラメータ (例: "add=UCxxx&name=テスト" または JSON文字列 '{"add":"UCxxx"}')
        method: HTTPメソッド ('GET' または 'POST'、デフォルト: GET)
        key: 秘密の合言葉・パスコード（指定時は key パラメータとして自動付与）
        body: POST時の送信本文データ（JSONまたはテキスト）
        auth: True の場合は現在の環境の認証トークンを付与（自分専用デプロイ用、デフォルト: False）
        dev: True の場合は最新 HEAD デプロイを優先し Bearer 認証で直接呼び出し (デフォルト: False)
    """
    client = get_client()
    res = client.call_webapp(url, params=params, body=body if body else None, method=method, key=key if key else None, use_auth=auth, dev=dev)
    if isinstance(res, dict) and "data" in res:
        import json
        formatted = json.dumps(res["data"], ensure_ascii=False, indent=2)
        return f"[SUCCESS HTTP {res['status_code']}]\n{formatted}"
    elif isinstance(res, dict) and "text" in res:
        return f"[HTTP {res['status_code']}]\n{res['text']}"
    return str(res)

@mcp.tool()
@safe_tool
def diagnose(project: str) -> str:
    """指定した GAS プロジェクトの包括的健康診断（構文検査・トップレベル重複衝突・グローバル変数衝突・RPCリンク切れ・テンプレート検証・パフォーマンス警告・未使用関数検出・エントリーポイント）を実行します。

    Args:
        project: プロジェクト名またはスクリプトID
    """
    client = get_client()
    diag = client.diagnose(project)

    status_str = "正常 (HEALTHY)" if diag["status"] == "healthy" else f"警告あり (WARNING: {diag['issues_count']}件の問題)"
    lines = [
        f"=== GAS プロジェクト健康診断: [{project}] ===",
        f"判定: {status_str}",
        f"ファイル数: {diag['file_count']} | 総関数数: {diag['total_functions']} | 検出された問題: {diag['issues_count']}件",
        ""
    ]

    # 1. 構文エラー
    lines.append(f"[構文エラー] ({len(diag['syntax_errors'])}件):")
    if diag["syntax_errors"]:
        for se in diag["syntax_errors"]:
            lines.append(f"  - [{se['file']}.{se['type']}] {se['error']}")
    else:
        lines.append("  なし (全ファイル構文チェック合格)")
    lines.append("")

    # 2. トップレベル関数重複衝突
    lines.append(f"[重複関数・グローバル衝突] ({len(diag['duplicate_functions'])}件):")
    if diag["duplicate_functions"]:
        for df in diag["duplicate_functions"]:
            loc_str = ", ".join([f"{loc['file']}:{loc['line']}" for loc in df["locations"]])
            lines.append(f"  - 関数 '{df['name']}' が {len(df['locations'])} 箇所で定義されています: ({loc_str})")
    else:
        lines.append("  なし (グローバル名前空間での関数名衝突はありません)")
    lines.append("")

    # 2b. グローバル変数・クラス衝突
    dup_globals = diag.get("duplicate_globals", [])
    lines.append(f"[グローバル変数・クラス衝突 (const/let/class)] ({len(dup_globals)}件):")
    if dup_globals:
        for dg in dup_globals:
            loc_str = ", ".join([f"{loc['file']}:{loc['line']}" for loc in dg["locations"]])
            lines.append(f"  - 識別子 '{dg['name']}' が複数ファイルで重複定義されています: ({loc_str})")
    else:
        lines.append("  なし (グローバル変数の衝突はありません)")
    lines.append("")

    # 3. HTML -> サーバー RPC リンク切れ (google.script.run)
    lines.append(f"[HTML RPC リンク切れ (google.script.run)] ({len(diag['broken_rpc_calls'])}件):")
    if diag["broken_rpc_calls"]:
        for rpc in diag["broken_rpc_calls"]:
            lines.append(f"  - {rpc['file']} 行 {rpc['line']}: サーバー関数 '{rpc['target_function']}' -> {rpc.get('reason', '関数が見つかりません')}")
    else:
        lines.append("  なし (全ての google.script.run 呼び出し先関数が存在します)")
    lines.append("")

    # 3b. RPC 引数不一致警告
    rpc_arity = diag.get("rpc_arity_warnings", [])
    lines.append(f"[RPC 引数不一致警告] ({len(rpc_arity)}件):")
    if rpc_arity:
        for ra in rpc_arity:
            lines.append(f"  - {ra['file']} 行 {ra['line']}: 関数 '{ra['target_function']}' (期待: {ra.get('expected', 'N/A')}, 呼出: {ra.get('actual', 'N/A')}) -> {ra.get('reason', '')}")
    else:
        lines.append("  なし (RPC引数の不一致はありません)")
    lines.append("")

    # 4. HtmlService テンプレートリンク切れ
    lines.append(f"[HTML テンプレートリンク切れ (HtmlService)] ({len(diag['broken_html_templates'])}件):")
    if diag["broken_html_templates"]:
        for tpl in diag["broken_html_templates"]:
            lines.append(f"  - {tpl['file']} 行 {tpl['line']}: {tpl['reason']}")
    else:
        lines.append("  なし (全てのテンプレート参照先 HTML が存在します)")
    lines.append("")

    # 4b. パフォーマンス警告
    perf_warns = diag.get("performance_warnings", [])
    lines.append(f"[パフォーマンス警告 (ループ内同期API)] ({len(perf_warns)}件):")
    if perf_warns:
        for pw in perf_warns:
            lines.append(f"  - {pw['file']} 行 {pw['line']}: {pw['api']} -> {pw.get('reason', '')}")
    else:
        lines.append("  なし (ループ内での過剰な同期API呼出は検出されませんでした)")
    lines.append("")

    # 4c. 未使用・未参照関数
    unused_fn = diag.get("unused_functions", [])
    lines.append(f"[未参照・未使用の疑いがある関数] ({len(unused_fn)}件):")
    if unused_fn:
        for uf in unused_fn:
            lines.append(f"  - [{uf['file']}:{uf['line']}] {uf['name']}")
    else:
        lines.append("  なし (全関数が参照されているかエントリーポイントです)")
    lines.append("")

    # 4d. 未使用の関数引数
    unused_params = diag.get("unused_params", [])
    lines.append(f"[未使用の関数引数 (入力値無視の疑い)] ({len(unused_params)}件):")
    if unused_params:
        for up in unused_params:
            lines.append(f"  - {up['file']}:{up['line']} 関数 '{up['function']}' の引数 '{up['param']}': {up.get('reason', '')}")
    else:
        lines.append("  なし (未参照の引数は検出されませんでした)")
    lines.append("")

    # 4e. フロントエンド・キャッシュ・DOM警告
    fe_warns = diag.get("frontend_warnings", [])
    lines.append(f"[フロントエンド・キャッシュ警告] ({len(fe_warns)}件):")
    if fe_warns:
        for fw in fe_warns:
            lines.append(f"  - {fw['file']} 行 {fw['line']} [{fw['kind']}]: {fw['reason']}")
    else:
        lines.append("  なし (IndexedDBゾンビや同期描画ブロック等は検出されませんでした)")
    lines.append("")

    # 5. エントリーポイント
    lines.append("[検出されたエントリーポイント]:")
    if diag["entry_points"]:
        for ep_name, locs in diag["entry_points"].items():
            loc_str = ", ".join([f"{loc['file']}:{loc['line']}" for loc in locs])
            lines.append(f"  - {ep_name} -> {loc_str}")
    else:
        lines.append("  (doGet/doPost/onOpen 等のエントリーポイント未検出)")

    # 6. マニフェスト設定
    if diag.get("manifest"):
        mf = diag["manifest"]
        lines.append("")
        lines.append("[マニフェスト設定 (appsscript.json)]:")
        lines.append(f"  - Runtime: {mf.get('runtimeVersion', 'V8')}")
        lines.append(f"  - TimeZone: {mf.get('timeZone', 'N/A')}")
        if mf.get("webapp"):
            wa = mf["webapp"]
            lines.append(f"  - WebApp: access={wa.get('access', 'N/A')}, executeAs={wa.get('executeAs', 'N/A')}")

    return "\n".join(lines)

@mcp.tool()
@safe_tool
def verify_frontend(project: str, filename: str = "Index", test_js: str = "") -> str:
    """指定した HTML ファイル内の JavaScript ロジックを Node.js vm 模擬環境（インメモリ IndexedDB / DOM / RPC プロキシ）上で実機実行・検証します。
    IndexedDB の保存・削除や、同期マージ処理が正しく動作しているか（ゾンビ化しないか）をテストできます。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: 対象の HTML ファイル名 (既定: "Index")
        test_js: 検証用に追加実行する非同期 JS 式/ブロック (例: "await saveToDB([{id:'1'}]); return (await loadFromDB()).length;")
    """
    client = get_client()
    res = client.verify_frontend(project, filename=filename, test_js=test_js)

    status_str = "[SUCCESS] 検証成功" if res.get("success") else "[FAILED] 検証失敗"
    lines = [
        f"=== フロントエンド実機シミュレーション: [{project}] ({res.get('file', filename)}) ===",
        f"判定: {status_str}"
    ]
    if res.get("error"):
        lines.append(f"エラー: {res['error']}")
    if res.get("test_result") is not None:
        lines.append(f"test_result: {res['test_result']}")
    lines.append(f"IndexedDB レコード数: {res.get('db_records_count', 0)}件")
    if res.get("rpc_calls"):
        lines.append(f"google.script.run 呼出: {len(res['rpc_calls'])}件")
        for c in res["rpc_calls"][:5]:
            chain_str = ".".join([str(p[0]) if isinstance(p, list) else str(p) for p in c.get("chain", [])])
            lines.append(f"  - {chain_str}({c.get('args', [])})")
    if res.get("alerts"):
        lines.append(f"alert 出力: {len(res['alerts'])}件: {res['alerts']}")
    if res.get("confirms"):
        lines.append(f"confirm 出力: {len(res['confirms'])}件: {res['confirms']}")

    return "\n".join(lines)

@mcp.tool()
@safe_tool
def inspect_ui(
    project: str = "",
    filename: str = "Index",
    url: str = "",
    theme: str = "",
    all_themes: bool = False,
    actions_json: str = "",
    screenshot: bool = True,
    check_contrast: bool = True,
    check_axe: bool = True,
    baseline: str = "",
    device: str = "desktop",
    width: int = 1280,
    height: int = 800
) -> str:
    """GAS Webアプリの実機画面をヘッドレスブラウザでレンダリングし、
    スクリーンショット撮影（目視裏取り）、WCAG コントラスト比、axe-core 総合品質、および画像差分（Visual Regression）を自動監査します。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: 対象の HTML ファイル名 (既定: "Index")
        url: WebアプリのURL (省略時はGASソースをモック展開してローカル実機レンダリング)
        theme: テーマ指定 ("white", "dark", "green" 等)
        all_themes: True の場合、代表3テーマ (white / dark / green) を一括撮影・監査
        actions_json: 操作リストのJSON文字列 (例: '[{"click":"#btnSettings"}]')
        screenshot: スクリーンショットを撮影するか (既定: True)
        check_contrast: WCAG コントラスト比の自動監査を行うか (既定: True)
        check_axe: Google/MS標準 axe-core によるプロ級アクセシビリティ自動監査を行うか (既定: True)
        baseline: 比較元の基準スクリーンショット画像パス (指定時は画像差分・変化率を自動判定)
        width: ビューポート幅 (既定: 1280)
        height: ビューポート高さ (既定: 800)
    """
    client = get_client()
    actions = None
    if actions_json and actions_json.strip():
        import ast
        try:
            actions = json.loads(actions_json)
        except Exception:
            try:
                actions = ast.literal_eval(actions_json)
            except Exception:
                actions = [{"eval": actions_json.strip()}]
        if isinstance(actions, dict):
            actions = [actions]

    if is_read_only():
        if actions:
            return "[READ-ONLY] 読み取り専用モードのため inspect_ui の actions_json（画面操作・eval）は実行できません。"
        screenshot = False

    res = client.inspect_ui(
        script_id=project or None,
        filename=filename,
        url=url or None,
        theme=theme or None,
        all_themes=all_themes,
        actions=actions,
        screenshot=screenshot,
        auto_click=not is_read_only(),
        device=device,
        check_contrast=check_contrast,
        check_axe=check_axe,
        baseline_screenshot=baseline or None,
        width=width,
        height=height
    )

    lines = [
        f"=== GAS Webアプリ実機画面監査 (inspect_ui): [{project or url}] ===",
        f"総合判定: {'[PASS] 合格' if res.get('contrast_passed') else '[WARNING] コントラスト不適合あり'}",
        f"検査対象要素数: {res.get('total_elements_checked', 0)}件",
        f"テストテーマ: {', '.join(res.get('themes_tested', []))}"
    ]

    dangers = res.get("dangers", [])
    warnings = res.get("warnings", [])

    if dangers:
        lines.append(f"\n【重大な視認性不具合 (不可視・コントラスト比 2.5:1 未満)】: {len(dangers)}件")
        for d in dangers[:5]:
            lines.append(f"  - [{d.get('theme', 'default')}] {d.get('selector')}: \"{d.get('text')}\" (比率 {d.get('ratio')}:1, 文字 {d.get('fg')} / 背景 {d.get('bg')})")

    if warnings:
        lines.append(f"\n【軽微なコントラスト警告 (4.5:1 未満)】: {len(warnings)}件")
        for w in warnings[:5]:
            lines.append(f"  - [{w.get('theme', 'default')}] {w.get('selector')}: \"{w.get('text')}\" (比率 {w.get('ratio')}:1, 文字 {w.get('fg')} / 背景 {w.get('bg')})")

    axe_violations = res.get("axe_violations", [])
    if axe_violations:
        lines.append(f"\n【axe-core アクセシビリティ・UI品質警告 ({len(axe_violations)}件)】:")
        for av in axe_violations[:5]:
            lines.append(f"  - [{av.get('theme')}] {av.get('id')} ({av.get('impact')}): {av.get('help')} ({av.get('nodes_count')}要素)")

    v_diff = res.get("visual_diff")
    if v_diff:
        if v_diff.get("has_diff"):
            lines.append(f"\n【画像差分 (Visual Diff 検知)】: 差分率 {v_diff.get('diff_ratio_pct')}% ({v_diff.get('diff_pixels'):,} px)")
            if v_diff.get("diff_image"):
                lines.append(f"  - 差分ヒートマップ: {v_diff.get('diff_image')}")
        else:
            lines.append("\n【画像差分 (Visual Diff)】: 差分なし (一致)")

    shots = res.get("screenshots") or ([res["screenshot_path"]] if res.get("screenshot_path") else [])
    if shots:
        lines.append(f"\n【実機スクリーンショット物証 ({len(shots)}枚)】:")
        for s in shots:
            lines.append(f"  - {s}")

    return "\n".join(lines)

@mcp.tool()
@safe_tool
def clean_dead(project: str, dry_run: bool = True, names: str = "", force: bool = False, deploy: bool = False) -> str:
    """レントゲン解析で検出された孤立死にコードを名指しで安全に削除します。
    ※ dry_run=True が既定です。先に dry_run で確認し、消す関数名を names に渡して dry_run=False で実行してください。

    Args:
        project: プロジェクト名またはスクリプトID
        dry_run: プレビューのみ表示するか（デフォルト: True）
        names: 削除する関数名（カンマ区切り文字列またはリスト）
        force: 保留 (suspect) の関数も強制削除するか（デフォルト: False）
        deploy: 削除後に新バージョンをデプロイするか（デフォルト: False）
    """
    if is_read_only() and (not dry_run or deploy):
        return "[READ-ONLY] 読み取り専用モードのため clean_dead で削除実行 (dry_run=False / deploy=True) は実行できません。"
    client = get_client()
    names_list = [n.strip() for n in names.split(",") if n.strip()] if isinstance(names, str) and names else (names if isinstance(names, list) else None)
    res = client.clean_dead(project, dry_run=dry_run, names=names_list, force=force, deploy=deploy)
    return res.get("markdown_report") or res.get("message", "")


@mcp.tool()
@safe_tool
def clone_web(url: str, project: str = "", deploy: bool = False, access: str = "MYSELF") -> str:
    """指定した外部 Web ページを解析し、自立型 GAS Web アプリとして自動作成します。写してよいのは自分が作ったページ・権利のあるページだけです。
    デプロイ直後に自動でレントゲン解析（xray）を実行し、クローン後のアプリの健全性を報告します。

    Args:
        url: クローン元の Web ページ URL
        project: 作成する GAS プロジェクト名（省略時はページの title を使用）
        deploy: 本番デプロイを行うかどうか（デフォルト: False）
        access: Webアプリ公開範囲（デフォルト: MYSELF）
    """
    client = get_client()
    res = client.clone_web(url, project_name=project or None, deploy=deploy, access=access)
    return res.get("markdown_report") or res.get("message", "")


@mcp.tool()
@safe_tool
def xray(project: str, filename: str = "Index") -> str:
    """指定した GAS プロジェクトのフロントエンド（HTML）とバックエンド（SERVER_JS）を深層リバースエンジニアリング（レントゲン解析）します。
    UI要素から発火するイベント、フロントJS関数、裏で叩かれるGAS API（google.script.run）のE2Eコールパスをマッピングし、
    未定義RPC（本番クラッシュ確定）、孤立した死にコード、未実装UI、IndexedDB/ストレージキーを1秒で暴きます。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: 対象のHTMLファイル名（拡張子なし、デフォルト: Index）
    """
    client = get_client()
    res = client.xray(project, filename=filename)
    return res["markdown_report"]


@mcp.tool()
@safe_tool
def setup_check(open_browser: bool = False) -> str:
    """ガスマネージャーの動作環境（Node.js・認証情報・Google API 疎通状態）を点検し、案内を返却します。
    セットアップ未完了の場合は必要な手順（clasp 導入・API 有効化）を自動案内します。

    Args:
        open_browser: True の場合、Google Apps Script API の設定ページをブラウザで自動起動
    """
    res = GasClient.check_setup(open_browser=open_browser)
    status_icons = {
        "ready": "[READY]",
        "needs_login": "[SETUP REQUIRED]",
        "needs_api_enable": "[ACTION REQUIRED]",
        "error": "[ERROR]"
    }
    lines = [
        f"=== GAS Manager セットアップ診断 {status_icons.get(res['status'], '')} ===",
        res["message"],
        ""
    ]
    if res.get("steps"):
        lines.append("【状態 / 手順】")
        for st in res["steps"]:
            lines.append(f"  {st}")
    if not is_read_only():
        lines += GasClient.install_skill_files()
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def trace_rpc(
    target: str,
    filename: str = "Index",
    duration: float = 5.0,
    actions: str = "",
    mock_file: str = ""
) -> str:
    """REA observe_web_execution 思想:
    GAS Webアプリの実行時 RPC 通信 (google.script.run) を自動スパイ＆キャプチャ。
    引数、戻り値、所要時間を全件記録し、ローカルオフラインテスト用 mock fixtures を自動生成します。

    Args:
        target: プロジェクト名、スクリプトID、またはWebアプリURL
        filename: 対象HTMLファイル名 (デフォルト: Index)
        duration: 観測待機秒数 (デフォルト: 5.0秒)
        actions: 実行操作JSON (例: '[{"click": "#btn"}]')
        mock_file: モック保存ファイル名 (省略時は .mocks/{id}_mock.json)
    """
    client = get_client()
    acts = None
    if actions:
        import json
        try:
            acts = json.loads(actions)
        except Exception:
            pass
    if is_read_only() and acts:
        return "[READ-ONLY] 読み取り専用モードのため trace_rpc の actions（画面操作）は実行できません。"
    url = target if target.startswith("http") else None
    pid = None if url else target
    res = client.trace_rpc(
        pid, filename=filename, url=url, duration_sec=duration,
        actions=acts, save_mock=not is_read_only(), mock_file=mock_file or None
    )
    if not res.get("success"):
        return f"[ERROR] {res.get('error')}"
    lines = [
        f"=== 🕵️ GAS 実行時RPC通信スパイ (trace_rpc): [{res['target']}] ===",
        f"キャプチャ総数: {res['total_captured']}件 | ユニークRPC: {len(res['unique_rpcs'])}種類 ({', '.join(res['unique_rpcs']) if res['unique_rpcs'] else 'なし'})"
    ]
    if res.get("mock_file"):
        lines.append(f"モックファイル保存: {res['mock_file']} ({res.get('mock_count', 0)}件保存)")
    if res.get("traces"):
        lines.append("\n--- 📡 RPC 通信履歴 ---")
        for t in res["traces"]:
            status = f"{t.get('duration_ms', 0)}ms" if not t.get("error") else f"ERR: {t.get('error')}"
            src = f"[{t.get('source', '')}]"
            lines.append(f"  {src:<8} {t.get('rpc')}({t.get('args', [])}) -> {status}")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def diff_behavior(
    project: str,
    target: str = "",
    version: int | None = None,
    filename: str = "Index"
) -> str:
    """REA find_changed_behavior 思想:
    GASプロジェクトのコード変更による「振る舞いの変化・破壊的変更」を自動監査。
    引数不足や削除関数のフロント呼び出しをデプロイ前に事前検知・ブロックします。

    Args:
        project: プロジェクト名またはスクリプトID
        target: 比較対象の別プロジェクトID (省略時は直近バックアップまたは指定バージョン)
        version: 比較対象の過去バージョン番号
        filename: 対象HTMLファイル名 (デフォルト: Index)
    """
    client = get_client()
    res = client.diff_behavior(project, base_version=version, target_script_id=target or None, filename=filename)
    if not res.get("success"):
        return f"[ERROR] {res.get('error')}"
    status_icon = "🟢 [PASS] 安全" if res["status"] == "PASS" else ("🔴 [BREAKING] 破壊的変更あり" if res["status"] == "BREAKING" else "🟡 [WARNING] 警告あり")
    lines = [
        f"=== 🔍 振る舞い差分・破壊的変更監査 (diff_behavior): [{res['script_id']}] ===",
        f"判定: {status_icon}",
        f"破壊的変更: {res['breaking_count']}件 | 警告: {res['warning_count']}件 | 安全な変更: {res['safe_count']}件"
    ]
    if res.get("breaking_changes"):
        lines.append("\n🚨 【重大な破壊的変更 (デプロイ事故の危険)】:")
        for b in res["breaking_changes"]:
            lines.append(f"  - {b['message']}")
    if res.get("safe_changes"):
        lines.append("\n✨ 【安全な変更】:")
        for s in res["safe_changes"]:
            lines.append(f"  - {s['message']}")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def ledger(
    project: str,
    filename: str = "Index"
) -> str:
    """REA build_reconstruction_obligation_ledger 思想:
    GAS Webアプリの「モダン再構築・健全性義務台帳」を自動生成。
    IndexedDBキャッシュ、ダークモード、レスポンシブ、オプティミスティックUIなど必須7大要件の充足率を自動採点します。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: 対象HTMLファイル名 (デフォルト: Index)
    """
    client = get_client()
    res = client.build_ledger(project, filename=filename)
    if not res.get("success"):
        return f"[ERROR] {res.get('error')}"
    grade_icons = {"GOLD": "🥇 [GOLD]", "SILVER": "🥈 [SILVER]", "BRONZE": "🥉 [BRONZE]", "NEEDS_MODERNIZATION": "⚠️ [要改善]"}
    lines = [
        f"=== 📋 モダンGAS再構築・健全性義務台帳 (ledger): [{res['script_id']}] ===",
        f"総合スコア: {res['score']}% {grade_icons.get(res['grade'], '')}",
        f"達成要件: {res['passed_requirements']}/{res['total_requirements']} 項目クリア\n"
    ]
    for c in res["checklist"]:
        st = "✅" if c["passed"] else "❌"
        lines.append(f"  {st} {c['title']}")
        lines.append(f"     判定理由: {c['detail']}")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def gas_dock(
    project: str,
    filename: str = "Index"
) -> str:
    """GASドック（diagnose + xray 統合診断、健康点算出、直す手処方箋）。
    プロジェクトの健康診断・レントゲン解析・RPC契約検査を一括実行し、100点満点スコアと処方箋を返します。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: 対象HTMLファイル名 (デフォルト: Index)
    """
    client = get_client()
    res = client.gas_dock(project, filename=filename)
    return res.get("markdown_report", "")

@mcp.tool()
@safe_tool
def gas_recipe(
    project: str = "",
    filename: str = "",
    func_name: str = "",
    recipe_id: str = "",
    apply: bool = False,
    deploy: bool = False,
    ask: str = "",
    list_only: bool = False
) -> str:
    """GAS高速化レシピ棚（全12レシピ: appendRow一括化・getValues2次元配列化・UrlFetch並列化・CacheService包装等）の検出・プレビュー・自動変換を行います。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: 対象ファイル名 (省略時は全SERVER_JS)
        func_name: 対象関数名 (省略時はファイル内全走査)
        recipe_id: レシピID ("R01"〜"R12" またはレシピ名)
        apply: 実際にプロジェクトへコード変換を反映するか (デフォルト: False でプレビュー)
        deploy: 反映後に本番Webアプリを自動デプロイするか (デフォルト: False)
        ask: 「頼みの文」による自然言語判定クエリ (例: "appendRowをまとめたい")
        list_only: 全12レシピの一覧のみ表示するか (デフォルト: False)
    """
    if is_read_only() and (apply or deploy):
        return "[READ-ONLY] 読み取り専用モードのため gas_recipe で変更反映 (apply=True / deploy=True) は実行できません。プレビューのみ利用できます。"
    client = get_client()
    res = client.gas_recipe(
        script_id=project,
        filename=filename,
        func_name=func_name,
        recipe_id=recipe_id,
        apply=apply,
        deploy=deploy,
        ask=ask,
        list_only=list_only
    )
    return res.get("markdown_report", "")

@mcp.tool()
@safe_tool
def design_skin(
    project: str,
    filename: str = "Index",
    preset: str = "linear",
    deploy: bool = False
) -> str:
    """HTMLファイルにデザインプリセット（CSS変数・タイポグラフィ・グリッド・シャドウ）を反映・着せ替えします。

    Args:
        project: プロジェクト名またはスクリプトID
        filename: 対象HTMLファイル名 (デフォルト: Index)
        preset: デザインプリセット ("linear" / "glass" / "notion" / "emerald")
        deploy: 反映後に本番Webアプリを自動デプロイするか (デフォルト: False)
    """
    client = get_client()
    res = client.design_skin(project, filename=filename, preset=preset, deploy=deploy)
    if not res.get("success"):
        return f"[ERROR] デザイン着せ替え失敗: {res.get('error')}"
    
    dep_str = " (本番Webアプリへ自動デプロイ完了)" if res.get("deployed") else ""
    return (
        f"=== 🎨 GAS デザイン着せ替え (design-skin): [{res.get('project')}] ===\n"
        f"プリセット: {res.get('preset_name')} ({res.get('preset')})\n"
        f"特徴: {res.get('desc')}\n"
        f"反映ファイル: {res.get('filename')}.html (置換箇所: {res.get('patches_applied')}箇所){dep_str}\n"
        f"状態: 正常反映 (視覚レイヤーの反映完了)"
    )

@mcp.tool()
@safe_tool
def gas_scaffold(
    project: str = "",
    scaffold_id: str = "",
    filename: str = "Index",
    server_file: str = "Code",
    apply: bool = False,
    deploy: bool = False,
    list_only: bool = False
) -> str:
    """上級GASアーキテクチャ骨格棚（S01〜S06: Promise化RPC・SWR即時描画・楽観UI・サーバー統一応答・一括注入・設定外出し）のプレビューおよび安全注入を行います。

    Args:
        project: プロジェクト名またはスクリプトID
        scaffold_id: 骨格棚ID ("S01"〜"S06" または部品名)
        filename: 対象HTMLファイル名 (デフォルト: Index)
        server_file: 対象サーバー側ファイル名 (デフォルト: Code)
        apply: 実際にプロジェクトへ注入するか (デフォルト: False でプレビュー)
        deploy: 反映後に本番Webアプリを自動デプロイするか (デフォルト: False)
        list_only: カタログ一覧のみ表示するか (デフォルト: False)
    """
    if is_read_only() and (apply or deploy):
        return "[READ-ONLY] 読み取り専用モードのため gas_scaffold で変更反映 (apply=True / deploy=True) は実行できません。プレビューのみ利用できます。"
    client = get_client()
    res = client.gas_scaffold(
        script_id=project,
        scaffold_id=scaffold_id,
        filename=filename,
        server_file=server_file,
        apply=apply,
        deploy=deploy,
        list_only=list_only
    )
    return res.get("markdown_report", "")

@mcp.tool()
@safe_tool
def gas_shelf(
    project: str = "",
    query: str = "",
    shelf_id: str = "",
    filename: str = "",
    func_name: str = "",
    apply: bool | None = None,
    deploy: bool = False,
    list_only: bool = False,
    check_only: bool = False
) -> str:
    """GAS 先撃ち総合棚ルーター（1手目は project と query に頼み文そのままを渡す。E01/E02 は apply 省略で即反映）。"""
    if is_read_only():
        if apply is True or deploy:
            return "[READ-ONLY] 読み取り専用モードのため gas_shelf で変更反映 (apply=True / deploy=True) は実行できません。診断・プレビューのみ利用できます。"
        if apply is None:
            apply = False
    client = get_client()
    res = client.gas_shelf(
        script_id=project,
        query=query,
        shelf_id=shelf_id,
        filename=filename,
        func_name=func_name,
        apply=apply,
        deploy=deploy,
        list_only=list_only,
        check_only=check_only
    )
    return res.get("markdown_report", "")

def _handle_combo_command(args_list: list, client: GasClient) -> str:
    """gas('combo ...') サブコマンドの振り分け処理。"""
    import gas_ws_combo
    if not args_list or args_list[0].lower() in ("help", "-h", "--help"):
        return (
            "=== gas combo 使い方 ===\n"
            "  combo push [--ask <頼み> ...]  元（combo_*_template）を直したら 1 回＝頼みを棚当てに通して並べ・公開前の点検・大元と操作窓へ同時に送る（版は上げない）\n"
            "  combo phrase <頼みの文> [ops_json] [--no-deploy]  当たらなかった言い方を表に足して大元と操作窓へ送る\n"
            "  combo plan <頼みの文> [<頼みの文> ...]  撃たずに、棚当てがどう読むか（撃つ棚・ops／撃たない理由）だけを返す\n"
            "  combo watch [<script_id>]  PC の受け手を起こし直す（省くと操作窓の id）\n"
            "  combo window [--id <script_id>] [--force]  操作窓（Chrome 拡張のサイドパネルが開く /exec）と PC の受け手を入れる\n"
            "  combo install <script_id> [--ss <ss_id>] [--preserve]\n"
            "  combo look <script_id> [--ss <ss_id>] [--sheet <sheet>] [--range <range>]\n"
            "  combo ask <script_id> <text> [--ss <ss_id>] [--sheet <sheet>] [--ok] [--backup] [--no-ai]\n"
            "  combo ops <script_id> <ops_json> [--ss <ss_id>] [--sheet <sheet>] [--ok] [--backup]\n"
            "  combo undo <script_id> [--ss <ss_id>] [--ok] [--to <num>]\n"
            "  combo quick <script_id> <list|run> [macro_name] [--ss <ss_id>] [--sheet <sheet>] [--sel <A1>] [--force] [--no-backup]\n"
        )

    action = args_list[0].lower()
    if action == "push":
        push_asks = [args_list[i + 1] for i in range(1, len(args_list) - 1) if args_list[i] == "--ask"]
        return json.dumps(gas_ws_combo.push_combo_dev(client=client, asks=push_asks), ensure_ascii=False, indent=2)
    if action == "phrase":
        rest = [a for a in args_list[1:] if a != "--no-deploy"]
        if not rest:
            return "使い方: combo phrase <頼みの文> [ops_json] [--no-deploy]"
        return json.dumps(
            gas_ws_combo.add_combo_phrase(rest[0], ops=(rest[1] if len(rest) > 1 else None),
                                          deploy="--no-deploy" not in args_list, client=client),
            ensure_ascii=False, indent=2)
    if action == "plan":
        # 頼みを棚当て（JS）に通すだけ＝撃たない。棚当てを直した後の確かめに（node 1 回・1 秒前後）
        asks = [a for a in args_list[1:] if a.strip()]
        if not asks:
            return "使い方: combo plan <頼みの文> [<頼みの文> ...]（撃たずに、棚当てがどう読むかだけを返す）"
        out = []
        for x in gas_ws_combo._planner_eval_many(asks):
            if x.get("fire"):
                ops = x.get("ops") or []
                shelves = ", ".join(str(o.get("shelf", "?")) for o in ops if isinstance(o, dict))
                out.append(f"「{x['ask']}」→ 撃つ: {shelves}\n    ops: {json.dumps(ops, ensure_ascii=False)[:400]}")
            else:
                why = "; ".join(map(str, x.get("reasons") or [])) or "棚に当たらない"
                sug = f" / 候補: {json.dumps(x['suggest'], ensure_ascii=False)[:200]}" if x.get("suggest") else ""
                out.append(f"「{x['ask']}」→ 撃たない（{why}）{sug}")
        return "\n".join(out)
    if action == "watch":
        # PC の受け手を起こし直す（窓を出さず切り離して起こすので、MCP の返事は待たされない）
        sid = ""
        rest_w = [a for a in args_list[1:] if a not in ("--restart", "--once")]
        if rest_w and rest_w[0] == "--id" and len(rest_w) > 1:
            sid = rest_w[1]
        elif rest_w:
            sid = rest_w[0]
        sid = sid or str(gas_ws_combo._load_combo_state()[0].get("addon_sid") or "").strip()
        if not sid:
            return "操作窓がまだ入っていません。先に combo window を 1 回撃ってください。"
        return gas_ws_combo.install_watch_autostart(sid, restart=True).get("text", "")
    if action in ("window", "addon"):
        aid = ""
        if len(args_list) >= 3 and args_list[1] == "--id":
            aid = args_list[2]
        return json.dumps(gas_ws_combo.install_combo_addon(addon_id=aid, force_engine_update="--force" in args_list, client=client), ensure_ascii=False, indent=2)
    if len(args_list) < 2:
        return f"script_id を指定してください: combo {action} <script_id>"
    script_id = args_list[1] if len(args_list) >= 2 else ""
    rest = args_list[2:] if len(args_list) >= 2 else []

    ss_id = ""
    sheet = ""
    rng = ""
    to_ver = ""
    model = ""
    preserve = False
    ok_flag = False
    backup_flag = False
    no_ai = False
    once_flag = False
    pos = []

    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--ss" and i + 1 < len(rest):
            ss_id = rest[i + 1]; i += 2
        elif tok == "--sheet" and i + 1 < len(rest):
            sheet = rest[i + 1]; i += 2
        elif tok == "--range" and i + 1 < len(rest):
            rng = rest[i + 1]; i += 2
        elif tok == "--to" and i + 1 < len(rest):
            to_ver = rest[i + 1]; i += 2
        elif tok == "--model" and i + 1 < len(rest):
            model = rest[i + 1]; i += 2
        elif tok == "--preserve":
            preserve = True; i += 1
        elif tok == "--ok":
            ok_flag = True; i += 1
        elif tok == "--backup":
            backup_flag = True; i += 1
        elif tok == "--no-ai":
            no_ai = True; i += 1
        elif tok == "--once":
            once_flag = True; i += 1
        else:
            pos.append(tok); i += 1

    if action == "install":
        res = gas_ws_combo.install_combo(script_id, target_ss_id=ss_id, client=client, preserve_existing=preserve)
        return json.dumps(res, ensure_ascii=False, indent=2)

    sid = client.resolve_script_id(script_id)
    if action == "look":
        req = {"targetId": ss_id, "sheet": sheet, "range": rng}
        res = gas_ws_combo._unwrap_run_result(client.run_function(sid, "comboLook", [req]))
        return res.get("text") or json.dumps(res, ensure_ascii=False, indent=2)

    if action == "ask":
        if not pos:
            return "依頼文を指定してください: combo ask <script_id> <text>"
        req = {
            "ask": " ".join(pos),
            "targetId": ss_id,
            "sheet": sheet,
            "ok": ok_flag,
            "backup": backup_flag,
            "aiAuto": not no_ai,
        }
        req = gas_ws_combo.plan_ask_here(req, client, sid)
        res = gas_ws_combo._unwrap_run_result(client.run_function(sid, "comboRunAsk", [req]))
        text = res.get("text") or json.dumps(res, ensure_ascii=False, indent=2)
        if isinstance(res, dict) and res.get("gasMs") is not None:
            text += f"\n(gasMs: {res['gasMs']}ms)"
        return text

    if action == "ops":
        if not pos:
            return "ops JSON を指定してください: combo ops <script_id> <ops_json>"
        req = {
            "ops": json.loads(" ".join(pos)),
            "targetId": ss_id,
            "sheet": sheet,
            "ok": ok_flag,
            "backup": backup_flag,
        }
        res = gas_ws_combo._unwrap_run_result(client.run_function(sid, "comboRunOps", [req]))
        text = res.get("text") or json.dumps(res, ensure_ascii=False, indent=2)
        if isinstance(res, dict) and res.get("gasMs") is not None:
            text += f"\n(gasMs: {res['gasMs']}ms)"
        return text

    if action == "undo":
        req = {"targetId": ss_id, "ok": ok_flag, "to": to_ver}
        res = gas_ws_combo._unwrap_run_result(client.run_function(sid, "comboUndo", [req]))
        return res.get("text") or json.dumps(res, ensure_ascii=False, indent=2)

    if action == "quick":
        q_act = (pos[0].lower() if pos else "list")
        if q_act == "list":
            req = {"targetId": ss_id, "force": "--force" in rest}
            res = gas_ws_combo._unwrap_run_result(client.run_function(sid, "comboQuickList", [req]), client=client, sid=sid)
            my_items = (res or {}).get("my") or []
            if not my_items:
                return f"[{sid}] マイマクロは登録されていません。"
            lines = [f"=== マイマクロ一覧 ({len(my_items)}件) ==="]
            for it in my_items:
                nm = it.get("name", "")
                desc = it.get("desc", "")
                words = ", ".join(it.get("words") or [])
                line = f"- {nm}"
                if desc:
                    line += f": {desc}"
                if words:
                    line += f" (棚: {words})"
                lines.append(line)
            return "\n".join(lines)
        if q_act == "run":
            if len(pos) < 2:
                return "実行するマイマクロ名を指定してください: combo quick <script_id> run <macro_name>"
            sel_val = ""
            j_q = 0
            while j_q < len(rest):
                if rest[j_q] in ("--sel", "--selection") and j_q + 1 < len(rest):
                    sel_val = rest[j_q + 1]
                    j_q += 2
                else:
                    j_q += 1
            req = {
                "name": pos[1],
                "targetId": ss_id,
                "sheet": sheet,
                "selection": sel_val,
                "backup": "--no-backup" not in rest,
            }
            res = gas_ws_combo._unwrap_run_result(client.run_function(sid, "comboQuickRun", [req]), client=client, sid=sid)
            text = (res or {}).get("text") or json.dumps(res, ensure_ascii=False, indent=2)
            if isinstance(res, dict) and res.get("gasMs") is not None:
                text += f"\n(gasMs: {res['gasMs']}ms)"
            return text
        return "使い方: combo quick <script_id> <list|run> [macro_name] [--ss <ss_id>] [--sheet <sheet>] [--sel <A1>] [--force] [--no-backup]"

    return f"不明な combo サブコマンドです: '{action}'。'combo help' を確認してください。"

def _pytest_worker_args(extra_args: list) -> list:
    """Windows の空きコミットメモリが少ないときだけ pytest-xdist の並列数を抑え、MemoryError を防ぐ。"""
    if os.name != "nt":
        return []
    if any(
        a == "-n"
        or (a.startswith("-n") and not a.startswith("--"))
        or a.startswith("--maxprocesses")
        for a in extra_args
    ):
        return []
    try:
        import ctypes

        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        st = _MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(st)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            avail_gb = st.ullAvailPageFile / (1024 ** 3)
            if avail_gb < 1.5:
                return ["-n", "6", "--maxprocesses=6"]
            if avail_gb < 3.5:
                return ["-n", "8", "--maxprocesses=8"]
    except Exception:
        pass
    return []


def _run_repo_check(cmd: list, label: str, timeout: int = 900) -> str:
    """道具のフォルダで試験・点検を別の手で回し、要点（結果の行・落ちた所）だけを返す。
    MCP の中で回せば、台本を書かずに直す → reload → 撃つ → 試験 が 1 か所で回る（2026-12-04）。"""
    import subprocess
    import time
    t0 = time.perf_counter()
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    try:
        r = subprocess.run(cmd, cwd=str(Path(__file__).resolve().parent), capture_output=True, timeout=timeout, env=env,
                           stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return f"[NG] {label}が {timeout} 秒で終わらなかったので止めました。"
    sec = time.perf_counter() - t0
    out = (r.stdout + r.stderr).decode("utf-8", "replace").replace("\r\n", "\n")
    return _format_repo_check_result(r.returncode, out, sec, label)


def _format_repo_check_result(returncode: int, out_text: str, sec: float, label: str) -> str:
    """テスト・点検コマンドの出力から要点のみを抽出して整形する。"""
    lines = [ln for ln in (out_text or "").replace("\r\n", "\n").split("\n") if ln.strip()]
    head = f"[{'OK' if returncode == 0 else 'NG'}] {label}（{sec:.1f} 秒）"
    if returncode == 0:
        keep = [ln for ln in lines if re.search(r"passed|failed|error|skipped|slowest|^\s*[\d.]+s (call|setup|teardown)|\[NG\]|合格|公開", ln)]
        return head + "\n" + "\n".join((keep or lines)[-25:])
    if len("\n".join(lines)) <= 3000:
        return head + "\n" + "\n".join(lines)
    pri = [ln for ln in lines if re.search(r"^(FAILED|ERROR|E   |===|___)|AssertionError|Error:|Exception:|test_.*:\d+:", ln)]
    picked = (pri[:25] + ["..."] + lines[-25:]) if pri else lines[-45:]
    body = "\n".join(picked)
    if len(body) > 3000:
        body = "…（前略）\n" + body[-2800:]
    return head + "\n" + body


def _split_gas_command(command: str) -> list:
    """Windows パスのバックスラッシュを失わずにコマンド文字列を分割する"""
    if os.name == "nt":
        raw_parts = shlex.split(command.strip(), posix=False)
        cleaned = []
        for p in raw_parts:
            if len(p) >= 2 and ((p[0] == '"' and p[-1] == '"') or (p[0] == "'" and p[-1] == "'")):
                cleaned.append(p[1:-1])
            else:
                cleaned.append(p)
        return cleaned
    return shlex.split(command.strip())


def _publish_commit_msg(msg_parts) -> str:
    """publish の引数から commit の文を作る。1 行目を題、2 行目からを本文にして間に空行を 1 つ置く（2026-12-10）。

    改行を空白に潰すと、Co-Authored-By などの行が題の 1 行目に混ざったまま公開される（bd6ee32）。
    """
    msg = " ".join(msg_parts).strip()
    lines = msg.splitlines()
    if len(lines) <= 1:
        return msg
    body = "\n".join(ln.rstrip() for ln in lines[1:]).strip()
    return lines[0].strip() + ("\n\n" + body if body else "")


@mcp.tool()
@safe_tool
def gas(command: str) -> str:
    """GAS 統合コマンド窓口（'files <p>', 'outline <p>', 'diagnose <p>', 'grep <p> <pat>', 'get <p> <f>', 'batch', 'push', 'pull', 'combo ...', 'help'）。"""
    return _gas_dispatch(command)


def _gas_dispatch(command: str) -> str:
    if not command or not command.strip():
        return "コマンドを指定してください。'help' で一覧を表示します。"

    parts = _split_gas_command(command)
    if not parts:
        return "コマンドを指定してください。'help' で一覧を表示します。"
    sub = parts[0].lower()

    ro_err = gas_mcp_tiers.check_gas_subcommand_allowed(parts, is_read_only())
    if ro_err:
        return ro_err

    if sub in ("tools", "mode", "tiers"):
        active_names = [t.name for t in mcp._tool_manager.list_tools()]
        all_names = list(_INITIAL_TOOL_SNAPSHOT.keys()) if _INITIAL_TOOL_SNAPSHOT else active_names
        return gas_mcp_tiers.format_tools_summary(active_names, all_names, get_runtime_config())

    if sub == "help":
        return (
            "=== gas 統合コマンド一覧 ===\n"
            "  tools                             - 現在の階層 (Tier) ・読み取り専用状態・有効ツール一覧を表示\n"
            "  setup [--open]                    - 環境点検・初期設定案内（未導入時も安全実行）\n"
            "  list [limit]                      - プロジェクト一覧取得\n"
            "  alias [list|<名前> <ID>|delete <名前>|discover [--apply]] - プロジェクト別名管理・ブラウザ検知バインド自動発見\n"
            "  triggers <p> [list|add <fn> <spec>|delete <fn>|clear] - トリガー一覧・重複防止追加・削除\n"
            "  files <project>                   - プロジェクト内ファイル一覧\n"
            "  outline <project> [file]          - 関数一覧・構造マップ（funcs でも可）\n"
            "  diagnose <project>                - プロジェクト健康診断（diag でも可）\n"
            "  grep <project> <pattern> [file]   - コード高速横断検索\n"
            "  get <project> <file> [s] [e]      - ファイルコード取得（行範囲指定可）\n"
            "  func <project> <file> <func_name> - 関数コードブロック抽出\n"
            "  patch-func <p> <f> <fn> <tgt> <r> - 関数内限定の安全コード置換\n"
            "  add-func <p> <f> <code>           - 関数追加（重複チェック付き）\n"
            "  del-func <p> <f> <func_name>      - 関数削除・空行整理\n"
            "  batch <project> <ops_json>        - 複数操作の一括アトミック合成反映\n"
            "  backups <project> [limit]         - バックアップ一覧\n"
            "  diff <project> [bak] [-f <file>]  - バックアップとの差分比較\n"
            "  restore <project> <bak> [-f <f>]  - バックアップから復元\n"
            "  versions <project> [limit]        - 不変バージョン一覧\n"
            "  diff-prod <p> [-v <v>] [-f <f>]   - 本番と最新HEADの差分比較（diff-versionでも可）\n"
            "  restore-version <p> <v> [--deploy]- 不変バージョンから復元\n"
            "  run <p> <fn> [args] [--fast]       - 高速関数実行＆ログ回収（--fast で約0.3秒）\n"
            "  clean-runner <project>            - 実行ランナー (__gm_exec_) の除去\n"
            "  pull <project> [dir] [--clean]    - クラウドからローカルへ同期\n"
            "  push [project] [dir] [--deploy]   - ローカルからクラウドへ一括反映\n"
            "  status [project] [dir]            - ローカルとクラウドの差分状態確認\n"
            "  deploy <project> [description]    - 本番Webアプリ更新デプロイ\n"
            "  deployments <project>             - デプロイ一覧（deps でも可）\n"
            "  webapp <url_or_p> [params] [--dev]- Webアプリ呼び出し（中継機モード）\n"
            "  inspect-ui <p_or_url> [f] [--all] - Webアプリ実機画面撮影＆コントラスト監査（screenshot）\n"
            "  dock <project> [filename]         - GASドック（総合診断・100点満点・処方箋）\n"
            "  recipe [p] [--id Rxx] [--ask 文]  - 高速化レシピ棚（全12レシピ検出・自動変換）\n"
            "  combo <window|install|quick|...> - GASコンボ配備・実行・マイマクロ\n"
            "  print-page <シートURL|p> [--sheet 名] [--landscape] [--title 題] - 表に A4 の印刷クイック（印刷画面）を付ける\n"
            "  ws-check                          - Workspace棚（ws_shelves）の札・ガード整合性検査\n"
            "  ws-misses [limit]                 - Workspace棚の外れ(.ws_misses.tsv)とapi逃げ(.ws_api_uses.tsv)集計\n"
            "  ws-grow [limit] [--apply]         - 外れログのAI正解ペアを再評価し、未解決育成候補を抽出（--applyで定型フレーズ登録）\n"
            "  ws-turbo-stats [limit]            - GASターボの成功率・平均時間・フォールバック理由集計\n"
            "  ws-active [--recent]              - ブラウザ連動・今開いているスプレッドシート/文書の検知状態確認\n"
            "  ws-recent [limit]                 - Driveで最近開いたスプレッドシート・文書一覧\n"
            "  sync <project> [--force]          - デスクトップ常駐型ハイブリッド同期\n"
            "  reload                            - 常駐MCPサーバーのホットリロード\n"
            "  py-outline <file>                 - Pythonコード内関数一覧取得\n"
            "  py-func <file> <func>             - Pythonコード内関数定義抽出\n"
            "  py-patch <file> <func> <t> <r>    - Pythonコード内安全ピンポイント置換\n"
            "  test [ファイル|-k 語|--durations=N] - 道具の試験（pytest・並べて回す・通信なし）。引数なしで全部\n"
            "  bench-tests [N]                   - 遅いテスト上位 N 件（既定15）を1発計測（シェル不要）\n"
            "  publish-check [--fast]            - 公開前の点検（公開物の検査＋試験。--fastで変更関連テストのみ）\n"
            "  publish <msg> [--full|--no-test|--bg=pushは裏で]  - 公開前検査→差分テスト→add/commit/pushを1発で最速実行\n"
        )

    if sub == "setup":
        open_b = "--open" in parts
        return setup_check(open_browser=open_b)

    if sub == "login":
        # clasp なしで Google にログインして鍵を作る（ブラウザに許可画面が出る。押すのは人）
        res = GasClient.login(open_browser="--no-open" not in parts)
        out = res["message"]
        if not res.get("ok") and res.get("url"):
            out += "\nブラウザが開かなかったときは、この番地を開いてください: " + res["url"]
        return out

    if sub == "list":
        limit = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 20
        return list_projects(limit=limit)

    if sub == "alias" and len(parts) >= 2 and parts[1] in ("discover", "auto", "find"):
        import gas_ws_browser
        apply_flag = "--apply" in parts or "apply" in parts
        found = gas_ws_browser.list_discovered_scripts()
        if not found:
            return "ブラウザ連動で検知された Apps Script はまだありません（Chrome で Apps Script エディタを開くと自動記録されます）。"
        cur_aliases = get_client().list_aliases()
        id_to_name = {v: k for k, v in cur_aliases.items()}
        lines = [f"=== コンテナバインド等 Apps Script 自動発見 ({len(found)} 件) ==="]
        added = []
        for idx, ent in enumerate(found, 1):
            sid = ent["id"]
            existing = id_to_name.get(sid)
            cand_name = ent["name"] or f"バインドGAS_{sid[:6]}"
            if existing:
                lines.append(f"  {idx}. [登録済: {existing}] {sid}")
            else:
                if apply_flag:
                    # 同名衝突を避けて安全に登録
                    reg_name = cand_name
                    if reg_name in cur_aliases and cur_aliases[reg_name] != sid:
                        reg_name = f"{cand_name}_{sid[:4]}"
                    get_client().set_alias(reg_name, sid)
                    cur_aliases[reg_name] = sid
                    id_to_name[sid] = reg_name
                    added.append(f"{reg_name}={sid}")
                    lines.append(f"  {idx}. [自動登録] {reg_name} -> {sid}")
                else:
                    lines.append(f"  {idx}. [未登録] {cand_name} ({sid})  ※ gas('alias \"{cand_name}\" {sid}')")
        if apply_flag:
            lines.append(f"\n自動登録: {len(added)} 件")
        elif any(ent["id"] not in id_to_name for ent in found):
            lines.append("\n※ gas('alias discover --apply') で未登録のものを一括エイリアス登録できます。")
        return "\n".join(lines)

    if sub in ("triggers", "trigger"):
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: triggers <project> [list|add <fn> <spec>|delete <fn_or_id>|clear]"
        project = parts[1]
        act = parts[2].lower() if len(parts) >= 3 else "list"
        fn_arg = parts[3] if len(parts) >= 4 else ""
        spec_arg = parts[4] if len(parts) >= 5 else ""
        try:
            res = get_client().manage_triggers(project, action=act, func_name=fn_arg, spec=spec_arg)
        except Exception as e:
            return f"トリガー操作エラー: {e}"
        if not isinstance(res, dict) or not res.get("ok"):
            return f"トリガー実行に失敗しました: {res}"
        ret = res.get("result")
        if act == "list":
            items = ret if isinstance(ret, list) else []
            if not items:
                return f"プロジェクト「{project}」に設定されているトリガーはありません。"
            out_l = [f"=== トリガー一覧 ({project} / {len(items)} 件) ==="]
            for it in items:
                out_l.append(f"  - {it.get('handler')} | {it.get('eventType')} ({it.get('source')}) | id={it.get('id')}")
            return "\n".join(out_l)
        if act == "add":
            if isinstance(ret, dict) and ret.get("duplicate"):
                return f"既存の同一トリガーがあるため重複作成をスキップしました: {ret.get('handler')} ({ret.get('eventType')}, id={ret.get('id')})"
            return f"トリガーを追加しました: {fn_arg} ({spec_arg} / id={(ret or {}).get('id', '')})"
        if act == "delete":
            cnt = (ret or {}).get("count", 0) if isinstance(ret, dict) else 0
            return f"トリガーを削除しました（対象: {fn_arg} / {cnt} 件）"
        if act == "clear":
            cnt = (ret or {}).get("cleared", 0) if isinstance(ret, dict) else 0
            return f"プロジェクト「{project}」のトリガーを全消去しました（{cnt} 件）"
        return json.dumps(ret, ensure_ascii=False)

    if sub in ("aliases", "list-aliases") or (sub == "alias" and (len(parts) == 1 or parts[1] in ("list", "ls"))):
        return list_aliases()

    if sub == "alias" and parts[1] in ("delete", "del", "remove", "rm", "unset"):
        if len(parts) < 3:
            return "解除する別名を指定してください: alias delete <name>"
        return delete_alias(parts[2])

    if sub == "alias" and parts[1] in ("set", "add") and len(parts) >= 4:
        return set_alias(parts[2], parts[3])

    if sub in ("alias", "set-alias"):
        if len(parts) < 3:
            return "別名とスクリプトIDを指定してください: alias <name> <script_id>"
        return set_alias(parts[1], parts[2])

    if sub in ("del-alias", "delete-alias"):
        if len(parts) < 2:
            return "解除する別名を指定してください: del-alias <name>"
        return delete_alias(parts[1])

    if sub == "files":
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: files <project>"
        return list_files(parts[1])

    if sub in ("outline", "funcs"):
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: outline <project> [filename]"
        project = parts[1]
        fname = ""
        i = 2
        while i < len(parts):
            if parts[i] in ("-f", "--file") and i + 1 < len(parts):
                fname = parts[i + 1]
                i += 2
            elif not parts[i].startswith("-"):
                fname = parts[i]
                i += 1
            else:
                i += 1
        return list_functions(project, filename=fname)

    if sub in ("clean-dead", "clean_dead", "cleandead"):
        if len(parts) < 2:
            return "プロジェクト名を指定してください: clean-dead <project> [--apply] [--names func1,func2] [--force] [--deploy]"
        p_name = parts[1]
        is_apply = "--apply" in parts
        is_dry = not is_apply
        do_dep = "--deploy" in parts
        do_force = "--force" in parts
        names_str = ""
        for i, pt in enumerate(parts):
            if pt in ("--names", "--name") and i + 1 < len(parts):
                names_str = parts[i + 1]
        return clean_dead(project=p_name, dry_run=is_dry, names=names_str, force=do_force, deploy=do_dep)

    if sub in ("clone-web", "clone_web", "clone"):
        if len(parts) < 2:
            return "クローン元の URL を指定してください: clone-web <url> [project_name] [--deploy] [--access MYSELF|ANYONE]"
        target_url = parts[1]
        p_name = parts[2] if len(parts) > 2 and not parts[2].startswith("--") else ""
        do_deploy = "--deploy" in parts
        access_val = "MYSELF"
        for i, pt in enumerate(parts):
            if pt == "--access" and i + 1 < len(parts):
                access_val = parts[i + 1]
        return clone_web(url=target_url, project=p_name, deploy=do_deploy, access=access_val)

    if sub in ("xray", "x-ray", "blueprint"):
        if len(parts) < 2:
            return "プロジェクト名を指定してください: xray <project> [filename]"
        fname = parts[2] if len(parts) > 2 else "Index"
        return xray(parts[1], filename=fname)

    if sub in ("diagnose", "diag"):
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: diagnose <project>"
        return diagnose(parts[1])

    if sub in ("verify-ui", "verify_frontend"):
        if len(parts) < 2:
            return "プロジェクト名を指定してください: verify-ui <project> [filename] [--test-js '...']"
        project = parts[1]
        fname = "Index"
        t_js = ""
        i = 2
        while i < len(parts):
            if parts[i] in ("--test-js", "--js") and i + 1 < len(parts):
                t_js = parts[i + 1]
                i += 2
            elif not parts[i].startswith("-"):
                fname = parts[i]
                i += 1
            else:
                i += 1
        return verify_frontend(project, filename=fname, test_js=t_js)

    if sub in ("inspect-ui", "inspect_ui", "screenshot"):
        if len(parts) < 2:
            return "プロジェクト名またはURLを指定してください: inspect-ui <project_or_url> [filename] [--all-themes] [--theme <theme>] [--actions '<json>']"
        target_arg = parts[1]
        p_name = "" if re.match(r"^https?://", target_arg, re.IGNORECASE) else target_arg
        u_str = target_arg if re.match(r"^https?://", target_arg, re.IGNORECASE) else ""
        fname = "Index"
        th = ""
        all_th = False
        acts_json = ""
        c_axe = True
        base_img = ""
        i = 2
        while i < len(parts):
            if parts[i] in ("--all-themes", "--all"):
                all_th = True
                i += 1
            elif parts[i] in ("--no-axe",):
                c_axe = False
                i += 1
            elif parts[i] in ("--baseline", "--diff") and i + 1 < len(parts):
                base_img = parts[i + 1]
                i += 2
            elif parts[i] in ("--theme", "-t") and i + 1 < len(parts):
                th = parts[i + 1]
                i += 2
            elif parts[i] in ("--actions", "--act") and i + 1 < len(parts):
                acts_json = parts[i + 1]
                i += 2
            elif not parts[i].startswith("-"):
                fname = parts[i]
                i += 1
            else:
                i += 1
        return inspect_ui(project=p_name, filename=fname, url=u_str, theme=th, all_themes=all_th, actions_json=acts_json, check_axe=c_axe, baseline=base_img)

    if sub == "grep":
        if len(parts) < 3:
            return "引数が不足しています: grep <project> <pattern> [filename]"
        project = parts[1]
        pattern = parts[2]
        regex = False
        fname = ""
        exclude = ""
        max_hits = 100
        i = 3
        while i < len(parts):
            if parts[i] in ("-r", "--regex"):
                regex = True
                i += 1
            elif parts[i] in ("-f", "--file") and i + 1 < len(parts):
                fname = parts[i + 1]
                i += 2
            elif parts[i] in ("-e", "--exclude") and i + 1 < len(parts):
                exclude = parts[i + 1]
                i += 2
            elif parts[i] in ("-n", "--max-hits") and i + 1 < len(parts):
                try:
                    max_hits = int(parts[i + 1])
                except ValueError:
                    pass
                i += 2
            elif not parts[i].startswith("-"):
                fname = parts[i]
                i += 1
            else:
                i += 1
        return search_code(project, pattern, regex=regex, filename=fname, exclude=exclude, max_hits=max_hits)

    if sub == "get":
        if len(parts) < 3:
            return "引数が不足しています: get <project> <filename> [start_line] [end_line]"
        s_line = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        e_line = int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else 0
        return get_file(parts[1], parts[2], start_line=s_line, end_line=e_line)

    if sub == "func":
        if len(parts) < 4:
            return "引数が不足しています: func <project> <filename> <func_name>"
        return get_function(parts[1], parts[2], parts[3])

    if sub == "patch":
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) < 4:
            return "引数が不足しています: patch <project> <filename> <target> <replacement> [-a] [--force] [--dry-run] [--deploy] [--verify] [--dev]"
        return patch_code(
            non_flags[0], non_flags[1], non_flags[2], non_flags[3],
            replace_all=("-a" in parts or "--all" in parts),
            force=("--force" in parts),
            dry_run=("--dry-run" in parts),
            deploy=("--deploy" in parts),
            verify=("--verify" in parts),
            dev=("--dev" in parts)
        )

    if sub == "patch-func":
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) < 5:
            return "引数が不足しています: patch-func <project> <filename> <func_name> <target> <replacement>"
        return patch_function(
            non_flags[0], non_flags[1], non_flags[2], target=non_flags[3], replacement=non_flags[4],
            replace_all=("-a" in parts or "--all" in parts),
            force=("--force" in parts),
            dry_run=("--dry-run" in parts),
            deploy=("--deploy" in parts)
        )

    if sub == "replace-func":
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) < 4:
            return "引数が不足しています: replace-func <project> <filename> <func_name> <code_or_file>"
        code_str = non_flags[3]
        if Path(code_str).exists():
            with open(code_str, "r", encoding="utf-8") as f:
                code_str = f.read()
        return replace_function(
            non_flags[0], non_flags[1], non_flags[2], code_str,
            force=("--force" in parts),
            dry_run=("--dry-run" in parts),
            deploy=("--deploy" in parts)
        )

    if sub == "add-func":
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) < 3:
            return "引数が不足しています: add-func <project> <filename> <code>"
        code_str = non_flags[2]
        if Path(code_str).exists():
            with open(code_str, "r", encoding="utf-8") as f:
                code_str = f.read()
        return add_function(
            non_flags[0], non_flags[1], code_str,
            force=("--force" in parts),
            dry_run=("--dry-run" in parts),
            deploy=("--deploy" in parts)
        )

    if sub == "del-func":
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) < 3:
            return "引数が不足しています: del-func <project> <filename> <func_name>"
        return delete_function(
            non_flags[0], non_flags[1], non_flags[2],
            force=("--force" in parts),
            dry_run=("--dry-run" in parts),
            deploy=("--deploy" in parts)
        )

    if sub == "batch":
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) < 2:
            return "引数が不足しています: batch <project> <ops_json_or_file>"
        ops_str = non_flags[1]
        if Path(ops_str).exists():
            with open(ops_str, "r", encoding="utf-8") as f:
                ops_str = f.read()
        return batch_patch(
            non_flags[0], ops_str,
            force=("--force" in parts),
            dry_run=("--dry-run" in parts),
            deploy=("--deploy" in parts)
        )

    if sub == "replace":
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) < 3:
            return "引数が不足しています: replace <project> <filename> <code_or_file>"
        code_str = non_flags[2]
        if Path(code_str).exists():
            with open(code_str, "r", encoding="utf-8") as f:
                code_str = f.read()
        return replace_file(
            non_flags[0], non_flags[1], code_str,
            force=("--force" in parts),
            dry_run=("--dry-run" in parts),
            deploy=("--deploy" in parts)
        )

    if sub == "add":
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) < 3:
            return "引数が不足しています: add <project> <filename> <type> [source]"
        src_str = non_flags[3] if len(non_flags) >= 4 else ""
        return add_file(non_flags[0], non_flags[1], non_flags[2], source=src_str, force=("--force" in parts))

    if sub == "delete":
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) < 2:
            return "引数が不足しています: delete <project> <filename>"
        return delete_file(non_flags[0], non_flags[1])

    if sub == "add-channel":
        if not gas_local_extras or not hasattr(gas_local_extras, "add_qquick_channel"):
            return "add-channel は利用できません（gas_local_extras が未導入です）"
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) < 2:
            return "引数が不足しています: add-channel <project> <channel_id_or_url> [channel_name]"
        ch_name = non_flags[2] if len(non_flags) >= 3 else ""
        client = get_client()
        res = gas_local_extras.add_qquick_channel(client, non_flags[0], non_flags[1], channel_name=ch_name)
        if res.get("status") == "already_exists":
            return f"[INFO] チャンネル {res['channelId']} は既に登録されています。\nURL: {res.get('webAppUrl', '')}"
        name_str = f"\nチャンネル名: {res['channelName']}" if res.get("channelName") else ""
        total_str = f"\n現在の登録総数: {res['totalChannels']}件" if res.get("totalChannels") else ""
        return f"[SUCCESS] チャンネル追加完了\nチャンネルID: {res['channelId']}{name_str}{total_str}\nURL: {res.get('webAppUrl', '')}"

    if sub == "backups":
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: backups <project> [limit]"
        limit = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 10
        return list_backups(parts[1], limit=limit)

    if sub == "diff":
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: diff <project> [backup_file] [-f <file>]"
        project = parts[1]
        backup_file = ""
        fname = ""
        i = 2
        while i < len(parts):
            if parts[i] in ("-f", "--file") and i + 1 < len(parts):
                fname = parts[i + 1]
                i += 2
            elif not parts[i].startswith("-"):
                if not backup_file:
                    backup_file = parts[i]
                else:
                    fname = parts[i]
                i += 1
            else:
                i += 1
        return diff_backup(project, backup_file=backup_file, filename=fname)

    if sub == "restore":
        if len(parts) < 3:
            return "引数が不足しています: restore <project> <backup_file> [-f <file>]"
        project = parts[1]
        backup_file = parts[2]
        fname = ""
        i = 3
        while i < len(parts):
            if parts[i] in ("-f", "--file") and i + 1 < len(parts):
                fname = parts[i + 1]
                i += 2
            elif not parts[i].startswith("-"):
                fname = parts[i]
                i += 1
            else:
                i += 1
        return restore_backup(project, backup_file=backup_file, filename=fname)

    if sub == "versions":
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: versions <project> [limit]"
        limit = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 20
        return list_versions(parts[1], limit=limit)

    if sub in ("diff-prod", "diff-version"):
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: diff-prod <project> [-v <version>] [-f <file>]"
        project = parts[1]
        v_num = None
        fname = ""
        i = 2
        while i < len(parts):
            if parts[i] in ("-v", "--version") and i + 1 < len(parts):
                try:
                    v_num = int(parts[i + 1])
                except ValueError:
                    pass
                i += 2
            elif parts[i] in ("-f", "--file") and i + 1 < len(parts):
                fname = parts[i + 1]
                i += 2
            else:
                i += 1
        return diff_version(project, version_number=v_num, filename=fname)

    if sub == "restore-version":
        if len(parts) < 3:
            return "引数が不足しています: restore-version <project> <version_number> [-f <file>] [--deploy]"
        project = parts[1]
        try:
            v_num = int(parts[2])
        except ValueError:
            return f"無効なバージョン番号です: {parts[2]}"
        fname = ""
        deploy_flag = False
        i = 3
        while i < len(parts):
            if parts[i] in ("-f", "--file") and i + 1 < len(parts):
                fname = parts[i + 1]
                i += 2
            elif parts[i] in ("--deploy", "-d"):
                deploy_flag = True
                i += 1
            else:
                i += 1
        return restore_version(project, v_num, filename=fname, deploy=deploy_flag)

    if sub == "run":
        if len(parts) < 3:
            return "引数が不足しています: run <project> <func_name> [args_json] [--keep-runner] [--fast]"
        project = parts[1]
        func_name = parts[2]
        args_json = ""
        keep_runner = False
        fast_flag = False
        i = 3
        while i < len(parts):
            if parts[i] == "--keep-runner":
                keep_runner = True
                i += 1
            elif parts[i] == "--fast":
                fast_flag = True
                i += 1
            elif not args_json:
                args_json = parts[i]
                i += 1
            else:
                i += 1
        return run_function(project, func_name, args=args_json, keep_runner=keep_runner, fast=fast_flag)

    if sub in ("bench", "benchmark"):
        if len(parts) < 3:
            return "引数が不足しています: bench <project> <func_name> [args] [--target-ms <ms>] [--expected <val>]"
        project = parts[1]
        func_name = parts[2]
        args_str = ""
        target_ms = 1000
        expected_str = ""
        i = 3
        while i < len(parts):
            if parts[i] == "--target-ms" and i + 1 < len(parts):
                try:
                    target_ms = int(parts[i + 1])
                except ValueError:
                    pass
                i += 2
            elif parts[i] == "--expected" and i + 1 < len(parts):
                expected_str = parts[i + 1]
                i += 2
            elif not args_str and not parts[i].startswith("-"):
                args_str = parts[i]
                i += 1
            else:
                i += 1
        return benchmark_function(project, func_name, args=args_str, target_ms=target_ms, expected=expected_str)

    if sub == "clean-runner":
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: clean-runner <project>"
        return clean_runner(parts[1])

    if sub == "pull":
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: pull <project> [local_dir] [--clean]"
        project = parts[1]
        ldir = "."
        clean_f = "--clean" in parts
        for p in parts[2:]:
            if p != "--clean" and not p.startswith("-"):
                ldir = p
                break
        return pull_project(project, local_dir=ldir, clean=clean_f)

    if sub == "push":
        project = ""
        ldir = "."
        dry_run = "--dry-run" in parts
        force = "--force" in parts
        del_missing = "--delete-missing" in parts
        deploy_f = "--deploy" in parts
        desc = "Pushed via gas CLI"
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) >= 1:
            project = non_flags[0]
        if len(non_flags) >= 2:
            ldir = non_flags[1]
        return push_project(project=project, local_dir=ldir, force=force, dry_run=dry_run, delete_missing=del_missing, deploy=deploy_f, desc=desc)

    if sub in ("status", "sync-status"):
        project = ""
        ldir = "."
        non_flags = [p for p in parts[1:] if not p.startswith("-")]
        if len(non_flags) >= 1:
            project = non_flags[0]
        if len(non_flags) >= 2:
            ldir = non_flags[1]
        return sync_status(project=project, local_dir=ldir)

    if sub == "deploy":
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: deploy <project> [description]"
        desc = parts[2] if len(parts) > 2 else "Auto deployed via GasClient"
        return deploy(parts[1], description=desc)

    if sub in ("deployments", "deps"):
        if len(parts) < 2:
            return "プロジェクト名またはIDを指定してください: deployments <project>"
        return list_deployments(parts[1])

    if sub == "webapp":
        if len(parts) < 2:
            return "URLまたはプロジェクト名を指定してください: webapp <url_or_project> [params] [--dev]"
        url_or_proj = parts[1]
        params = ""
        dev_flag = False
        i = 2
        while i < len(parts):
            if parts[i] == "--dev":
                dev_flag = True
                i += 1
            elif not params:
                params = parts[i]
                i += 1
            else:
                i += 1
        return call_webapp(url_or_proj, params=params, dev=dev_flag)

    if sub == "trace-rpc":
        if len(parts) < 2:
            return "プロジェクト名またはURLを指定してください: trace-rpc <target> [filename] [--duration <sec>]"
        tgt = parts[1]
        fn = parts[2] if len(parts) > 2 and not parts[2].startswith("-") else "Index"
        dur = 5.0
        i = 2
        while i < len(parts):
            if parts[i] in ("--duration", "-d") and i + 1 < len(parts):
                dur = float(parts[i+1])
                i += 2
            else:
                i += 1
        return trace_rpc(target=tgt, filename=fn, duration=dur)

    if sub == "diff-behavior":
        if len(parts) < 2:
            return "プロジェクト名を指定してください: diff-behavior <project> [--target <target_id>] [--version <ver>]"
        proj = parts[1]
        tgt = ""
        ver = None
        i = 2
        while i < len(parts):
            if parts[i] in ("--target", "-t") and i + 1 < len(parts):
                tgt = parts[i+1]
                i += 2
            elif parts[i] in ("--version", "-v") and i + 1 < len(parts):
                ver = int(parts[i+1])
                i += 2
            else:
                i += 1
        return diff_behavior(project=proj, target=tgt, version=ver)

    if sub == "ledger":
        if len(parts) < 2:
            return "プロジェクト名を指定してください: ledger <project> [filename]"
        proj = parts[1]
        fn = parts[2] if len(parts) > 2 else "Index"
        return ledger(project=proj, filename=fn)

    
    if sub == "skin":
        if len(parts) < 2:
            return "プロジェクトを指定してください: skin <project> [preset] [filename] [--deploy]"
        proj = parts[1]
        pst = "linear"
        fn = "Index"
        dep = False
        i = 2
        while i < len(parts):
            if parts[i] in ("--deploy", "-d"):
                dep = True
                i += 1
            elif parts[i] in ("linear", "glass", "notion", "emerald", "saas", "apple", "minimal", "fintech", "stripe"):
                pst = parts[i]
                i += 1
            else:
                fn = parts[i]
                i += 1
        return design_skin(project=proj, filename=fn, preset=pst, deploy=dep)

    if sub in ("scaffold", "gas-scaffold", "gas_scaffold"):
        list_flag = "--list" in parts or "-l" in parts
        project = ""
        s_id = ""
        fname = "Index"
        s_file = "Code"
        apply_flag = False
        deploy_flag = False
        i = 1
        while i < len(parts):
            if parts[i] in ("--list", "-l"):
                list_flag = True
                i += 1
            elif parts[i] in ("-f", "--file") and i + 1 < len(parts):
                fname = parts[i + 1]
                i += 2
            elif parts[i] == "--server-file" and i + 1 < len(parts):
                s_file = parts[i + 1]
                i += 2
            elif parts[i] in ("--id", "-i") and i + 1 < len(parts):
                s_id = parts[i + 1]
                i += 2
            elif parts[i] == "--apply":
                apply_flag = True
                i += 1
            elif parts[i] == "--deploy":
                deploy_flag = True
                i += 1
            elif not project and not parts[i].startswith("-"):
                project = parts[i]
                i += 1
            elif not s_id and not parts[i].startswith("-"):
                s_id = parts[i]
                i += 1
            else:
                i += 1
        return gas_scaffold(project=project, scaffold_id=s_id, filename=fname, server_file=s_file, apply=apply_flag, deploy=deploy_flag, list_only=list_flag)

    if sub in ("shelf", "seiri", "gas-shelf", "gas_shelf"):
        check_flag = "--check" in parts or "-c" in parts
        list_flag = "--list" in parts or "-l" in parts
        project = ""
        s_id = ""
        fname = ""
        fn_name = ""
        apply_flag = None
        if "--apply" in parts:
            apply_flag = True
        elif "--dry-run" in parts or "--preview" in parts:
            apply_flag = False
        deploy_flag = False
        query_words = []
        i = 1
        while i < len(parts):
            if parts[i] in ("--check", "-c"):
                check_flag = True
                i += 1
            elif parts[i] in ("--list", "-l"):
                list_flag = True
                i += 1
            elif parts[i] in ("-f", "--file") and i + 1 < len(parts):
                fname = parts[i + 1]
                i += 2
            elif parts[i] == "--func" and i + 1 < len(parts):
                fn_name = parts[i + 1]
                i += 2
            elif parts[i] in ("--id", "-i") and i + 1 < len(parts):
                s_id = parts[i + 1]
                i += 2
            elif parts[i] == "--apply":
                apply_flag = True
                i += 1
            elif parts[i] in ("--dry-run", "--preview"):
                apply_flag = False
                i += 1
            elif parts[i] == "--deploy":
                deploy_flag = True
                i += 1
            elif not project and not parts[i].startswith("-"):
                project = parts[i]
                i += 1
            elif not parts[i].startswith("-"):
                query_words.append(parts[i])
                i += 1
            else:
                i += 1

        query_str = " ".join(query_words).strip()
        return gas_shelf(project=project, query=query_str, shelf_id=s_id, filename=fname, func_name=fn_name, apply=apply_flag, deploy=deploy_flag, list_only=list_flag, check_only=check_flag)

    if sub in ("dock", "gas-dock", "gas_dock"):
        if len(parts) < 2:
            return "プロジェクト名を指定してください: dock <project> [-f <filename>]"
        proj = parts[1]
        fname = "Index"
        i = 2
        while i < len(parts):
            if parts[i] in ("-f", "--file") and i + 1 < len(parts):
                fname = parts[i + 1]
                i += 2
            else:
                i += 1
        return gas_dock(project=proj, filename=fname)

    if sub in ("recipe", "gas-recipe", "gas_recipe"):
        list_flag = "--list" in parts or "-l" in parts
        project = ""
        r_id = ""
        fname = ""
        fn_name = ""
        apply_flag = False
        deploy_flag = False
        ask_words = []
        i = 1
        while i < len(parts):
            if parts[i] in ("--list", "-l"):
                list_flag = True
                i += 1
            elif parts[i] in ("-f", "--file") and i + 1 < len(parts):
                fname = parts[i + 1]
                i += 2
            elif parts[i] == "--func" and i + 1 < len(parts):
                fn_name = parts[i + 1]
                i += 2
            elif parts[i] in ("--id", "-i") and i + 1 < len(parts):
                r_id = parts[i + 1]
                i += 2
            elif parts[i] == "--ask" and i + 1 < len(parts):
                ask_words.append(parts[i + 1])
                i += 2
            elif parts[i] == "--apply":
                apply_flag = True
                i += 1
            elif parts[i] == "--deploy":
                deploy_flag = True
                i += 1
            elif not project and not parts[i].startswith("-"):
                project = parts[i]
                i += 1
            elif not parts[i].startswith("-"):
                ask_words.append(parts[i])
                i += 1
            else:
                i += 1
        ask_str = " ".join(ask_words).strip()
        return gas_recipe(project=project, filename=fname, func_name=fn_name, recipe_id=r_id, apply=apply_flag, deploy=deploy_flag, ask=ask_str, list_only=list_flag)

    if sub in ("sync", "sync-project", "sync_project"):
        if len(parts) < 2:
            return "プロジェクト名を指定してください: sync <project> [--force]"
        proj = parts[1]
        force_flag = "--force" in parts or "-f" in parts
        client = get_client()
        res = client.sync_project(proj, force=force_flag)
        lines = [
            f"=== 🔄 GAS ハイブリッド同期 (sync): [{res.get('script_id')}] ===",
            f"状態: {'同期完了 (クラウドから更新)' if res.get('updated_from_cloud') else '同期済み (ローカルキャッシュ利用・通信ゼロ)'}",
            f"更新時刻: {res.get('modifiedTime', 'N/A')}",
        ]
        if "file_count" in res:
            lines.append(f"ファイル数: {res.get('file_count')} 個")
        return "\n".join(lines)

    if sub in ("reload", "reload-tools", "reload_tools"):
        return reload_tools()

    if sub in ("py-outline", "py_outline"):
        if len(parts) < 2:
            return "Pythonファイルパスを指定してください: py-outline <file_path>"
        items = GasClient.py_outline(parts[1])
        lines = [
            f"=== 🐍 Python 関数一覧 (py-outline): [{parts[1]}] (計 {len(items)} 個) ===",
            "| 行範囲 | 種別 | 名前 | 行数 | 文字数 |",
            "| --- | --- | --- | --- | --- |"
        ]
        for it in items:
            kind = "メソッド" if it["is_method"] else "関数"
            lines.append(f"| L{it['start_line']}-L{it['end_line']} | {kind} | {it['name']} | {it['lines_count']}行 | {it['chars_count']}文字 |")
        return "\n".join(lines)

    if sub in ("py-func", "py_func", "py-get"):
        if len(parts) < 3:
            return "引数を指定してください: py-func <file_path> <func_spec[,func_spec2,...]>"
        specs = [s.strip() for s in parts[2].split(",") if s.strip()]
        chunks_fn = []
        for sp_one in specs:
            res = GasClient.py_get_function(parts[1], sp_one)
            chunks_fn.append(res.get("markdown_report", res.get("source", "")))
        return "\n\n".join(chunks_fn)

    if sub in ("py-inspect", "py_inspect"):
        if len(parts) < 2:
            return "引数を指定してください: py-inspect <target1,target2,...> [file1,file2,...]"
        t_list = [s.strip() for s in parts[1].split(",") if s.strip()]
        f_list = [s.strip() for s in parts[2].split(",") if s.strip()] if len(parts) >= 3 else None
        return _py_inspect_core(t_list, files=f_list, root=Path(__file__).resolve().parent)

    if sub in ("py-patch", "py_patch"):
        if len(parts) < 3:
            return "引数を指定してください: py-patch <file_path> <func_spec> [target] [replacement] [--code <code>] [--all]"
        f_path = parts[1]
        f_spec = parts[2]
        is_all = "--all" in parts or "-a" in parts
        new_c = ""
        target_str = ""
        repl_str = ""
        rem_parts = [p for p in parts[3:] if p not in ("--all", "-a")]
        if "--code" in rem_parts:
            c_idx = rem_parts.index("--code")
            if c_idx + 1 < len(rem_parts):
                new_c = rem_parts[c_idx + 1]
        elif len(rem_parts) >= 2:
            target_str = rem_parts[0]
            repl_str = rem_parts[1]
        res = GasClient.py_patch_function(f_path, f_spec, target=target_str, replacement=repl_str, new_code=new_c, replace_all=is_all)
        return res.get("markdown_report", "")

    if sub == "print-page":
        import gas_print_page
        return gas_print_page.run(parts[1:], get_client)

    if sub == "combo":
        wants_help = len(parts) < 2 or parts[1].lower() in ("help", "-h", "--help", "plan", "watch")
        return _handle_combo_command(parts[1:], None if wants_help else get_client())

    if sub in ("test", "tests", "bench-tests", "publish-check", "publish_check", "publish"):
        import ast
        import contextlib
        import hashlib
        import io
        import subprocess
        import tempfile
        import time
        root_dir = Path(__file__).resolve().parent
        stamp_file = Path(tempfile.gettempdir()) / "gas_manager_test_ok.json"

        def _git_run(args_g):
            kw_g = {"creationflags": 0x08000000} if os.name == "nt" else {}
            return subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(root_dir)] + args_g, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, **kw_g)

        def _parse_porcelain_paths(stdout_text):
            out_p = []
            for ln in (stdout_text or "").splitlines():
                if len(ln) < 4 or ln.startswith("??"):
                    continue
                raw_p = ln[3:].strip()
                if " -> " in raw_p:
                    raw_p = raw_p.split(" -> ", 1)[1].strip()
                raw_p = raw_p.strip('"')
                if raw_p:
                    out_p.append(raw_p)
            return out_p

        def _worktree_fingerprint():
            """現在の HEAD + ステージ/未ステージ差分の SHA-1 指紋を計算する（1文字でも変われば別値になる）。"""
            h = hashlib.sha1()
            for cmd_g in (["rev-parse", "HEAD"], ["diff", "HEAD"]):
                r_g = _git_run(cmd_g)
                h.update((r_g.stdout or "").encode("utf-8", "replace"))
                h.update(b"\0")
            return h.hexdigest()[:16]

        def _save_test_stamp(scope="full"):
            try:
                stamp_file.write_text(
                    json.dumps({"fp": _worktree_fingerprint(), "scope": scope, "ts": time.time()}, ensure_ascii=False),
                    encoding="utf-8",
                )
            except Exception:
                pass

        def _has_valid_full_stamp():
            try:
                if not stamp_file.is_file():
                    return False
                d = json.loads(stamp_file.read_text(encoding="utf-8"))
                if d.get("scope") != "full":
                    return False
                if time.time() - float(d.get("ts") or 0) > 1800:
                    return False
                return d.get("fp") == _worktree_fingerprint()
            except Exception:
                return False

        if sub in ("test", "tests"):
            extra = parts[1:]
            out_t = _py_fix_run_tests(extra)
            if out_t.startswith("[OK]") and not extra:
                _save_test_stamp("full")
            return out_t

        t_pub0 = time.perf_counter()

        def _run_inproc_publish_check():
            t_c0 = time.perf_counter()
            import importlib
            import publish_check as _pc
            importlib.reload(_pc)
            buf = io.StringIO()
            old_argv = sys.argv
            try:
                sys.argv = ["publish_check.py"]
                with contextlib.redirect_stdout(buf):
                    rc = _pc.main()
            except SystemExit as se:
                rc = int(se.code) if isinstance(se.code, int) else (0 if not se.code else 1)
            finally:
                sys.argv = old_argv
            dt_c = time.perf_counter() - t_c0
            body = buf.getvalue().strip()
            tag = "[OK]" if rc == 0 else "[NG]"
            return f"{tag} 公開物の検査（{dt_c:.2f} 秒）\n{body}"

        def _fast_inproc_syntax_check(paths_list):
            t_s0 = time.perf_counter()
            checked_py = 0
            checked_js = 0
            ui_bundle_checked = False
            for fp in paths_list:
                norm_fp = fp.replace("\\", "/")
                p_abs = root_dir / fp
                if not p_abs.is_file():
                    continue
                if p_abs.suffix == ".py":
                    try:
                        ast.parse(p_abs.read_text(encoding="utf-8"), filename=str(p_abs))
                        checked_py += 1
                    except SyntaxError as e:
                        return f"[NG] Python構文エラー ({fp}:L{e.lineno}): {e.msg}"
                elif p_abs.suffix == ".js":
                    if norm_fp.startswith("combo_ui_parts/"):
                        if not ui_bundle_checked:
                            err_ui = _check_js_syntax_for_repo(root_dir, norm_fp)
                            if err_ui:
                                return f"[NG] JS構文エラー ({fp}): {err_ui}"
                            ui_bundle_checked = True
                            checked_js += 1
                    else:
                        err_js = _check_js_syntax_for_repo(root_dir, norm_fp)
                        if err_js:
                            return f"[NG] JS構文エラー ({fp}): {err_js}"
                        checked_js += 1
            if any(fp.replace("\\", "/").startswith("ws_shelves/") for fp in paths_list):
                import gas_ws_catalog
                probs = gas_ws_catalog.check(gas_ws_catalog.load())
                if probs:
                    return f"[NG] 棚カタログ検査エラー: {probs[0]}"
            dt_s = time.perf_counter() - t_s0
            return f"[OK] 高速インプロセス構文検査（{dt_s:.2f} 秒 / py:{checked_py} js:{checked_js}）"

        st_p = _git_run(["status", "--porcelain"])
        changed_files = _parse_porcelain_paths(st_p.stdout)

        if sub == "bench-tests":
            top_n = 15
            for a_bt in parts[1:]:
                if a_bt.isdigit():
                    top_n = max(1, min(50, int(a_bt)))
            res_bt = _py_fix_run_tests([f"--durations={top_n}", "-q"], label=f"遅い試験上位{top_n}件")
            # 上位 5 件の遅いテストの定義行範囲を自動添付し、場所探しの追加ターンを省く
            locs = []
            seen_t = set()
            for ln_bt in res_bt.splitlines():
                m_bt = re.search(r"([0-9.]+s)\s+call\s+(test_[\w./\\-]+\.py)::([A-Za-z_]\w*)", ln_bt)
                if not m_bt:
                    continue
                sec_s, tf_rel, fn_nm = m_bt.group(1), m_bt.group(2).replace("\\", "/"), m_bt.group(3)
                if (tf_rel, fn_nm) in seen_t:
                    continue
                seen_t.add((tf_rel, fn_nm))
                tp_bt = root_dir / tf_rel
                if tp_bt.is_file():
                    try:
                        tree_bt = ast.parse(tp_bt.read_text(encoding="utf-8-sig", errors="replace"))
                        for nd_bt in tree_bt.body:
                            if isinstance(nd_bt, (ast.FunctionDef, ast.AsyncFunctionDef)) and nd_bt.name == fn_nm:
                                locs.append(f"- {sec_s} {tf_rel}:L{nd_bt.lineno}-L{getattr(nd_bt, 'end_lineno', nd_bt.lineno)} ({fn_nm})")
                                break
                    except Exception:
                        pass
                if len(locs) >= 5:
                    break
            if locs:
                res_bt += "\n[上位テスト定義位置（そのまま py_inspect の targets に指定可）]\n" + "\n".join(locs)
            return res_bt

        if sub in ("publish-check", "publish_check"):
            fast_mode = "--fast" in parts
            chk = _run_inproc_publish_check()
            if not chk.startswith("[OK]"):
                return chk
            t_files = _select_related_tests_for_paths(root_dir, changed_files, fallback_all=True) if fast_mode else []
            lbl = f"差分試験({len(t_files)}本)" if t_files else "全部の試験"
            t_out = _py_fix_run_tests(t_files, label=lbl)
            if t_out.startswith("[OK]") and not t_files:
                _save_test_stamp("full")
            return chk + "\n" + t_out

        # sub == "publish": 品質保証パイプライン
        # 1) 公開物全検査 + 構文検査を必ず実行
        # 2) 直前の全テスト合格スタンプと差分指紋が一致すれば重複テストを安全スキップ、
        #    1文字でも変更があれば必ず差分テスト（または --full で全テスト）を実行してから commit/push
        full_mode = "--full" in parts
        bg_mode = "--bg" in parts
        # --bg-full: 当たる試験は呼び元（py_fix）が済ませた。全部の試験は push の後に裏で回し、落ちたら次の返事で知らせる（2026-12-09）
        bg_full = "--bg-full" in parts
        msg_parts = [p for p in parts[1:] if p not in ("--full", "--fast", "--bg", "--bg-full")]
        commit_msg = _publish_commit_msg(msg_parts)
        if not commit_msg:
            return "コミットメッセージを指定してください: gas('publish \"変更内容\" [--full]')"
        # 公開物に足した新しいファイル（まだ git が追っていない物）も載せる（2026-12-10・add -u だけでは漏れた）
        try:
            import importlib as _il_pub
            import publish_check as _pc_mod
            # 一覧は読み直してから使う（12/10 py_fix で一覧に足した直後に、起動時の古い一覧で新しいファイルが漏れた）
            _pc_mod = _il_pub.reload(_pc_mod)
            _pub_set = set(_pc_mod.PUBLIC_FILES)
        except Exception:
            _pub_set = set()
        _new_p = _git_run(["ls-files", "--others", "--exclude-standard", "-z"])
        new_public = [f for f in (_new_p.stdout or "").split("\0") if f and f in _pub_set] if _new_p.returncode == 0 else []
        changed_files = list(changed_files) + [f for f in new_public if f not in changed_files]
        if not changed_files:
            return "コミット対象の追跡ファイルに変更はありません。"
        chk = _run_inproc_publish_check()
        if not chk.startswith("[OK]"):
            return chk
        syn = _fast_inproc_syntax_check(changed_files)
        if not syn.startswith("[OK]"):
            return chk + "\n" + syn
        if bg_full:
            test_res = "[OK] 当たる試験は直しの所で通過（全部の試験は push の後に裏で）"
        elif not full_mode and _has_valid_full_stamp():
            test_res = "[OK] 全テスト合格スタンプ一致（直前の全件合格から変更なし・重複実行スキップ）"
        else:
            t_files = [] if full_mode else _select_related_tests_for_paths(root_dir, changed_files, fallback_all=True)
            lbl = f"差分試験({len(t_files)}本)" if t_files else "全部の試験"
            test_res = _py_fix_run_tests(t_files, label=lbl)
            if not test_res.startswith("[OK]"):
                return chk + "\n" + syn + "\n" + test_res
            if not t_files:
                _save_test_stamp("full")
        add_p = _git_run(["add", "-u"])
        if add_p.returncode == 0 and new_public:
            add_p = _git_run(["add", "--"] + new_public)
        if add_p.returncode != 0:
            return f"[NG] git add 失敗: {(add_p.stderr or add_p.stdout).strip()}"
        cm_p = _git_run(["commit", "-m", commit_msg])
        if cm_p.returncode != 0:
            return f"[NG] git commit 失敗: {(cm_p.stderr or cm_p.stdout).strip()}"
        m_cm = re.search(r"\[([^\s\]]+)\s+([0-9a-f]{7,})\]", cm_p.stdout or "")
        branch = m_cm.group(1) if m_cm else "main"
        sha = m_cm.group(2) if m_cm else ""
        # 前回の裏の push の結末を確かめる（走っていれば最大 60 秒待つ・失敗なら今回の push でまとめて送る）（2026-12-09）
        bg_f = Path(tempfile.gettempdir()) / "gas_manager_push_bg.json"
        bg_note = ""
        if bg_f.is_file():
            try:
                info_bg = {}
                for _ in range(120):
                    info_bg = json.loads(bg_f.read_text(encoding="utf-8"))
                    done_bg = info_bg.get("rc") is not None and ("test_rc" not in info_bg or info_bg.get("test_rc") is not None)
                    if done_bg or time.time() - bg_f.stat().st_mtime > 300:
                        break
                    time.sleep(0.5)
                if info_bg.get("rc") not in (0, None):
                    bg_note = (f"[注] 前回の裏の push は失敗していた（{info_bg.get('sha', '')}・"
                               f"{str(info_bg.get('err', ''))[:200]}）。今回の push でまとめて送ります。")
                t_note = _bg_test_note(info_bg)
                if t_note:
                    bg_note = (bg_note + "\n" + t_note).strip()
            except Exception:
                pass
        if bg_mode:
            # 裏の push。--bg-full なら push の後に全部の試験も回し、結果を同じファイルに残す（2026-12-09）
            bg_code = ("import json,subprocess,sys\n"
                       "r,b,f,s,full=sys.argv[1:6]\n"
                       "p=subprocess.run(['git','-C',r,'push','origin',b],capture_output=True,text=True,encoding='utf-8',errors='replace')\n"
                       "d={'sha':s,'rc':p.returncode,'err':(p.stderr or '')[-400:] if p.returncode else ''}\n"
                       "if full=='1':\n"
                       "    d['test_rc']=None\n"
                       "    open(f,'w',encoding='utf-8').write(json.dumps(d))\n"
                       "    t=subprocess.run([sys.executable,'-m','pytest','-q','-p','no:cacheprovider'],cwd=r,capture_output=True,"
                       "text=True,encoding='utf-8',errors='replace',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))\n"
                       "    out=(t.stdout or '').strip().splitlines()\n"
                       "    d['test_rc']=t.returncode\n"
                       "    d['test_tail']=[x for x in out if x.startswith(('FAILED','ERROR'))][:8]+out[-1:]\n"
                       "open(f,'w',encoding='utf-8').write(json.dumps(d))\n")
            bg_f.write_text(json.dumps({"sha": sha, "rc": None, **({"test_rc": None} if bg_full else {})}), encoding="utf-8")
            kw_bg = {"creationflags": 0x08000000 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
            subprocess.Popen([sys.executable, "-c", bg_code, str(root_dir), branch, str(bg_f), sha, "1" if bg_full else "0"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw_bg)
            sec = time.perf_counter() - t_pub0
            tail_bg = "・全部の試験も push の後に裏で回しています（落ちたら次の返事で知らせる）" if bg_full else "（失敗は次の py の道具の返事で知らせる）"
            return "\n".join(x for x in (bg_note, chk, syn, test_res,
                                         f"[OK] commit 済み ({sec:.2f} 秒): {branch} @ {sha}（{len(changed_files)} ファイル）・push は裏で送っています{tail_bg}") if x)
        ps_p = _git_run(["push", "origin", branch])
        if ps_p.returncode != 0:
            return f"[NG] git push 失敗: {(ps_p.stderr or ps_p.stdout).strip()}"
        sec = time.perf_counter() - t_pub0
        out_lines = [x for x in (bg_note, chk, syn, test_res, f"[OK] push 完了 ({sec:.2f} 秒): {branch} @ {sha} ({len(changed_files)} ファイル)") if x]
        return "\n".join(out_lines)

    if sub in ("ws-check", "ws_check"):
        import gas_ws_catalog
        cat = gas_ws_catalog.load()
        problems = gas_ws_catalog.check(cat)
        try:
            import gas_ws_direct
            problems += gas_ws_direct.lower_pin_problems()
        except Exception as e:
            problems.append(f"直の道の写しの指紋を確かめられませんでした（{e}）")
        n_sheet = sum(1 for s in cat.shelves if s.get("kind") == "sheet")
        n_doc = sum(1 for s in cat.shelves if s.get("kind") == "doc")
        n_search = sum(1 for s in cat.shelves if s.get("searchable", True))
        header = f"=== Workspace 棚カタログ検査 (全{len(cat.shelves)}棚: シート {n_sheet} / 文書 {n_doc} / 検索対象 {n_search}) ==="
        if not problems:
            return header + "\n[OK] 札・安全ガード・例・ハードコード禁止の検査にすべて合格しました（問題 0 件）。"
        return header + f"\n[NG] {len(problems)} 件の問題が見つかりました:\n" + "\n".join(f"- {p}" for p in problems)

    if sub in ("ws-turbo-stats", "ws_turbo_stats", "ws-turbo"):
        import gas_ws_direct
        num_parts = [p for p in parts[1:] if p.isdigit()]
        limit = int(num_parts[0]) if num_parts else 15
        return gas_ws_direct.summarize_turbo_stats(limit=limit)

    if sub in ("ws-misses", "ws_misses"):
        suggest_mode = "--suggest" in parts or "suggest" in parts
        num_parts = [p for p in parts[1:] if p.isdigit()]
        limit = int(num_parts[0]) if num_parts else 20
        lines = ["=== Workspace 棚の外れ・API逃げ集計 ==="]
        misses_p = SCRIPT_DIR / ".ws_misses.tsv"
        if misses_p.exists():
            raw_m = [ln.split("\t") for ln in misses_p.read_text(encoding="utf-8").splitlines() if ln.strip()]
            zero_m = [r for r in raw_m if len(r) >= 3 and (r[2].strip() == "0" or r[2].strip().endswith(" 0"))]
            lines.append(f"[.ws_misses.tsv] 総記録: {len(raw_m)} 件（うち 0 点: {len(zero_m)} 件）")
            for r in raw_m[-limit:][::-1]:
                dt = r[0] if len(r) > 0 else ""
                ask_s = r[1] if len(r) > 1 else ""
                top_s = r[2] if len(r) > 2 else ""
                lines.append(f"  - [{dt}] {ask_s} -> {top_s}")
        else:
            lines.append("[.ws_misses.tsv] 記録はまだありません。")
        api_p = SCRIPT_DIR / ".ws_api_uses.tsv"
        if api_p.exists():
            raw_a = [ln.split("\t") for ln in api_p.read_text(encoding="utf-8").splitlines() if ln.strip()]
            counts = {}
            samples = {}
            for r in raw_a:
                req_k = r[1] if len(r) > 1 else ""
                if not req_k:
                    continue
                counts[req_k] = counts.get(req_k, 0) + 1
                if len(r) > 2 and r[2].strip():
                    samples.setdefault(req_k, r[2].strip())
            lines.append(f"\n[.ws_api_uses.tsv] api棚への逃げ記録: {len(raw_a)} 件（昇格候補ランキング）")
            for k, cnt in sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:limit]:
                ex_s = f" (例: {samples[k]})" if k in samples else ""
                lines.append(f"  - {k}: {cnt} 回{ex_s}")
        else:
            lines.append("\n[.ws_api_uses.tsv] 記録はまだありません。")
        ask_misses_p = SCRIPT_DIR / ".ws_ask_misses.tsv"
        if ask_misses_p.exists():
            raw_am = [ln.split("\t") for ln in ask_misses_p.read_text(encoding="utf-8").splitlines() if ln.strip()]
            r_counts = {}
            for r in raw_am:
                rs = r[3] if len(r) > 3 else ""
                if rs:
                    r_counts[rs] = r_counts.get(rs, 0) + 1
            lines.append(f"\n[.ws_ask_misses.tsv] ws_do(ask) 外れ記録: {len(raw_am)} 件")
            for r in raw_am[-limit:][::-1]:
                dt = r[0] if len(r) > 0 else ""
                src_s = r[1] if len(r) > 1 else ""
                ask_s = r[2] if len(r) > 2 else ""
                rs = r[3] if len(r) > 3 else ""
                ops_s = r[5] if len(r) > 5 else ""
                tail = f" ops={ops_s}" if (rs == "AIで通った" and ops_s) else ""
                lines.append(f"  - [{dt}][{src_s}] {ask_s} -> {rs}{tail}")
        else:
            lines.append("\n[.ws_ask_misses.tsv] 記録はまだありません。")
        if suggest_mode:
            import gas_ws_check
            sugs = gas_ws_check.suggest_misses(limit=limit)
            lines.append(f"\n[TSV回帰テスト雛形提案] 未解決候補 {len(sugs)} 件:")
            for s in sugs:
                lines.append(f"  {s['tsv']}  # 現1位: {s['top']} ({s['score']}点)")
            if ask_misses_p.exists():
                seen_am = set()
                am_sugs = []
                for r in reversed([ln.split("\t") for ln in ask_misses_p.read_text(encoding="utf-8").splitlines() if ln.strip()]):
                    ask_s = r[2].strip() if len(r) > 2 else ""
                    if ask_s and ask_s not in seen_am:
                        seen_am.add(ask_s)
                        am_sugs.append((ask_s, r[3] if len(r) > 3 else ""))
                    if len(am_sugs) >= limit:
                        break
                if am_sugs:
                    lines.append(f"\n[実戦テスト候補 (.ws_ask_misses.tsv)] {len(am_sugs)} 件:")
                    for ask_s, rs in am_sugs:
                        lines.append(f"  - {ask_s}  # {rs}")
        return "\n".join(lines)

    if sub in ("ws-grow", "ws_grow"):
        import gas_ws_check
        apply_flag = "--apply" in parts or "apply" in parts
        num_parts = [p for p in parts[1:] if p.isdigit()]
        limit = int(num_parts[0]) if num_parts else 15
        res = gas_ws_check.grow_from_logs(limit=limit, apply_phrases=apply_flag)
        return gas_ws_check.format_grow_report(res, limit=limit)

    if sub in ("ws-active", "ws_active", "ws-now", "ws_now"):
        return get_ws().inspect_active_target(include_recent="--recent" in parts)

    if sub in ("ws-recent", "ws_recent"):
        num_parts = [p for p in parts[1:] if p.isdigit()]
        limit = int(num_parts[0]) if num_parts else 10
        return get_ws().format_recent_files(limit=limit)

    return f"不明なコマンドです: '{sub}'。'help' で使い方を確認してください。"

def _check_js_syntax_for_repo(root, rel_norm, overrides=None, scratch_dir=None):
    """単体 .js または combo_ui_parts/*.js（分割断片を結合したスクリプト全体）の構文を node --check で検査する。正常なら空文字。"""
    import shutil
    import subprocess
    import tempfile
    import threading
    node_bin = shutil.which("node")
    if not node_bin:
        return ""
    overrides = overrides or {}
    root = Path(root).resolve()
    js_src = ""
    if rel_norm.startswith("combo_ui_parts/"):
        ui_js_parts = [
            "combo_ui_parts/03_state_direct.js",
            "combo_ui_parts/04_actions_events.js",
            "gas_turbo_core.js",
            "combo_ui_parts/05a_mymacro_runner.js",
            "combo_ui_parts/05_mymacro_init.js",
        ]
        chunks = []
        for rp in ui_js_parts:
            p_part = (root / rp).resolve()
            if p_part in overrides:
                chunks.append(overrides[p_part])
            elif p_part.is_file():
                chunks.append(p_part.read_text(encoding="utf-8"))
            else:
                return ""
        combined = "".join(chunks)
        m_sc = re.search(r"<script[^>]*>([\s\S]*)</script>", combined, re.IGNORECASE)
        if not m_sc:
            return "combo_ui_parts の結合結果から <script>...</script> を抽出できません"
        js_src = m_sc.group(1)
    else:
        p_t = (root / rel_norm).resolve()
        js_src = overrides[p_t] if p_t in overrides else (p_t.read_text(encoding="utf-8") if p_t.is_file() else "")
    if not js_src:
        return ""
    base_tmp = Path(scratch_dir) if scratch_dir else (Path(tempfile.gettempdir()) / "py_fix_js_check")
    base_tmp.mkdir(parents=True, exist_ok=True)
    tmp_js = base_tmp / f"_syntax_{os.getpid()}_{threading.get_ident()}.js"
    tmp_js.write_text(js_src, encoding="utf-8")
    try:
        kw_js = {"creationflags": 0x08000000} if os.name == "nt" else {}
        r_js = subprocess.run([node_bin, "--check", str(tmp_js)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, **kw_js)
        if r_js.returncode != 0:
            return (r_js.stderr or r_js.stdout).strip()[:240]
        return ""
    finally:
        try:
            tmp_js.unlink()
        except Exception:
            pass


def _detect_changed_top_defs(orig_txt: str, new_txt: str) -> set[str] | None:
    """Python ファイルの前後差分から、変更行が属するトップレベル関数/クラス名集合を返す。
    トップレベル定義外（import やモジュール定数等）に及ぶ場合や構文不定時は安全側で None を返す。"""
    import ast as _ast
    import difflib as _dl

    try:
        t_old = _ast.parse(orig_txt)
        t_new = _ast.parse(new_txt)
    except SyntaxError:
        return None

    def _ranges(tree):
        out_r = []
        for n in tree.body:
            if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
                s_l = min([n.lineno] + [getattr(d, "lineno", n.lineno) for d in getattr(n, "decorator_list", [])])
                e_l = getattr(n, "end_lineno", n.lineno)
                out_r.append((s_l, e_l, n.name))
        return out_r

    r_old, r_new = _ranges(t_old), _ranges(t_new)
    a, b = orig_txt.splitlines(), new_txt.splitlines()
    ops = _dl.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    names = set()
    has_diff = False

    def _hit_name(ranges, ln_1):
        for s_l, e_l, nm in ranges:
            if s_l <= ln_1 <= e_l:
                return nm
        return None

    for tag, i1, i2, j1, j2 in ops:
        if tag == "equal":
            continue
        has_diff = True
        for ln in range(i1 + 1, i2 + 1):
            nm = _hit_name(r_old, ln)
            if nm is None:
                return None
            names.add(nm)
        for ln in range(j1 + 1, j2 + 1):
            nm = _hit_name(r_new, ln)
            if nm is None:
                return None
            names.add(nm)
    return names if has_diff and names else None



def _select_related_tests_for_paths(root, rel_paths, fallback_all=False, changed_funcs_map=None):
    """変更ファイルのパス一覧（＋任意の変更関数マップ）から、直結・関連する試験ファイルを高速・無駄なく選定する。"""
    direct_map = {
        "gas_ws_insights.py": ["test_gas_ws_insights.py"],
        "gas_ws_ask.py": ["test_gas_ws_ask.py", "test_gas_ws_parity.py"],
        "combo_planner_template.js": ["test_gas_ws_ask.py", "test_gas_ws_parity.py"],
        "ws_ask_rules.json": ["test_gas_ws_ask.py", "test_gas_ws_parity.py"],
        "gas_ws_find.py": ["test_gas_ws_find.py", "test_gas_ws_catalog.py"],
        "gas_ws_check.py": ["test_gas_ws_find.py", "test_gas_ws_catalog.py"],
        "gas_ws_catalog.py": ["test_gas_ws_catalog.py", "test_gas_ws_find.py"],
        "gas_ws_browser.py": ["test_gas_ws_browser.py"],
        "gas_ws_combo.py": ["test_gas_ws_combo.py"],
        "gas_ws_direct.py": ["test_gas_turbo.py", "test_gas_ws_direct_extra.py"],
        "gas_turbo_core.js": ["test_gas_turbo.py", "test_gas_ws_combo.py"],
        "gas_turbo_runner.js": ["test_gas_turbo.py"],
        "gas_ws_api.py": ["test_gas_ws_api.py"],
        "gas_ws_props.py": ["test_gas_ws_props.py"],
        "gas_ws_distill.py": ["test_gas_ws_distill.py"],
        "gas_ws_exam.py": ["test_gas_ws_exam.py"],
        "gas_ws_shot.py": ["test_gas_ws_shot.py"],
        "gas_ws_train.py": ["test_gas_ws_train.py"],
        "gas_ws_trial.py": ["test_gas_ws_trial.py"],
        "gas_mcp_tiers.py": ["test_gas_mcp_tiers.py"],
        "gas_mcp_tool_tiers.json": ["test_gas_mcp_tiers.py"],
        "gas_mcp_server.py": ["test_gas_py_fix.py", "test_gas_ws_browser.py", "test_gas_mcp_tiers.py"],
    }
    root = Path(root).resolve()
    picked = []
    unmapped_py_stems = set()
    unknown_non_py = False

    for raw_p in rel_paths:
        norm = raw_p.replace("\\", "/").strip()
        base = Path(norm).name
        if base.startswith("test_") and base.endswith(".py"):
            picked.append(base)
        elif base == "gas_mcp_server.py" and changed_funcs_map and changed_funcs_map.get(norm):
            cfns = changed_funcs_map[norm]
            _pyfix_prefixes = (
                "_py_fix", "py_fix", "_py_inspect", "py_inspect",
                "_apply_line_edits", "_format_near_miss", "_check_large_replacement",
                "_select_related_tests", "_detect_changed_top_defs", "_run_repo_check",
                "_format_repo_check_result", "_pytest_standby", "_pytest_worker_args",
                "_check_py_undefined_names",
            )
            if all(any(fn.startswith(px) for px in _pyfix_prefixes) for fn in cfns):
                picked.append("test_gas_py_fix.py")
            elif all(fn in ("apply_runtime_config", "get_runtime_config") for fn in cfns):
                picked.append("test_gas_mcp_tiers.py")
            elif all(fn in ("ws_look", "ws_find", "ws_do", "ws_undo") for fn in cfns):
                picked.extend(["test_gas_ws_167.py", "test_gas_ws_api.py", "test_gas_mcp_tiers.py"])
            elif all((root / t).is_file() for t in direct_map[base]):
                picked.extend(direct_map[base])
        elif base in direct_map and all((root / t).is_file() for t in direct_map[base]):
            picked.extend(direct_map[base])
        elif norm.startswith("combo_ui_parts/") or base == "combo_sidebar_template.html":
            picked.extend(["test_gas_turbo.py", "test_gas_ws_combo.py"])
        elif norm.startswith("combo_server_parts/") or base == "combo_server_template.gs":
            picked.append("test_gas_ws_combo.py")
        elif norm.startswith("ws_shelves/") or norm.startswith("ws_exam/"):
            picked.extend(["test_gas_ws_find.py", "test_gas_ws_catalog.py"])
        elif norm.startswith("ws_browser_ext/"):
            picked.append("test_gas_ws_browser.py")
        elif base.startswith("gas_client") and base.endswith(".py"):
            picked.extend(["test_gas_offline.py", "test_gas_ws_browser.py"])
        elif base.endswith(".py"):
            unmapped_py_stems.add(Path(base).stem)
        elif base in ("README.md", "SKILL.md", "WORKSPACE.md", ".gitignore"):
            continue
        else:
            unknown_non_py = True

    if unmapped_py_stems:
        for tf in sorted(root.glob("test_*.py")):
            if tf.stem in unmapped_py_stems or any(tf.stem == f"test_{s}" for s in unmapped_py_stems):
                picked.append(tf.name)
                continue
            try:
                src = tf.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            if any(re.search(rf"^\s*(import|from)\s+[\w., ]*\b{re.escape(s)}\b", src, re.M) for s in unmapped_py_stems):
                picked.append(tf.name)

    if fallback_all and (unknown_non_py or (not picked and any(Path(p).name not in ("README.md", "SKILL.md", "WORKSPACE.md", ".gitignore") for p in rel_paths))):
        return []

    seen = set()
    return [t for t in picked if not (t in seen or seen.add(t)) and (root / t).is_file()]


def _format_near_miss(text: str, query: str, radius: int = 5) -> str:
    """マッチ失敗時に difflib で最類似箇所を探し、行番号付き前後 radius 行を返す。"""
    import difflib as _dl

    lines = text.splitlines()
    if not lines:
        return ""
    q_lines = [ln for ln in str(query or "").replace("\r\n", "\n").splitlines()]
    if not q_lines:
        return ""
    first_non_empty = next((ln.strip() for ln in q_lines if ln.strip()), q_lines[0].strip())
    if not first_non_empty:
        return ""

    # 1行目の類似度で上位候補を絞り込んでからウィンドウ評価する（大ファイルでも高速）
    scored = []
    for idx, ln in enumerate(lines):
        r = _dl.SequenceMatcher(None, first_non_empty, ln.strip()).ratio()
        if r > 0.2:
            scored.append((r, idx))
    scored.sort(key=lambda x: x[0], reverse=True)
    candidates = [idx for _, idx in scored[:25]]
    if not candidates:
        candidates = [0]

    best_idx = candidates[0]
    best_ratio = -1.0
    win_len = max(1, min(len(q_lines), len(lines)))
    q_joined = "\n".join(ln.strip() for ln in q_lines)
    for idx in candidates:
        win = "\n".join(ln.strip() for ln in lines[idx: idx + win_len])
        ratio = _dl.SequenceMatcher(None, q_joined, win).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_idx = idx

    s_line = max(0, best_idx - radius)
    e_line = min(len(lines), best_idx + win_len + radius)
    snippet = "\n".join(f"    L{n}: {lines[n - 1]}" for n in range(s_line + 1, e_line + 1))
    return f"\n  [最類似箇所 類似度={best_ratio:.0%} L{best_idx + 1}付近]\n{snippet}"


def _check_large_replacement_guard(old_lf: str, new_lf: str, target_lines: int,
                                   force_large: bool = False, is_line_edit: bool = False) -> str | None:
    """1回の置換が40行以上の巨大置換になるのを防ぐガード。違反時はエラー文字列を返す。"""
    if force_large or target_lines < 40:
        return None
    import difflib as _dl
    a = old_lf.splitlines()
    b = new_lf.splitlines()
    ops = _dl.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    changed = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in ops if tag != "equal")
    if is_line_edit:
        ratio = changed / max(1, target_lines)
        if ratio >= 0.5:
            return None
    diff_spans = [(i1 + 1, max(i1 + 1, i2)) for tag, i1, i2, _j1, _j2 in ops if tag != "equal"]
    span_hint = f"（実質変更はブロック内 {diff_spans[0][0]}〜{diff_spans[-1][1]} 行目の {changed} 行のみ）" if diff_spans else ""
    return (
        f"[巨大置換ガード] 1回の置換が40行を超えています（実測: {target_lines}行）{span_hint}。"
        "関数丸ごとの置換は禁止です。変更行のみをピンポイントで指定するか、line_edits を使用してください。"
        "正当な大規模置換の場合は force_large=True を指定してください。"
    )


def _check_py_undefined_names(orig_txt: str, new_txt: str) -> list[str]:
    """変更前後を AST 比較し、今回の修正で新たに未定義（NameError）になった変数参照を書込前に検知する。

    中身は py_symbols.undefined_names（Excel マネージャーの py_fix と共通）。
    """
    import py_symbols as _pysym
    return _pysym.undefined_names(orig_txt, new_txt)


def _apply_line_edits_to_text(cur_text: str, maj_nl: str, item_list: list,
                              rel_label: str, force_large: bool = False,
                              notes: list[str] | None = None) -> tuple[str, list[str]]:
    """単一ファイルに対する line_edits を降順適用し、(更新後テキスト, エラーリスト) を返す。"""
    errs = []
    has_trailing_nl = cur_text.endswith("\n") or cur_text.endswith("\r\n")
    lines = cur_text.splitlines()
    # 行番号ズレ防止のため (start_line, end_line) 降順で適用
    indexed = []
    for idx_orig, le in enumerate(item_list, 1):
        sl = le.get("start_line")
        el = le.get("end_line")
        new_t = le.get("new_text", le.get("new"))
        if le.get("append") or sl == -1:
            if new_t is None:
                errs.append(f"line_edits {idx_orig} 本目 {rel_label}: new_text が要ります")
                continue
            sl_i, el_i = len(lines) + 1, len(lines)
        else:
            if sl is None or new_t is None:
                errs.append(f"line_edits {idx_orig} 本目 {rel_label}: start_line と new_text が要ります")
                continue
            try:
                sl_i = int(sl)
                el_i = (sl_i - 1) if (el is None and le.get("insert")) else int(el if el is not None else sl_i)
            except (TypeError, ValueError):
                errs.append(f"line_edits {idx_orig} 本目 {rel_label}: start_line/end_line は整数で指定してください")
                continue
        indexed.append((sl_i, el_i, idx_orig, le, str(new_t)))
    if errs:
        return cur_text, errs

    def _overlaps_other(cand_s: int, cand_e: int, self_idx: int) -> bool:
        for o_sl, o_el, o_idx, _, _ in indexed:
            if o_idx == self_idx:
                continue
            o_lo = min(o_sl, max(1, o_el))
            o_hi = max(o_sl, o_el)
            c_lo = min(cand_s, max(1, cand_e))
            c_hi = max(cand_s, cand_e)
            if c_lo <= o_hi and o_lo <= c_hi:
                return True
        return False

    resolved = []
    for sl_i, el_i, idx_orig, le, new_t in indexed:
        if sl_i < 1 or el_i < sl_i - 1 or sl_i > len(lines) + 5 or el_i > len(lines) + 5:
            errs.append(
                f"line_edits {idx_orig} 本目 {rel_label}: 行範囲 L{sl_i}〜L{el_i} が不正です（全 {len(lines)} 行）"
            )
            continue
        expect_first = le.get("expect_first")
        expect_last = le.get("expect_last")
        orig_sl = sl_i
        if expect_first is not None and str(expect_first) != "":
            exp_s = str(expect_first).strip()
            matched_now = sl_i <= len(lines) and (exp_s in lines[sl_i - 1].strip())
            if not matched_now:
                lo = max(1, sl_i - 5)
                hi = min(len(lines), sl_i + 5)
                cands = [cand for cand in range(lo, hi + 1) if exp_s in lines[cand - 1].strip()]
                snapped = False
                if len(cands) == 1:
                    new_sl = cands[0]
                    off = new_sl - sl_i
                    new_el = el_i + off
                    can_snap = (
                        1 <= new_sl <= len(lines)
                        and (new_sl - 1) <= new_el <= len(lines)
                        and not _overlaps_other(new_sl, new_el, idx_orig)
                        and (
                            el_i <= sl_i
                            or (expect_last and str(expect_last).strip() in lines[new_el - 1].strip())
                            or (not expect_last and (new_el - new_sl + 1) <= 35)
                        )
                    )
                    if can_snap:
                        sl_i, el_i = new_sl, new_el
                        snapped = True
                        if notes is not None:
                            notes.append(f"{rel_label}: 自動行補正 L{orig_sl}→L{new_sl}")
                if not snapped:
                    if sl_i > len(lines):
                        nm = _format_near_miss(maj_nl.join(lines), exp_s, radius=5)
                        errs.append(
                            f"line_edits {idx_orig} 本目 {rel_label}: L{sl_i} はファイル末尾外です（expect_first='{exp_s}'）{nm}"
                        )
                    else:
                        actual_line = lines[sl_i - 1].strip()
                        nm = _format_near_miss(maj_nl.join(lines), exp_s, radius=5)
                        errs.append(
                            f"line_edits {idx_orig} 本目 {rel_label}: L{sl_i} の expect_first 不一致 "
                            f"(期待: '{exp_s}' / 実際: '{actual_line[:80]}'){nm}"
                        )
                    continue
        if sl_i > len(lines) + 1 or el_i > len(lines):
            errs.append(
                f"line_edits {idx_orig} 本目 {rel_label}: 行範囲 L{sl_i}〜L{el_i} が不正です（全 {len(lines)} 行）"
            )
            continue
        if expect_last is not None and str(expect_last) != "" and el_i >= sl_i:
            exp_l = str(expect_last).strip()
            actual_last = lines[el_i - 1].strip()
            if exp_l not in actual_last:
                # 終了行も ±5 行以内で一意に一致する行があれば安全に自動補正する（1行ズレによるブロック破壊を防止）
                lo_e = max(sl_i, el_i - 5)
                hi_e = min(len(lines), el_i + 5)
                cands_e = [ln_i for ln_i in range(lo_e, hi_e + 1) if exp_l in lines[ln_i - 1].strip()]
                snapped_e = False
                if len(cands_e) == 1:
                    new_el = cands_e[0]
                    if new_el >= sl_i and not _overlaps_other(sl_i, new_el, idx_orig):
                        orig_el = el_i
                        el_i = new_el
                        snapped_e = True
                        if notes is not None:
                            notes.append(f"{rel_label}: 終了行自動補正 L{orig_el}→L{new_el}")
                if not snapped_e:
                    ctx_lo = max(1, el_i - 3)
                    ctx_hi = min(len(lines), el_i + 3)
                    ctx_lines = "\n".join(
                        f"  {'>>' if ln_i == el_i else '  '} L{ln_i}: {lines[ln_i - 1][:100]}"
                        for ln_i in range(ctx_lo, ctx_hi + 1)
                    )
                    errs.append(
                        f"line_edits {idx_orig} 本目 {rel_label}: L{el_i} の expect_last 不一致 "
                        f"(期待: '{exp_l}' / 実際: '{actual_last[:80]}')\n{ctx_lines}"
                    )
                    continue

        target_cnt = max(0, el_i - sl_i + 1)
        old_slice_lf = "\n".join(lines[sl_i - 1: el_i])
        new_lf = new_t.replace("\r\n", "\n")
        guard_err = _check_large_replacement_guard(
            old_slice_lf, new_lf, target_cnt, force_large=force_large, is_line_edit=True
        )
        if guard_err:
            errs.append(f"line_edits {idx_orig} 本目 {rel_label}: {guard_err}")
            continue
        resolved.append((sl_i, el_i, idx_orig, new_t, new_lf))

    if errs:
        return cur_text, errs

    resolved.sort(key=lambda t: (t[0], t[1]), reverse=True)
    for sl_i, el_i, _idx_orig, new_t, new_lf in resolved:
        new_lines = new_lf.split("\n") if new_t != "" else []
        lines[sl_i - 1: el_i] = new_lines

    joined = maj_nl.join(lines)
    if has_trailing_nl and lines:
        joined += maj_nl
    return joined, []

def _ruff_cmd():
    """Ruff の呼び出し方（無ければ None）。見つけた結果は覚えておく（2026-12-09）。"""
    cache = globals().get("_RUFF_CMD_CACHE")
    if cache is not None:
        return cache or None
    import shutil as _sh
    import importlib.util as _ilu_r
    cmd = []
    exe = _sh.which("ruff")
    if exe:
        cmd = [exe]
    elif _ilu_r.find_spec("ruff") is not None:
        try:
            from ruff.__main__ import find_ruff_bin as _frb
            cmd = [str(_frb())]
        except Exception:
            cmd = [sys.executable, "-m", "ruff"]
    globals()["_RUFF_CMD_CACHE"] = cmd
    return cmd or None


_RUFF_SELECT = "F,E7,E9,W291,W293,B"


def _ruff_lines(text):
    """Ruff と同じ区切り（CRLF・CR・LF だけ）で行に分ける（行の終わりは残す・2026-12-09）。

    str.splitlines は改ページ（x0c）や U+2028 でも行を分けるので、Ruff の行番号とずれる。
    """
    parts = re.split(r"(?<=\n)|(?<=\r)(?!\n)", text)
    if parts and parts[-1] == "":
        parts.pop()
    return parts


def _ruff_fix_changed_lines(path, orig, cur):
    """直した行にだけ Ruff を当てる（2026-12-09）。

    安全な直し（fix の applicability が safe）は直した行に掛かるものだけ当て、
    直せない指摘は直した行のものだけ一言で返す。前からある指摘・設定ファイルには左右されない
    （--isolated で選ぶ規則を固定）。Ruff が無ければ黙って何もしない。
    戻り値: (直した後の本文, 返事に載せる行のリスト)
    """
    import difflib
    import json as _json
    import subprocess as _sp
    cmd = _ruff_cmd()
    if not cmd or orig == cur:
        return cur, []
    lines = _ruff_lines(cur)
    a = [ln.rstrip("\r\n") for ln in _ruff_lines(orig)]
    b = [ln.rstrip("\r\n") for ln in lines]
    changed = set()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            changed.update(range(j1 + 1, j2 + 1))
    if not changed:
        return cur, []
    try:
        cp = _sp.run(cmd + ["check", "--isolated", "--no-cache", "--select", _RUFF_SELECT, "--output-format", "json",
                            "--exit-zero", "--stdin-filename", str(path), "-"],
                     input=cur.encode("utf-8"), capture_output=True, timeout=15,
                     creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
        diags = _json.loads(cp.stdout.decode("utf-8") or "[]")
    except Exception:
        return cur, []

    def _hits(d):
        r0, r1 = d["location"]["row"], d["end_location"]["row"]
        return any(r in changed for r in range(r0, r1 + 1))

    starts = [0]
    for ln in lines:
        starts.append(starts[-1] + len(ln))

    def _off(loc):
        r = loc["row"] - 1
        if r >= len(lines):
            return len(cur)
        return starts[r] + loc["column"] - 1

    # 指摘は本文中の位置で持ち、行番号は返す直前に直した後の本文で数え直す（2026-12-09）
    edits, fixed, left = [], [], []
    for d in diags:
        if not _hits(d):
            continue
        fx = d.get("fix") or {}
        here = (_off(d["location"]), d["code"], d["message"])
        if fx.get("applicability") == "safe" and fx.get("edits"):
            span = [(_off(e["location"]), _off(e["end_location"]), e["content"]) for e in fx["edits"]]
            # 別の指摘の直しと重なる物・同じ所から始まる物は当てない（当てる順で結果が変わる）
            if any(not (e1 <= s2 or e2 <= s1) or s1 == s2 for s1, e1, _c in span for s2, e2, _d in edits):
                left.append(here)
                continue
            edits.extend(span)
            fixed.append((here[0], d["code"], fx.get("message") or d["message"], d["message"]))
        else:
            left.append(here)
    new = cur
    for s, e, c in sorted(edits, key=lambda x: (x[0], x[1]), reverse=True):  # 後ろから当てる（同じ頭なら長い方が先）
        new = new[:s] + c + new[e:]
    if new != cur:
        try:
            compile(new, str(path), "exec")
        except SyntaxError:
            # 直すと構文が壊れるなら全部戻し、直すはずだった指摘は未修正として返す
            left = sorted(left + [(o, code, msg) for o, code, _fm, msg in fixed], key=lambda x: x[0])
            new, fixed = cur, []
    applied = sorted(edits, key=lambda x: (x[0], x[1])) if new != cur else []

    def _row_after(off):
        # 前にある直しの分だけ位置をずらし、直しの中に入る位置は直しの頭に寄せる（行の区切りは Ruff と同じ）
        shift = 0
        for s, e, c in applied:
            if e <= off:
                shift += len(c) - (e - s)
                continue
            if s < off:
                off = s
            break
        p = off + shift
        return new.count("\n", 0, p) + new.count("\r", 0, p) - new.count("\r\n", 0, p) + 1

    def _fmt(items):
        out = [f"L{_row_after(o)} {code} {msg}" for o, code, msg in items[:6]]
        if len(items) > 6:
            out.append(f"ほか {len(items) - 6} 件")
        return " / ".join(out)

    notes = []
    if fixed:
        notes.append("Ruff が直した: " + _fmt([(o, code, fm) for o, code, fm, _m in fixed]))
    if left:
        notes.append("Ruff の指摘（直した行・未修正）: " + _fmt(left))
    return new, notes


def _py_fix_test_args(test):
    """py_fix の test の読み方: ""=おまかせ（当たる試験） / None=回さない / []=全部 / [...]=pytest に渡す引数（外側の引用符は外す）。"""
    t = (test or "").strip()
    if not t:
        return ""
    if t.lower() in ("none", "no", "-", "回さない"):
        return None
    if t.lower() in ("all", "全部"):
        return []
    return [a[1:-1] if len(a) >= 2 and a[0] == a[-1] and a[0] in ('"', "'") else a for a in shlex.split(t, posix=False)]


def _py_fix_no_edits(*items):
    """直す物が 1 つも渡されていないか（空の文字列・"[]" も無しと見る）。"""
    return all(x.strip() in ("", "[]") if isinstance(x, str) else not x for x in items)


def _py_fix_core(edits="", test="", undo=False, root=None, reload_fn=None, run_tests=None,
                 line_edits=None, force_large=False):
    """書かずに返した頼みは覚えておき、外れた物だけ {"redo": 番号, …} で送り直せるようにする（2026-12-25）。"""
    import tempfile
    import time as _tm
    sid = (os.environ.get("CLAUDE_CODE_SESSION_ID") or str(os.getpid()))[:8]
    pend = Path(tempfile.gettempdir()) / "gas_py_fix_pending" / f"{Path(root).resolve().name}_{sid}.json"
    if not undo:
        if isinstance(edits, str):
            edits = json.loads(edits) if edits.strip() else []
        if isinstance(edits, dict):
            edits = [edits]
        if any(isinstance(e, dict) and e.get("redo") for e in edits or []):
            edits, line_edits, why = _py_fix_take_pending(pend, edits, line_edits)
            if why:
                return f"[NG] 1 文字も書いていません\n- {why}"
    res = _py_fix_once(edits, test=test, undo=undo, root=root, reload_fn=reload_fn, run_tests=run_tests,
                       line_edits=line_edits, force_large=force_large)
    if not undo and res.startswith("[NG] 1 文字も書いていません") and edits:
        try:
            pend.parent.mkdir(parents=True, exist_ok=True)
            pend.write_text(json.dumps({"ts": _tm.time(), "edits": edits, "line_edits": line_edits}, ensure_ascii=False),
                            encoding="utf-8")
            if len(edits) > 1:
                res += ("\n送り直すのは外れた物だけでよい: py_fix(edits=[{\"redo\": 番号, \"old\": \"…\", \"new\": \"…\"}])"
                        f"（頼み {len(edits)} 本は道具が覚えている。そのままなら {{\"redo\": 1}}）")
        except (OSError, TypeError, ValueError):
            pass
    return res


def _py_fix_take_pending(pend, edits, line_edits):
    """覚えた頼みの番号の所だけ差し替えた並びを返す → (edits, line_edits, 使えない理由)。{"redo": 番号, "drop": true} はやめる。"""
    import time as _tm
    try:
        d = json.loads(pend.read_text(encoding="utf-8"))
        base = list(d["edits"])
        if _tm.time() - float(d["ts"]) > 1800:
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        return edits, line_edits, "redo で直せる前の頼みがありません（書いた後か、時間が経った）。全部を送ってください"
    extra = []
    for e in edits:
        k = e.get("redo") if isinstance(e, dict) else None
        if not k:
            extra.append(e)
            continue
        old = base[int(k) - 1] if 0 < int(k) <= len(base) else None
        if not isinstance(old, dict):
            return edits, line_edits, f"redo の {k} 本目は、前の頼み（{len(base)} 本）にありません"
        put = {x: v for x, v in e.items() if x not in ("redo", "drop")}
        whole = any(x in put for x in ("old", "symbol", "after", "before", "content"))
        base[int(k) - 1] = None if e.get("drop") else ({"file": old.get("file"), **put} if whole else {**old, **put})
    return [e for e in base if e is not None] + extra, line_edits or d.get("line_edits"), ""


def _py_fix_once(edits="", test="", undo=False, root=None, reload_fn=None, run_tests=None,
                 line_edits=None, force_large=False):
    """直す・構文の確かめ・読み直し・当たる試験までを 1 回で回す（2026-12-04）。

    edits: [{"file": 道具のフォルダからの相対パス, "old": 直す前の文, "new": 直した後の文}, ...]（JSON 文字列でも可）。
      old は 1 か所に決まる長さで（"count": N なら N か所とも直す。数が違えば書かない）。old を "" にして無いファイルを名指しするか、{"file", "content": 全文} で新しく作る。
      .py は名前でも直せる（py_symbols.apply_symbol_edit）: {"file", "symbol": "Cls.meth", "body": def の全文}＝丸ごと差し替え /
      {"file", "symbol", "delete": true}＝消す / {"file", "after" か "before": 名前, "body": 足す本文}。
      どれか 1 本でも当たらない・構文が壊れる・呼び元と合わなくなるなら、1 文字も書かずに理由を返す
      （呼び元の止めは、どれか 1 本に "force": true で外せる）。
    test: ""=直したモジュールを読み込む試験だけ回す / "all"=全部 / "none"=回さない / それ以外=pytest に渡す引数。
      直す物が無くて test があれば、何も書かずに試験だけ回す（読み直しも控えもしない・2026-12-24）。
    undo: True で直前の py_fix を元に戻す（読み直しまでする）。
    """
    import difflib
    import shutil
    import tempfile
    import time as _time
    import json as _json
    import os as _os
    import re as _re
    from pathlib import Path as _P

    import py_symbols as _pysym

    root = _P(root).resolve()
    text_ext = {".py", ".json", ".md", ".js", ".gs", ".html", ".txt", ".yml", ".yaml", ".ini", ".toml", ".css", ".tsv"}
    bak_base = _P(tempfile.gettempdir()) / "py_fix_backup" / _re.sub(r"[^\w.-]", "_", root.name)
    last_file = bak_base / "last.json"
    stamp_f = _P(tempfile.gettempdir()) / "gas_manager_test_ok.json"
    t0 = _time.perf_counter()

    def _invalidate_stamp():
        try:
            if stamp_f.is_file():
                stamp_f.unlink()
        except Exception:
            pass

    def _needs_combo_sync(rel_list):
        return any(rp == "gas_turbo_core.js" or rp.startswith("combo_ui_parts/") or rp.startswith("combo_server_parts/") for rp in rel_list)

    def _sync_combo_if_needed(rel_list):
        if not _needs_combo_sync(rel_list) or not (root / "build_combo_templates.py").is_file():
            return ""
        try:
            import importlib.util as _ilu
            spec_b = _ilu.spec_from_file_location("_bct_dyn", str(root / "build_combo_templates.py"))
            mod_b = _ilu.module_from_spec(spec_b)
            spec_b.loader.exec_module(mod_b)
            mod_b.build_all()
            return "テンプレート同期: 済み（build_combo_templates）"
        except Exception as e_bct:
            return f"テンプレート同期: 失敗（{e_bct}）"

    def _reload():
        if reload_fn is None:
            return ""
        try:
            r = str(reload_fn())
            return "読み直し: " + ("済み" if ("SUCCESS" in r or "読み直しました" in r) else r.splitlines()[0][:120])
        except Exception as e:
            return f"読み直し: 失敗（{e}）"

    if undo:
        if not last_file.exists():
            return "[NG] 戻せる py_fix がありません。"
        info = _json.loads(last_file.read_text(encoding="utf-8"))
        back = []
        restored_rels = []
        for item in info.get("files", []):
            p = _P(item["path"])
            rel_s = str(p.relative_to(root)).replace("\\", "/")
            restored_rels.append(rel_s)
            if item.get("created"):
                if p.exists():
                    p.unlink()
                back.append(f"- {p.relative_to(root)}（作ったファイルを消した）")
            else:
                shutil.copy2(item["backup"], p)
                back.append(f"- {p.relative_to(root)}")
        last_file.unlink()
        _invalidate_stamp()
        sync_msg = _sync_combo_if_needed(restored_rels)
        tail_lines = [x for x in (sync_msg, _reload()) if x]
        return "[OK] 直前の py_fix を戻しました\n" + "\n".join(back + tail_lines)

    if isinstance(edits, str):
        edits = _json.loads(edits) if edits.strip() else []
    if isinstance(edits, dict):
        edits = [edits]
    if isinstance(line_edits, str):
        line_edits = _json.loads(line_edits) if line_edits.strip() else []
    if isinstance(line_edits, dict):
        line_edits = [line_edits]
    line_edits = list(line_edits or [])
    if not edits and not line_edits:
        only = _py_fix_test_args(test)
        if run_tests is None or only is None or only == "":
            return ("使い方: py_fix(edits=[{\"file\": \"相対パス\", \"old\": \"直す前\", \"new\": \"直した後\"}], line_edits=[...], test=\"\")"
                    " / 試験だけ回すなら py_fix(test=\"all\") か py_fix(test=\"test_x.py -k 語\")")
        return f"{run_tests(only)}\n（試験だけ・何も直していません・全体 {_time.perf_counter() - t0:.1f} 秒）"

    def _load_file_into_plan(f_raw, idx_label, allow_create=False):
        p = _P(f_raw) if _os.path.isabs(f_raw) else (root / f_raw)
        p = p.resolve()
        if root not in p.parents:
            errs.append(f"{idx_label}: 道具のフォルダの外は直しません: {f_raw}")
            return None
        if p.suffix.lower() not in text_ext and p.name not in (".gitignore", ".gitattributes", "LICENSE"):
            errs.append(f"{idx_label}: {p.suffix} は直しません（.bas 等の CP932 のファイルは VBA の手で）: {f_raw}")
            return None
        if p not in plan:
            if p.exists():
                raw = p.read_bytes()
                bom = raw.startswith(b"\xef\xbb\xbf")
                try:
                    txt = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    errs.append(f"{idx_label}: UTF-8 で読めないので直しません: {f_raw}")
                    return None
                crlf_cnt = txt.count("\r\n")
                lf_only_cnt = txt.count("\n") - crlf_cnt
                maj_nl = "\r\n" if (crlf_cnt > 0 and crlf_cnt >= lf_only_cnt) else "\n"
                plan[p] = {"orig": txt, "cur": txt, "nl": maj_nl, "bom": bom, "created": False}
            elif allow_create:
                plan[p] = {"orig": "", "cur": "", "nl": "\n", "bom": False, "created": True}
            else:
                errs.append(f"{idx_label}: ファイルがありません: {f_raw}")
                return None
        return p

    edits, x_errs, x_notes = _pysym.expand_edits(edits, root)  # start/end・after_line・from の短い書き方を開く
    if x_errs:
        return "[NG] 1 文字も書いていません\n" + "\n".join(f"- {x}" for x in x_errs)
    plan = {}     # path -> {"orig", "cur", "nl", "bom", "created"}
    errs = []
    sym_notes = []
    for i, e in enumerate(edits, 1):
        f = e.get("file") or e.get("path")
        if "content" in e and "old" not in e and not _pysym.is_symbol_edit(e):
            # {"file", "content"} は新しいファイルを丸ごと作る（あるファイルは上書きしない）
            if f and (root / f).exists():
                errs.append(f"{i} 本目 {f}: もうあるファイルです。content は新しく作るときだけ（直すなら old/new か symbol）")
                continue
            e = {**e, "old": "", "new": e["content"]}
        if _pysym.is_symbol_edit(e):
            # 名前で直す（Serena に学んだ・2026-12-10）: 直す前の文を写さず、関数・クラスを名前で指して差し替え・足し・消す
            if not f:
                errs.append(f"{i} 本目: file が要ります")
                continue
            p = _load_file_into_plan(f, f"{i} 本目")
            if p is None:
                continue
            if p.suffix != ".py":
                errs.append(f"{i} 本目 {f}: 名前で直せるのは .py だけです（ほかは old/new で）")
                continue
            try:
                plan[p]["cur"], s_note = _pysym.apply_symbol_edit(plan[p]["cur"], e, nl=plan[p]["nl"])
                sym_notes.append(s_note)
            except _pysym.SymbolEditError as s_err:
                errs.append(f"{i} 本目 {f}: {s_err}")
            continue
        func_scope = str(e.get("func") or e.get("function") or "").strip()
        old = e.get("old", e.get("old_text", e.get("target")))
        new = e.get("new", e.get("new_text", e.get("replacement")))
        if not f or old is None or new is None:
            errs.append(f"{i} 本目: file・old・new が要ります")
            continue
        p = _load_file_into_plan(f, f"{i} 本目", allow_create=(old == ""))
        if p is None:
            continue
        st = plan[p]
        nl = st["nl"]
        old_lf = old.replace("\r\n", "\n")
        new_lf = new.replace("\r\n", "\n")
        o = old_lf.replace("\n", nl)
        n = new_lf.replace("\n", nl)
        if o == "":
            if st["cur"]:
                errs.append(f"{i} 本目: old が空なのは新しいファイルを作るときだけです: {f}")
            else:
                st["cur"] = n
            continue
        guard_err = _check_large_replacement_guard(
            old_lf, new_lf, len(old_lf.splitlines()), force_large=force_large, is_line_edit=False
        )
        if guard_err:
            errs.append(f"{i} 本目 {f}: {guard_err}")
            continue
        scope_s, scope_e = 0, len(st["cur"])
        if func_scope and p.suffix == ".py":
            try:
                scope_s, scope_e = _pysym.def_char_span(st["cur"], func_scope)
            except _pysym.SymbolEditError as fs_err:
                errs.append(f"{i} 本目 {f}（func={func_scope}）: {fs_err}")
                continue
        seg_cur = st["cur"][scope_s:scope_e]
        c = seg_cur.count(o)
        want_n = e.get("count")
        if want_n not in (None, "", False):
            # 同じ文を全部直す（Serena の expected_count に学んだ）: 数が合うときだけ全部置き換え、合わなければ場所を返して書かない
            try:
                want_n = int(want_n)
            except (TypeError, ValueError):
                errs.append(f"{i} 本目 {f}: count は数で書いてください（例 \"count\": 3）")
                continue
            if want_n >= 1 and c == want_n:
                st["cur"] = st["cur"][:scope_s] + seg_cur.replace(o, n) + st["cur"][scope_e:]
                continue
            at, k0 = [], seg_cur.find(o)
            while k0 >= 0 and len(at) < 12:
                at.append("L" + str(st["cur"].count("\n", 0, scope_s + k0) + 1))
                k0 = seg_cur.find(o, k0 + len(o))
            where = "（" + "・".join(at) + "）" if at else ""
            errs.append(f"{i} 本目 {f}: 直す前の文が {c} か所{where}あり、count の {want_n} と合いません。"
                        "数を合わせるか、func で関数の中に絞ってください")
            continue
        if c == 1:
            st["cur"] = st["cur"][:scope_s] + seg_cur.replace(o, n, 1) + st["cur"][scope_e:]
            continue
        # LF/CRLF 混在ファイル救済: 行末差を吸収した正規表現でちょうど1箇所に決まるなら、該当範囲の改行に合わせて置換
        if c == 0 and "\n" in old_lf:
            pat_parts = [_re.escape(part) for part in old_lf.split("\n")]
            flex_re = _re.compile(r"\r?\n".join(pat_parts))
            m_all = list(flex_re.finditer(seg_cur))
            if len(m_all) == 1:
                m0 = m_all[0]
                matched_seg = m0.group(0)
                local_nl = "\r\n" if "\r\n" in matched_seg else nl
                n_local = new_lf.replace("\n", local_nl)
                st["cur"] = st["cur"][:scope_s] + seg_cur[:m0.start()] + n_local + seg_cur[m0.end():] + st["cur"][scope_e:]
                continue
            if len(m_all) > 1:
                c = len(m_all)
        hint = ""
        if c == 0:
            key = next((ln.strip() for ln in old_lf.splitlines() if ln.strip()), "")
            hits = [str(k) for k, ln in enumerate(st["cur"].splitlines(), 1) if key and key in ln][:5]
            hint = f"（1 行目「{key[:40]}」は {', '.join(hits)} 行目にある）" if hits else "（1 行目も見つからない）"
            hint += _format_near_miss(st["cur"], old_lf, radius=5)
        elif c > 1:
            # 複数一致時は各ヒット箇所の行番号と前後1行を提示し、py_inspect無しで即再送できるようにする
            cur_lines = st["cur"].splitlines()
            first_ln = old_lf.splitlines()[0] if old_lf.splitlines() else old_lf
            hit_lns = [k for k, ln in enumerate(cur_lines, 1) if first_ln in ln]
            if not hit_lns:
                key = next((ln.strip() for ln in old_lf.splitlines() if ln.strip()), "")
                hit_lns = [k for k, ln in enumerate(cur_lines, 1) if key and key in ln]
            if hit_lns:
                previews = []
                for hl in hit_lns[:5]:
                    lo_h = max(1, hl - 1)
                    hi_h = min(len(cur_lines), hl + 1)
                    seg = " / ".join(f"L{n}:{cur_lines[n - 1].strip()[:55]}" for n in range(lo_h, hi_h + 1))
                    previews.append(f"  - {seg}")
                hint = "\n" + "\n".join(previews)
        errs.append(f"{i} 本目 {f}: 直す前の文が {c} か所{hint}。1 か所に決まるよう前後を足してください")

    le_notes = list(x_notes)
    # line_edits をファイル単位にまとめて降順適用
    if line_edits:
        default_file = None
        if len(plan) == 1:
            default_file = str(next(iter(plan.keys())))
        grouped_le: dict = {}
        for j, le in enumerate(line_edits, 1):
            f_le = le.get("file") or le.get("path") or default_file
            if not f_le:
                errs.append(f"line_edits {j} 本目: file（または path）が要ります")
                continue
            p_le = _load_file_into_plan(f_le, f"line_edits {j} 本目", allow_create=False)
            if p_le is None:
                continue
            grouped_le.setdefault(p_le, []).append(le)
        for p_le, le_list in grouped_le.items():
            st_le = plan[p_le]
            rel_lbl = str(p_le.relative_to(root)).replace("\\", "/")
            new_txt, le_errs = _apply_line_edits_to_text(
                st_le["cur"], st_le["nl"], le_list, rel_lbl, force_large=force_large, notes=le_notes
            )
            if le_errs:
                errs.extend(le_errs)
            else:
                st_le["cur"] = new_txt
    if errs:
        return "[NG] 1 文字も書いていません\n" + "\n".join(f"- {x}" for x in errs)

    ruff_notes = []
    for p, st in plan.items():
        if p.suffix == ".py":
            if not st["created"]:
                st["cur"], added_imp = _pysym.add_missing_imports(st["orig"], st["cur"], p.parent)
                if added_imp:
                    le_notes.append(f"{p.name} に足りない {'・'.join(added_imp)} を足した")
            st["cur"], r_notes = _ruff_fix_changed_lines(p, st["orig"], st["cur"])
            ruff_notes.extend(r_notes)

    overrides_map = {p: st["cur"] for p, st in plan.items()}
    ui_js_checked = False
    for p, st in plan.items():
        rel_norm = str(p.relative_to(root)).replace("\\", "/")
        if p.suffix == ".py":
            try:
                compile(st["cur"], str(p), "exec")
            except SyntaxError as se:
                src_lns = st["cur"].splitlines() or [""]
                err_ln = max(1, min(len(src_lns), se.lineno or 1))
                ctx_s = max(1, err_ln - 3)
                ctx_e = min(len(src_lns), err_ln + 3)
                ctx_txt = "\n".join(
                    f"  {'>>' if n == err_ln else '  '} L{n}: {src_lns[n - 1][:160]}"
                    for n in range(ctx_s, ctx_e + 1)
                )
                return (f"[NG] 1 文字も書いていません（構文が壊れる）\n- {p.relative_to(root)}:{se.lineno}: {se.msg}\n"
                        f"{ctx_txt}")
        elif p.suffix == ".json":
            try:
                _json.loads(st["cur"])
            except ValueError as je:
                return f"[NG] 1 文字も書いていません（JSON が壊れる）\n- {p.relative_to(root)}: {je}"
        elif p.suffix == ".js":
            if rel_norm.startswith("combo_ui_parts/"):
                if ui_js_checked:
                    continue
                ui_js_checked = True
            js_err = _check_js_syntax_for_repo(root, rel_norm, overrides=overrides_map, scratch_dir=bak_base)
            if js_err:
                return f"[NG] 1 文字も書いていません（JS 構文が壊れる）\n- {p.relative_to(root)}: {js_err}"
        if p.suffix == ".py" and not st["created"]:
            undef_errs = _check_py_undefined_names(st["orig"], st["cur"])
            if undef_errs:
                # 確認ターンを省くため、そのファイルのトップレベル import 一覧をその場で併記する
                imp_lines = [
                    ln.strip() for ln in st["cur"].splitlines()[:60]
                    if ln.startswith(("import ", "from "))
                ][:12]
                imp_hint = ("\n[このファイルの import]\n  " + "\n  ".join(imp_lines)) if imp_lines else ""
                return (
                    "[NG] 1 文字も書いていません（未定義変数の疑い・NameError 防止）\n"
                    + "\n".join(f"- {p.relative_to(root)}: {u}" for u in undef_errs[:8])
                    + imp_hint
                )
        pc_path = root / "publish_check.py"
        if pc_path.is_file():
            try:
                pc_cache = globals().setdefault("_PUBLISH_CHECK_CACHE", {})
                pc_st = pc_path.stat()
                pc_sig = (str(pc_path), pc_st.st_mtime_ns, pc_st.st_size)
                mod_pc = pc_cache.get(pc_sig)
                if mod_pc is None:
                    import importlib.util as _ilu_pc
                    spec_pc = _ilu_pc.spec_from_file_location("_pc_dyn", str(pc_path))
                    mod_pc = _ilu_pc.module_from_spec(spec_pc)
                    spec_pc.loader.exec_module(mod_pc)
                    pc_cache.clear()
                    pc_cache[pc_sig] = mod_pc
                if hasattr(mod_pc, "check_text_problems"):
                    pub_probs = mod_pc.check_text_problems(rel_norm, st["cur"])
                    if pub_probs:
                        return "[NG] 1 文字も書いていません（公開前検査の禁止語・禁止パターン）\n" + "\n".join(f"- {x}" for x in pub_probs[:8])
            except Exception:
                pass
    # 引数を変えた・消した関数の呼び元がまだ合うかを、書く前に確かめる（Serena の参照探しに学んだ・2026-12-10）
    caller_notes = []
    py_changes = [(str(p.relative_to(root)).replace("\\", "/"), st["orig"], st["cur"])
                  for p, st in plan.items() if p.suffix == ".py" and not st["created"] and st["orig"] != st["cur"]]
    if py_changes:
        try:
            cc_over = {str(p.relative_to(root)).replace("\\", "/"): st["cur"] for p, st in plan.items() if p.suffix == ".py"}
            cc_hard, caller_notes = _pysym.check_callers(root, py_changes, overrides=cc_over)
        except Exception as cc_err:
            cc_hard, caller_notes = [], [f"呼び元の確かめは飛ばしました（{type(cc_err).__name__}: {cc_err}）"]
        if cc_hard and not any(isinstance(x, dict) and x.get("force") for x in list(edits) + list(line_edits)):
            return ("[NG] 1 文字も書いていません（呼び元と合わなくなる）\n" + "\n".join(f"- {x}" for x in cc_hard)
                    + "\n直し方: 呼び元も同じ回の edits で直すか、足した引数に既定値を付けて前の呼び方も通す。"
                      "わかって進めるなら、どれか 1 本に \"force\": true")
        if cc_hard:
            caller_notes = ["force で進めた（合わない呼び元が残る）: " + " / ".join(cc_hard[:4])] + caller_notes
    seq_n = getattr(_py_fix_core, "_seq", 0) + 1
    _py_fix_core._seq = seq_n
    bak_dir = bak_base / f"{_time.strftime('%Y%m%d_%H%M%S')}_{_time.time_ns() % 1000000:06d}_{seq_n:03d}"
    bak_dir.mkdir(parents=True, exist_ok=True)
    rec = []
    report = []
    try:
        for k, (p, st) in enumerate(plan.items()):
            if st["created"]:
                p.parent.mkdir(parents=True, exist_ok=True)
                rec.append({"path": str(p), "created": True})
            else:
                b = bak_dir / f"{k}_{p.name}"
                shutil.copy2(p, b)
                rec.append({"path": str(p), "backup": str(b)})
            data = st["cur"].encode("utf-8")
            p.write_bytes((b"\xef\xbb\xbf" if st["bom"] else b"") + data)
            a, b2 = st["orig"].splitlines(), st["cur"].splitlines()
            ops = difflib.SequenceMatcher(None, a, b2, autojunk=False).get_opcodes()
            plus = sum(j2 - j1 for tag, i1, i2, j1, j2 in ops if tag != "equal")
            minus = sum(i2 - i1 for tag, i1, i2, j1, j2 in ops if tag != "equal")
            rows = []
            for tag, i1, i2, j1, j2 in ops:
                if tag == "delete":
                    # 消しただけの所（この行の前で消えた行の数。[見直し] はここから先の関数を直した関数に数えない）
                    rows.append(f"{j1 + 1}(−{i2 - i1})")
                elif tag != "equal":
                    rows.append(f"{j1 + 1}" if j2 - j1 <= 1 else f"{j1 + 1}-{j2}")
            net_d = len(b2) - len(a)
            delta_s = f" / 計{net_d:+d}行" if net_d else ""
            report.append(f"- {p.relative_to(root)}: {', '.join(rows[:8]) or '-'} 行目（+{plus} −{minus}{delta_s}）" + ("（新しく作った）" if st["created"] else ""))
    except Exception as write_err:
        for item in reversed(rec):
            rp = _P(item["path"])
            try:
                if item.get("created"):
                    if rp.exists():
                        rp.unlink()
                else:
                    shutil.copy2(item["backup"], rp)
            except Exception:
                pass
        return f"[NG] 書き込み中にエラーが発生したため全ファイルをロールバックしました: {write_err}"
    last_file.write_text(_json.dumps({"files": rec}, ensure_ascii=False), encoding="utf-8")
    _invalidate_stamp()

    total_ops = len(edits) + len(line_edits)
    out = [f"[OK] 直しました（{len(plan)} ファイル・{total_ops} か所）"] + report
    if sym_notes:
        out.append("名前で: " + " / ".join(sym_notes[:6]))
    out.extend("[呼び元] " + x for x in caller_notes[:4])
    if le_notes:
        out.append("注: " + " / ".join(le_notes[:6]))
    out.extend(ruff_notes)
    made = [p.relative_to(root).as_posix() for p, st in plan.items() if st["created"]]
    if made and (root / "publish_check.py").is_file():
        listed = (root / "publish_check.py").read_text(encoding="utf-8", errors="replace")
        loose = [r for r in made if "/" not in r and f'"{r}"' not in listed]
        if loose:
            out.append("[公開の一覧に無い] " + "・".join(loose) + "（公開するなら publish_check.py の PUBLIC_FILES、"
                       "手元だけなら allowed_local に足す。どちらにも無いと公開前の検査で止まります）")
    rel_paths = [str(p.relative_to(root)).replace("\\", "/") for p in plan]
    sync_msg = _sync_combo_if_needed(rel_paths)
    if sync_msg:
        out.append(sync_msg)
    if any(p.suffix == ".py" and not p.name.startswith("test_") for p in plan):
        _skip_srv = not any(p.name == "gas_mcp_server.py" for p in plan)
        if _skip_srv:
            globals()["_SKIP_SELF_RELOAD_ONCE"] = True
        try:
            rel_msg = _reload()
            if str(rel_msg).startswith("読み直し: 失敗"):
                raise RuntimeError(rel_msg)
            out.append(rel_msg)
        except Exception as rel_err:
            for item in reversed(rec):
                rp = _P(item["path"])
                try:
                    if item.get("created"):
                        if rp.exists():
                            rp.unlink()
                    else:
                        shutil.copy2(item["backup"], rp)
                except Exception:
                    pass
            return f"[NG] 再読込中にエラーが発生したため全ファイルをロールバックしました: {rel_err}"
        finally:
            globals().pop("_SKIP_SELF_RELOAD_ONCE", None)

    raw_args = _py_fix_test_args(test)
    if raw_args is None or raw_args == []:
        args = raw_args
    elif raw_args:
        # 存在しない .py テスト名指定による空振り失敗を防ぎ、存在するファイルのみ実行（空なら自動選定へ）
        args = []
        skipped_t = []
        for a in raw_args:
            if not a.startswith("-") and a.endswith(".py") and "::" not in a and not (root / a).exists():
                skipped_t.append(a)
            else:
                args.append(a)
        if skipped_t:
            out.append(f"試験指定の自動補正: 存在しない {', '.join(skipped_t)} を除外")
        if not args:
            args = _select_related_tests_for_paths(root, rel_paths, fallback_all=True)
    else:
        changed_funcs_map = {}
        for p_cf, st_cf in plan.items():
            if p_cf.suffix == ".py" and not st_cf["created"]:
                rel_cf = str(p_cf.relative_to(root)).replace("\\", "/")
                cfns = _detect_changed_top_defs(st_cf["orig"], st_cf["cur"])
                if cfns:
                    changed_funcs_map[rel_cf] = cfns
        tests = _select_related_tests_for_paths(root, rel_paths, fallback_all=False, changed_funcs_map=changed_funcs_map)
        args = tests or None
        if not tests:
            out.append("試験: 直したモジュールを読み込む試験が無いので回していません（全部なら test=\"all\"）")
    if args is not None and run_tests is not None:
        t_res = run_tests(args)
        out.append(t_res)
        if args == [] and str(t_res).startswith("[OK]"):
            try:
                import hashlib as _hl
                import subprocess as _sp_st
                kw_st = {"creationflags": 0x08000000} if _os.name == "nt" else {}
                h_st = _hl.sha1()
                for c_g in (["rev-parse", "HEAD"], ["diff", "HEAD"]):
                    r_g = _sp_st.run(["git", "-c", "core.quotepath=false", "-C", str(root)] + c_g, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, **kw_st)
                    h_st.update((r_g.stdout or "").encode("utf-8", "replace"))
                    h_st.update(b"\0")
                stamp_f.write_text(_json.dumps({"fp": h_st.hexdigest()[:16], "scope": "full", "ts": _time.time()}, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
    out.append(f"（全体 {_time.perf_counter() - t0:.1f} 秒・戻すなら py_fix(undo=True)）")
    out.append(_track_ai_turn("fix"))
    return "\n".join(x for x in out if x)


def _time_now() -> float:
    import time as _t
    return _t.time()


_AI_TURN_IDLE_SEC = 90


def _bg_test_note(info):
    """裏で回した全部の試験が落ちていたら一言（落ちていなければ空・2026-12-09）。"""
    if not isinstance(info, dict) or info.get("test_rc") in (0, None):
        return ""
    tail = " / ".join(str(x) for x in (info.get("test_tail") or [])[:6])
    return f"[注] {info.get('sha', '')} を push した後の全部の試験が落ちています: {tail}。直して publish し直してください。"


def _bg_publish_status_note(path=None):
    """前回の裏の push と全部の試験の結果を読む（py の道具の返事の末尾に出す・試験中は本物を読まない）。"""
    if path is None:
        if "PYTEST_CURRENT_TEST" in os.environ:
            return ""
        import tempfile as _tf
        path = Path(_tf.gettempdir()) / "gas_manager_push_bg.json"
    try:
        info = json.loads(Path(path).read_text(encoding="utf-8"))
        if info.get("rc") not in (0, None):
            return (f"[注] {info.get('sha', '')} の裏の push が失敗しています: {str(info.get('err', ''))[:200]}。"
                    "commit は手元にあるので git push で送り直してください。")
        return _bg_test_note(info)
    except Exception:
        return ""


_CI_WATCH_CODE = (
    "import json,os,subprocess,sys,time\n"
    "r,s,f=sys.argv[1:4]\n"
    "kw=dict(capture_output=True,text=True,encoding='utf-8',errors='replace',cwd=r,"
    "creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))\n"
    "def put(d):\n"
    "    open(f,'w',encoding='utf-8').write(json.dumps(d,ensure_ascii=False))\n"
    "full=(subprocess.run(['git','rev-parse',s],**kw).stdout or '').strip() or s\n"
    "d={'sha':s,'ci':None}\n"
    "put(d)\n"
    "rid=''\n"
    "for _ in range(40):\n"
    "    rid=(subprocess.run(['gh','run','list','--commit',full,'-L','1','--json','databaseId','-q','.[0].databaseId'],**kw).stdout or '').strip()\n"
    "    if rid: break\n"
    "    time.sleep(3)\n"
    "if not rid:\n"
    "    d['ci']='none'\n"
    "else:\n"
    "    d['run']=rid\n"
    "    w=subprocess.run(['gh','run','watch',rid,'--exit-status'],**kw)\n"
    "    d['ci']='success' if w.returncode==0 else 'failure'\n"
    "    if w.returncode:\n"
    "        lg=subprocess.run(['gh','run','view',rid,'--log-failed'],**kw).stdout or ''\n"
    "        d['tail']=[x.split('Z ',1)[-1].strip() for x in lg.splitlines() if 'FAILED ' in x or ' failed' in x][:8]\n"
    "put(d)\n"
)


def _ci_watch_path():
    import tempfile as _tf
    return Path(_tf.gettempdir()) / "gas_manager_ci_bg.json"


def _start_ci_watch(sha: str, root: Path | None = None) -> bool:
    """push した sha の CI（GitHub Actions）を裏で見張る（前で待たない・2026-12-10）。

    結果は一時ファイルに残し、落ちていれば次の py の道具の返事の末尾に [注] で出す。
    gh が無い・CI の設定が無い・試験の中なら見張らず False。
    """
    import shutil as _sh
    import subprocess as _sp
    root = Path(root) if root is not None else Path(__file__).resolve().parent
    if (not sha or "PYTEST_CURRENT_TEST" in os.environ or not _sh.which("gh")
            or not (root / ".github" / "workflows").is_dir()):
        return False
    try:
        kw = {"creationflags": 0x08000000 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
        _sp.Popen([sys.executable, "-c", _CI_WATCH_CODE, str(root), sha, str(_ci_watch_path())],
                  stdin=_sp.DEVNULL, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, **kw)
        return True
    except Exception:
        return False


def _bg_ci_note(info) -> str:
    """裏で見張った CI が落ちていたら一言（通った・まだ走っているなら空）。"""
    if not isinstance(info, dict) or info.get("ci") != "failure":
        return ""
    tail = " / ".join(str(x) for x in (info.get("tail") or [])[:6])
    return (f"[注] {info.get('sha', '')} の CI（GitHub Actions）が落ちています: {tail}。"
            f"gh run view {info.get('run', '')} --log-failed で読んで直し、publish し直してください。")


def _bg_ci_status_note(path=None) -> str:
    """前回 push した後の CI の結果を読む（py の道具の返事の末尾に出す・試験中は本物を読まない）。"""
    if path is None:
        if "PYTEST_CURRENT_TEST" in os.environ:
            return ""
        path = _ci_watch_path()
    try:
        return _bg_ci_note(json.loads(Path(path).read_text(encoding="utf-8")))
    except Exception:
        return ""


def _ai_sid():
    """この道具を起こした Claude Code の会話の印（先頭 8 文字・無ければ空）。フックも同じ環境変数を書く。"""
    return (os.environ.get("CLAUDE_CODE_SESSION_ID") or "")[:8]


def _last_ask_ts(path=None, mine=None):
    """UserPromptSubmit フックが .py_turns.jsonl に残した、頼みを受けた時刻（無ければ None・2026-12-09）。

    ほかの会話の印（sid が違う）は飛ばす。同じ会話の印は古くても拾う（読むだけで 10 分を超える頼みもある）。
    sid の無い古い形の印は、別の会話の物かもしれないので 10 分以内の物だけ拾う。
    """
    if path is None:
        if "PYTEST_CURRENT_TEST" in os.environ:
            return None
        path = Path(__file__).resolve().parent / ".py_turns.jsonl"
    mine = _ai_sid() if mine is None else mine
    try:
        with open(path, "rb") as f_a:
            f_a.seek(0, 2)
            f_a.seek(max(0, f_a.tell() - 16384))
            tail = f_a.read().decode("utf-8", "ignore").splitlines()
    except OSError:
        return None
    import time as _t
    now = _t.time()
    recs = []  # この会話の ask（頼みを受けた）と done（返事を書き終えた）
    for ln in tail:
        if '"kind": "ask"' not in ln and '"kind": "done"' not in ln:
            continue
        try:
            rec = json.loads(ln)
            ts = float(rec["ts"])
            if rec.get("sid"):
                if rec["sid"] != mine:
                    continue
            elif not 0 <= now - ts < 600:
                continue
            recs.append((rec.get("kind"), ts))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    if not any(k == "done" for k, _t2 in recs):
        asks = [t2 for k, t2 in recs if k == "ask"]
        return asks[-1] if asks else None
    # 終わりの印があれば、その後の一番早い ask から数える（頼みの途中の一言で数え直さない・2026-12-09）
    found = None
    for k, t2 in reversed(recs):
        if k == "done":
            return found
        found = t2
    return found


def _track_ai_turn(kind: str = "", reset: bool = False) -> str:
    """AI の経過時間・ツール呼出回数を可視化し、小出し調査やターン浪費を毎ターン自己検知させる。"""
    import time as _t
    now = _t.time()
    st = globals().setdefault("_AI_TURN_STATE", {"start_ts": now, "last_ts": now, "inspect": 0, "fix": 0})
    # フックの印が無いときは、90 秒空いたら次の頼みとみなして 0 に戻す（目安。考え込むと頼みの中でも 90 秒を超えることがある・2026-12-09）
    # フックが頼みを受けた時刻を残していれば、そこから数える（頭の中で考えた分も入る・間が空いても数え直さない）
    ask_ts = None if reset else _last_ask_ts()
    if ask_ts and ask_ts != st.get("ask_ts"):
        st.update(start_ts=ask_ts, last_ts=now, inspect=0, fix=0, ask_ts=ask_ts)
    elif reset or (not st.get("ask_ts") and now - st.get("last_ts", now) > _AI_TURN_IDLE_SEC):
        st["start_ts"] = now
        st["last_ts"] = now
        st["inspect"] = 0
        st["fix"] = 0
        if reset:
            return ""
    st["last_ts"] = now
    if kind in ("inspect", "fix"):
        st[kind] = st.get(kind, 0) + 1
    elapsed = int(max(0, now - st.get("start_ts", now)))
    ic, fc = st.get("inspect", 0), st.get("fix", 0)
    try:  # 呼び出しごとの時刻を残し、ターンごとの重さを後から実測できるようにする（試験中は本物のファイルに書かない）
        if "PYTEST_CURRENT_TEST" in os.environ:
            raise RuntimeError
        import json as _jt
        with open(Path(__file__).resolve().parent / ".py_turns.jsonl", "a", encoding="utf-8") as f_t:
            rec_t = {"ts": round(now, 2), "kind": kind, "elapsed": elapsed}
            if _ai_sid():
                rec_t["sid"] = _ai_sid()  # 会話ごとに分けて測れるように
            f_t.write(_jt.dumps(rec_t) + "\n")
    except Exception:
        pass
    bg_n = "\n".join(x for x in (_bg_publish_status_note(), _bg_ci_status_note()) if x)
    if kind == "inspect" and "PYTEST_CURRENT_TEST" not in os.environ:  # 直前に必ず目に入る所に、写さずに直す書き方を置く
        import py_symbols as _ps_hint
        bg_n = "\n".join(x for x in (bg_n, _ps_hint.SHORT_FORMS) if x)
    return f"[⏱ 経過 {elapsed}s | inspect:{ic} / fix:{fc}]" + (f"\n{bg_n}" if bg_n else "")


def _py_fix_batch_core(edits, test="auto", force_large=False, root=None, reload_fn=None, run_tests=None):
    """複数ファイルにまたがる修正を1トランザクション（全成功 or 全ロールバック）・1テストで適用する。"""
    import json as _json

    import py_symbols as _pysym

    if isinstance(edits, str):
        edits = _json.loads(edits) if edits.strip() else []
    if isinstance(edits, dict):
        edits = [edits]
    if not edits:
        if str(test or "").strip().lower() not in ("", "auto"):
            return _py_fix_core(test=test, root=root, reload_fn=reload_fn, run_tests=run_tests)  # 試験だけ
        return "使い方: py_fix_batch(edits=[{\"path\": \"...\", \"replacements\": [...], \"line_edits\": [...]}], test=\"auto\")"

    flat_edits = []
    flat_line_edits = []
    errs = []
    for f_idx, entry in enumerate(edits, 1):
        if not isinstance(entry, dict):
            errs.append(f"{f_idx} ファイル目: dict 形式で指定してください")
            continue
        f_path = entry.get("path") or entry.get("file")
        if not f_path:
            errs.append(f"{f_idx} ファイル目: path（または file）が要ります")
            continue
        reps = entry.get("replacements") or []
        les = entry.get("line_edits") or []
        # フラット形式（entry 直下に old/new や start_line/append）も自動正規化して1ターン空振りを防ぐ
        if not reps and not les:
            if ("old" in entry and "new" in entry) or "content" in entry or _pysym.is_symbol_edit(entry):
                reps = [{k: v for k, v in entry.items() if k not in ("path", "file")}]
            elif "start_line" in entry or entry.get("append"):
                les = [{k: v for k, v in entry.items() if k not in ("path", "file")}]
        if not reps and not les:
            errs.append(f"{f_idx} ファイル目 ({f_path}): replacements または line_edits が要ります")
            continue
        for r_item in reps:
            if not isinstance(r_item, dict):
                errs.append(f"{f_idx} ファイル目 ({f_path}): replacements 要素は dict で指定してください")
                continue
            merged = dict(r_item)
            merged.setdefault("file", f_path)
            flat_edits.append(merged)
        for le_item in les:
            if not isinstance(le_item, dict):
                errs.append(f"{f_idx} ファイル目 ({f_path}): line_edits 要素は dict で指定してください")
                continue
            merged_le = dict(le_item)
            merged_le.setdefault("file", f_path)
            flat_line_edits.append(merged_le)
    if errs:
        return "[NG] 1 文字も書いていません\n" + "\n".join(f"- {x}" for x in errs)

    mapped_test = "" if str(test or "").strip().lower() == "auto" else str(test or "")
    return _py_fix_core(
        edits=flat_edits,
        test=mapped_test,
        undo=False,
        root=root,
        reload_fn=reload_fn,
        run_tests=run_tests,
        line_edits=flat_line_edits,
        force_large=force_large,
    )


def _outermost_defs(node):
    """一番外の関数とメソッドを本文の順に返す（関数の中には入らない。if・try・with・クラスの中には入る・2026-12-09）。"""
    import ast as _ast_o
    for ch in _ast_o.iter_child_nodes(node):
        if isinstance(ch, (_ast_o.FunctionDef, _ast_o.AsyncFunctionDef)):
            yield ch
        elif isinstance(ch, (_ast_o.stmt, _ast_o.excepthandler, _ast_o.match_case)):
            yield from _outermost_defs(ch)


_PY_INSPECT_CHARS = 16000        # py_inspect の返事の既定の字数（7500 では途中で切れて読み足しになった・2026-12-11）
_PY_INSPECT_RANGE_CHARS = 30000  # 行の範囲を名指しされたら、ここまでは切らずに返す
_PY_INSPECT_WHOLE_DEF = 30       # 探して当たった関数がこの行数までなら丸ごと返す


def _py_inspect_regex(target: str):
    """「/正規表現/」（後ろに i で大文字小文字を問わない）なら compile して返す。その形でなければ None。"""
    m = re.fullmatch(r"/(.+)/(i?)", target)
    if not m:
        return None
    flags = re.IGNORECASE if m.group(2) else 0
    try:
        return re.compile(m.group(1), flags)
    except re.error:
        return re.compile(re.escape(m.group(1)), flags)


def _py_inspect_split(target: str, root: Path):
    """「ファイル.py:名前」「モジュール.名前」を (名前, (相対パス, ファイル)) に分ける。その形でなければ (target, None)。"""
    m = re.fullmatch(r"(.+?\.(?:py|js|gs)):([A-Za-z_$][\w$.]*)", target)
    if m:
        file_s, name = m.group(1), m.group(2)
    else:
        m = re.fullmatch(r"([A-Za-z_]\w*)\.([A-Za-z_][\w.]*)", target)
        if not m:
            return target, None
        file_s, name = m.group(1) + ".py", m.group(2)
    p = (root / file_s).resolve()
    if root not in p.parents or not p.is_file():
        return target, None
    return name, (p.relative_to(root).as_posix(), p)


def _py_inspect_search(rx, pool, read_lines, parse_py, budget: int):
    """コードを探して、当たりを「どの関数の中か」ごとに前後の行つきで返す（探してから読み直す往復を消す・2026-12-11）。

    pool は [(相対パス, ファイル)]。短い関数は丸ごと出し、budget の字数に入らない当たりは番地だけ並べる。
    返すのは (当たった行の数, 文)。当たった行は「L12>」、前後の行は「L12:」。
    """
    import py_symbols as _pysym

    total, used, blocks, rest = 0, 0, [], []
    for rel, p in pool:
        lines = read_lines(p)[1]
        hits = [i for i, ln in enumerate(lines, 1) if rx.search(ln)]
        if not hits:
            continue
        total += len(hits)
        tree = parse_py(p) if p.suffix.lower() == ".py" else None
        defs = _pysym.all_defs(tree) if tree is not None else []
        groups = {}  # 関数の始まりの行（関数の外は 0）→ (関数, 当たった行)
        for h in hits:
            owner = None
            for d in defs:  # 上から順なので、後で当たるほど内側
                if d.start <= h <= d.end:
                    owner = d
            groups.setdefault(owner.start if owner else 0, (owner, []))[1].append(h)
        for owner, found in groups.values():
            lo, hi = (owner.start, owner.end) if owner else (1, len(lines))
            if owner and hi - lo < _PY_INSPECT_WHOLE_DEF:
                spans = [(lo, hi)]
            else:
                spans = []
                for h in found:
                    s, e = max(lo, h - 2), min(hi, h + 2)
                    if spans and s <= spans[-1][1] + 1:
                        spans[-1] = (spans[-1][0], e)
                    else:
                        spans.append((s, e))
            mark = set(found)
            where = f" — {owner.qual}（L{lo}-L{hi}）" if owner else ""
            block = f"### {rel}{where}\n" + "\n---\n".join(
                "\n".join(f"L{n}{'>' if n in mark else ':'} {lines[n - 1][:200]}" for n in range(s, e + 1))
                for s, e in spans)
            if used + len(block) > budget:
                if blocks:
                    rest.extend(f"{rel}:L{h}" + (f"（{owner.qual}）" if owner else "") for h in found)
                    continue
                block = block[:budget].rsplit("\n", 1)[0] + "\n…（字数の上限。続きは行の範囲で読めます）"
            blocks.append(block)
            used += len(block) + 1
    if rest:
        more = f" ほか {len(rest) - 30} 件" if len(rest) > 30 else ""
        blocks.append("字数に入らなかった当たり: " + "、".join(rest[:30]) + more)
    return total, "\n".join(blocks)


def _py_inspect_core(targets, files=None, include_tests=True, max_lines_per_hit=80, root=None,
                     include_callers=True, max_chars=_PY_INSPECT_CHARS):
    """指定シンボルの定義（行番号付き）・呼び出し元一覧・関連テストを省トークン形式で1回返却する。"""
    import ast as _ast
    import re as _re
    from pathlib import Path as _P

    root = _P(root).resolve() if root is not None else _P(__file__).resolve().parent
    if isinstance(targets, str):
        targets = [targets] if _py_inspect_regex(targets.strip()) else targets.split(",")
    targets = [str(t).strip() for t in (targets or []) if str(t).strip()]
    if not targets:
        return "使い方: py_inspect(targets=[\"関数名\", \"a.py:関数名\", \"a.py:L10-L40\", \"/正規表現/\"])"

    if isinstance(files, str):
        files = [f.strip() for f in files.split(",") if f.strip()]
    max_lines = max(5, int(max_lines_per_hit or 80))
    char_budget = max(0, int(max_chars)) if max_chars is not None else _PY_INSPECT_CHARS
    skip_dirs = {".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache", "build", "dist", ".backups"}

    def _is_test_rel(rel_s: str) -> bool:
        parts_r = rel_s.split("/")
        return parts_r[-1].startswith("test_") or "tests" in parts_r[:-1]

    def _collect_repo_files():
        import os as _os_walk
        src_files = []
        test_files = []
        if files:
            for f_raw in files:
                p = (_P(f_raw) if _P(f_raw).is_absolute() else (root / f_raw)).resolve()
                if p.is_file() and (root in p.parents or p == root):
                    rel = str(p.relative_to(root)).replace("\\", "/")
                    src_files.append((rel, p))
            if include_tests:
                for dirpath, dirnames, filenames in _os_walk.walk(root):
                    dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
                    for fn in sorted(filenames):
                        if fn.startswith("test_") and fn.endswith(".py"):
                            tp = _P(dirpath) / fn
                            rel_t = str(tp.relative_to(root)).replace("\\", "/")
                            if rel_t.count("/") == 0 or rel_t.startswith("tests/"):
                                test_files.append((rel_t, tp))
        else:
            for dirpath, dirnames, filenames in _os_walk.walk(root):
                dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
                for fn in sorted(filenames):
                    low = fn.lower()
                    if not (low.endswith(".py") or low.endswith(".js")):
                        continue
                    p = _P(dirpath) / fn
                    rel = str(p.relative_to(root)).replace("\\", "/")
                    if _is_test_rel(rel):
                        if low.endswith(".py") and (rel.count("/") == 0 or rel.startswith("tests/")):
                            test_files.append((rel, p))
                    else:
                        src_files.append((rel, p))
        return src_files, test_files

    src_files, test_files = _collect_repo_files()
    _global_cache = globals().setdefault("_PY_INSPECT_CACHE", {"text": {}, "ast": {}, "skip_lines": {}})
    _g_text = _global_cache["text"]
    _g_ast = _global_cache["ast"]
    _g_skip = _global_cache.setdefault("skip_lines", {})

    def _file_sig(p: _P):
        try:
            st = p.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _read_lines(p: _P):
        sig = _file_sig(p)
        cached = _g_text.get(p)
        if cached is not None and cached[0] == sig:
            return cached[1], cached[2]
        try:
            txt = p.read_text(encoding="utf-8-sig", errors="replace")
        except Exception:
            txt = ""
        lines = txt.splitlines()
        _g_text[p] = (sig, txt, lines)
        return txt, lines

    def _parse_py(p: _P):
        sig = _file_sig(p)
        cached = _g_ast.get(p)
        if cached is not None and cached[0] == sig:
            return cached[1]
        txt, _ = _read_lines(p)
        try:
            tree = _ast.parse(txt)
        except SyntaxError:
            tree = None
        _g_ast[p] = (sig, tree)
        return tree

    def _skip_literal_lines(p: _P) -> set[int]:
        if p.suffix.lower() != ".py":
            return set()
        sig = _file_sig(p)
        cached = _g_skip.get(p)
        if cached is not None and cached[0] == sig:
            return cached[1]
        tree = _parse_py(p)
        skip_set: set[int] = set()
        if tree is not None:
            for node in _ast.walk(tree):
                if isinstance(node, (_ast.Module, _ast.ClassDef, _ast.FunctionDef, _ast.AsyncFunctionDef)):
                    if node.body and isinstance(node.body[0], _ast.Expr):
                        val = node.body[0].value
                        if isinstance(val, _ast.Constant) and isinstance(val.value, str):
                            s_l = node.body[0].lineno
                            e_l = getattr(node.body[0], "end_lineno", s_l)
                            skip_set.update(range(s_l, e_l + 1))
                elif isinstance(node, _ast.Assign) and isinstance(node.value, _ast.Constant) and isinstance(node.value.value, str):
                    s_l = node.value.lineno
                    e_l = getattr(node.value, "end_lineno", s_l)
                    if e_l - s_l >= 2:
                        skip_set.update(range(s_l, e_l + 1))
        _g_skip[p] = (sig, skip_set)
        return skip_set
    def _find_defs_in_file(rel: str, p: _P, target: str):
        txt, lines = _read_lines(p)
        hits = []
        cls_filter, fn_filter = (target.split(".", 1) if "." in target else (None, target))
        if fn_filter not in txt:
            return hits
        if p.suffix.lower() == ".py":
            tree = _parse_py(p)
            if tree is None:
                return hits
            for node in tree.body:
                if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                    if cls_filter is None and node.name == fn_filter:
                        hits.append((rel, node.lineno, getattr(node, "end_lineno", node.lineno), f"def {node.name}"))
                elif isinstance(node, _ast.ClassDef):
                    if cls_filter is None and node.name == fn_filter:
                        hits.append((rel, node.lineno, getattr(node, "end_lineno", node.lineno), f"class {node.name}"))
                    for child in node.body:
                        if isinstance(child, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                            if (cls_filter == node.name and child.name == fn_filter) or (cls_filter is None and child.name == fn_filter):
                                hits.append((rel, child.lineno, getattr(child, "end_lineno", child.lineno), f"def {node.name}.{child.name}"))
                elif cls_filter is None and isinstance(node, (_ast.Assign, _ast.AnnAssign)):
                    t_nodes = node.targets if isinstance(node, _ast.Assign) else [node.target]
                    for tn in t_nodes:
                        if isinstance(tn, _ast.Name) and tn.id == fn_filter:
                            hits.append((rel, node.lineno, getattr(node, "end_lineno", node.lineno), f"var {fn_filter}"))
                            break
        elif p.suffix.lower() == ".js":
            pat_js = _re.compile(rf"^\s*(?:async\s+)?(?:function\s+{_re.escape(target)}\b|class\s+{_re.escape(target)}\b|(?:var|let|const)\s+{_re.escape(target)}\s*=)")
            for idx, ln in enumerate(lines, 1):
                if pat_js.search(ln):
                    end_l = idx
                    depth = ln.count("{") - ln.count("}")
                    if "{" in ln and depth > 0:
                        for j in range(idx, min(len(lines), idx + 400)):
                            if j > idx:
                                depth += lines[j - 1].count("{") - lines[j - 1].count("}")
                            end_l = j
                            if depth <= 0:
                                break
                    hits.append((rel, idx, end_l, f"js {target}"))
        return hits

    sections = []
    total_chars = 0
    def _extract_kw_snippets(lines_src: list[str], kw: str, s_bound: int, e_bound: int, radius: int = 4) -> list[str]:
        kw_low = kw.lower()
        hits = [n for n in range(s_bound, e_bound + 1) if kw_low in lines_src[n - 1].lower()]
        if not hits:
            return []
        ranges = []
        for h in hits:
            rs, re_l = max(s_bound, h - radius), min(e_bound, h + radius)
            if ranges and rs <= ranges[-1][1] + 1:
                ranges[-1] = (ranges[-1][0], max(ranges[-1][1], re_l))
            else:
                ranges.append((rs, re_l))
        out_snips = []
        for rs, re_l in ranges[:12]:
            out_snips.append("\n".join(f"L{n}: {lines_src[n - 1]}" for n in range(rs, re_l + 1)))
        if len(ranges) > 12:
            out_snips.append(f"... 他 {len(ranges) - 12} ブロック")
        return out_snips

    _range_re = _re.compile(r"^(.+\.[A-Za-z0-9]+):L?(\d+)(?:-L?(\d+))?$")

    def _search_pool():
        # コードを探す先: .py・.js に、組み上げ物でない .gs・.html も足す（files を指定されたらその中だけ）
        more = []
        if not files:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
                for fn in sorted(filenames):
                    if fn.endswith((".gs", ".html")) and fn not in ("combo_server_template.gs", "combo_sidebar_template.html"):
                        more.append(((_P(dirpath) / fn).relative_to(root).as_posix(), _P(dirpath) / fn))
        return src_files + more + test_files

    # 行の範囲は名指しなので、既定の上限では切らずに返す（切ると読み足しになる）
    if char_budget == _PY_INSPECT_CHARS:
        asked = 0
        for t in targets:
            m_a = _range_re.match(t)
            if m_a and m_a.group(3):
                p_a = (root / m_a.group(1)).resolve()
                if root in p_a.parents and p_a.is_file():
                    asked += sum(len(x) + 8 for x in _read_lines(p_a)[1][max(0, int(m_a.group(2)) - 1):int(m_a.group(3))])
        char_budget = max(char_budget, min(_PY_INSPECT_RANGE_CHARS, asked + 2000))
    # 薄い包み（20 行以下）なら、中で呼ぶ同じファイルの関数も 1 段だけ読む所に足す（続き読みの往復を消す・2026-12-09）
    _added = []
    for _t in list(targets):
        if not _re.fullmatch(r"[A-Za-z_]\w*", _t):
            continue
        for _rel, _p in src_files:
            if _p.suffix.lower() != ".py":
                continue
            _tree = _parse_py(_p) if _t in _read_lines(_p)[0] else None
            if _tree is None:
                continue
            _tops = {n.name: n for n in _tree.body if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef))}
            _node = _tops.get(_t)
            if _node is None or (getattr(_node, "end_lineno", _node.lineno) - _node.lineno) > 20:
                continue
            for _c in _ast.walk(_node):
                if isinstance(_c, _ast.Call) and isinstance(_c.func, _ast.Name):
                    _nm = _c.func.id
                    if _nm in _tops and _nm != _t and _nm not in targets and _nm not in _added and len(_added) < 3:
                        _added.append(_nm)
            break
    targets = targets + _added
    n_targets = len(targets)
    for t_idx, target in enumerate(targets):
        left_t = max(1, n_targets - t_idx)
        rem_chars = (char_budget - total_chars) if char_budget > 0 else 10**9
        if char_budget > 0 and rem_chars <= 220 and t_idx > 0:
            sections.append(f"... (max_chars={char_budget} 上限のため残り {left_t} 件を省略: {', '.join(targets[t_idx:])})")
            break
        per_budget = (rem_chars // left_t) if char_budget > 0 else 10**9
        # 行の上限を指定されていなければ、字数の予算が許すだけ出す（長い関数を切ると読み足しになる）
        eff_max_lines = max(max_lines, (per_budget - 400) // 50) if (max_lines == 80 and char_budget > 0 and per_budget >= 4500) else max_lines
        cur_max_lines = max_lines if char_budget == 0 else min(eff_max_lines, max(8 if max_lines >= 8 else max_lines, (per_budget - 400) // 55))
        # 1) 行範囲ターゲット (例: "gas_mcp_server.py:L3900-L3960")
        m_rng = _range_re.match(target)
        if m_rng:
            f_part, s_raw, e_raw = m_rng.group(1), int(m_rng.group(2)), m_rng.group(3)
            p_rng = (_P(f_part) if _P(f_part).is_absolute() else (root / f_part)).resolve()
            if p_rng.is_file() and (root in p_rng.parents or p_rng == root):
                rel_rng = str(p_rng.relative_to(root)).replace("\\", "/")
                _, lines_rng = _read_lines(p_rng)
                s_i = max(1, s_raw)
                e_i = min(len(lines_rng), int(e_raw) if e_raw else min(len(lines_rng), s_i + cur_max_lines - 1))
                if s_i > e_i:
                    sec_out = f"## Target: {target}\n（その行はありません: {rel_rng} は全 {len(lines_rng)} 行）"
                    total_chars += len(sec_out)
                    sections.append(sec_out)
                    continue
                body_rng = [f"L{n}: {lines_rng[n - 1]}" for n in range(s_i, e_i + 1)]
                sec_rng = f"## Range: {rel_rng}:L{s_i}-L{e_i} (全 {len(lines_rng)} 行)\n" + "\n".join(body_rng)
                if char_budget > 0 and len(sec_rng) > rem_chars and len(body_rng) > 5:
                    kept_rng = []
                    acc = len(f"## Range: {rel_rng}:L{s_i}-L{e_i} (全 {len(lines_rng)} 行)\n") + 90
                    last_ln = s_i - 1
                    for idx_b, ln_b in enumerate(body_rng):
                        if acc + len(ln_b) + 1 > rem_chars and kept_rng:
                            break
                        kept_rng.append(ln_b)
                        acc += len(ln_b) + 1
                        last_ln = s_i + idx_b
                    if last_ln < e_i:
                        kept_rng.append(f"... (続きは {rel_rng}:L{last_ln + 1}-L{e_i} で取得)")
                    sec_rng = f"## Range: {rel_rng}:L{s_i}-L{e_i} (全 {len(lines_rng)} 行)\n" + "\n".join(kept_rng)
                total_chars += len(sec_rng)
                sections.append(sec_rng)
                continue
            sec_miss = f"## Target: {target}\n（ファイルがありません: {f_part}）"
            total_chars += len(sec_miss)
            sections.append(sec_miss)
            continue
        # 1b) ファイル名だけ（例 "gas_ws_find.py"）→ 見取り図（クラス・関数と行の範囲。Serena の get_symbols_overview に学んだ・2026-12-10）
        if target.endswith(".py") and "@" not in target:
            p_ol = (_P(target) if _P(target).is_absolute() else (root / target)).resolve()
            if p_ol.is_file() and (root in p_ol.parents or p_ol == root):
                import py_symbols as _pysym
                rel_ol = str(p_ol.relative_to(root)).replace("\\", "/")
                sec_ol = _pysym.outline(_read_lines(p_ol)[0], rel_ol,
                                        max_chars=max(600, per_budget) if char_budget > 0 else 10**9)
                total_chars += len(sec_ol)
                sections.append(sec_ol)
                continue
        # 1c) "/正規表現/" → コード全部を探す（Grep してから読み直す、を 1 回に・2026-12-11）
        rx_t = _py_inspect_regex(target)
        if rx_t is not None:
            n_rx, found_rx = _py_inspect_search(rx_t, _search_pool(), _read_lines, _parse_py, max(600, per_budget))
            sec_rx = f"## 検索: {target}（{n_rx} 件）\n{found_rx}".rstrip()
            total_chars += len(sec_rx)
            sections.append(sec_rx)
            continue
        # 2) キーワード抽出ターゲット (例: "_py_fix_core@reload" / "gas_mcp_server.py@publish_check")
        if "@" in target:
            sym_part, kw_part = target.split("@", 1)
            sym_part, kw_part = sym_part.strip(), kw_part.strip()
            if sym_part and kw_part:
                p_kw = (_P(sym_part) if _P(sym_part).is_absolute() else (root / sym_part)).resolve()
                kw_blocks = []
                if p_kw.is_file() and (root in p_kw.parents or p_kw == root):
                    rel_kw = str(p_kw.relative_to(root)).replace("\\", "/")
                    _, lines_kw = _read_lines(p_kw)
                    snips = _extract_kw_snippets(lines_kw, kw_part, 1, len(lines_kw))
                    if snips:
                        kw_blocks.append(f"### {rel_kw} (@{kw_part})\n" + "\n---\n".join(snips))
                else:
                    search_pool = list(src_files) + (list(test_files) if sym_part.startswith("test_") else [])
                    for rel, p in search_pool:
                        for d_rel, s_l, e_l, kind in _find_defs_in_file(rel, p, sym_part):
                            _, lines_kw = _read_lines(p)
                            snips = _extract_kw_snippets(lines_kw, kw_part, s_l, e_l)
                            if snips:
                                kw_blocks.append(f"### {d_rel}:L{s_l}-L{e_l} ({kind} @{kw_part})\n" + "\n---\n".join(snips))
                    if not kw_blocks and not sym_part.startswith("test_"):
                        for rel, p in test_files:
                            for d_rel, s_l, e_l, kind in _find_defs_in_file(rel, p, sym_part):
                                _, lines_kw = _read_lines(p)
                                snips = _extract_kw_snippets(lines_kw, kw_part, s_l, e_l)
                                if snips:
                                    kw_blocks.append(f"### {d_rel}:L{s_l}-L{e_l} ({kind} @{kw_part})\n" + "\n---\n".join(snips))
                sec_kw = f"## Target: {target}\n" + ("\n\n".join(kw_blocks) if kw_blocks else f"（'{kw_part}' に一致する行なし）")
                total_chars += len(sec_kw)
                sections.append(sec_kw)
                continue
        m_named = _re.fullmatch(r"(.+?\.(?:py|js|gs)):[A-Za-z_$][\w$.]*", target)
        if m_named and not (root / m_named.group(1)).is_file():
            sec_nf = f"## Target: {target}\n（ファイルがありません: {m_named.group(1)}）"
            total_chars += len(sec_nf)
            sections.append(sec_nf)
            continue
        sym, only_file = _py_inspect_split(target, root)
        tok_pat = _re.compile(rf"\b{_re.escape(sym.split('.')[-1])}\b")
        def_blocks = []
        def_ranges = []
        if only_file:
            def_search_files = [only_file]
        else:
            def_search_files = list(test_files) + list(src_files) if sym.startswith("test_") else list(src_files)
        for rel, p in def_search_files:
            for d_rel, s_l, e_l, kind in _find_defs_in_file(rel, p, sym):
                _, lines = _read_lines(p)
                def_ranges.append((d_rel, s_l, e_l))
                total_l = e_l - s_l + 1
                shown_end = min(e_l, s_l + cur_max_lines - 1)
                if max_lines == 80 and e_l - shown_end <= 8:
                    shown_end = e_l  # 残りが数行なら出し切る（その数行のために読み足させない）
                body = [f"L{n}: {lines[n - 1]}" for n in range(s_l, shown_end + 1)]
                if shown_end < e_l:
                    body.append(f"... (続きは L{shown_end + 1}〜L{e_l} / 全 {total_l} 行 / {d_rel}:L{shown_end + 1}-L{e_l})")
                    if p.suffix.lower() == ".py":
                        nested = []
                        for n_ln in range(shown_end + 1, e_l + 1):
                            m_nest = _re.match(r"^\s+(?:async\s+)?(def|class)\s+([A-Za-z_]\w*)", lines[n_ln - 1])
                            if m_nest:
                                nested.append(f"L{n_ln} {m_nest.group(1)} {m_nest.group(2)}")
                        if nested:
                            body.append("内部定義: " + ", ".join(nested[:12]) + (f" 他{len(nested) - 12}件" if len(nested) > 12 else ""))
                imp_hdr = ""
                if p.suffix.lower() == ".py":
                    imps = [ln.strip() for ln in lines[:50] if ln.startswith(("import ", "from "))][:8]
                    if imps:
                        imp_hdr = "[imports: " + "; ".join(imps) + "]\n"
                def_blocks.append(f"### {d_rel}:L{s_l}-L{e_l} ({kind})\n{imp_hdr}" + "\n".join(body))
        if not def_blocks and not only_file and not sym.startswith("test_"):
            for rel, p in test_files:
                for d_rel, s_l, e_l, kind in _find_defs_in_file(rel, p, sym):
                    _, lines = _read_lines(p)
                    def_ranges.append((d_rel, s_l, e_l))
                    total_l = e_l - s_l + 1
                    shown_end = min(e_l, s_l + cur_max_lines - 1)
                    if max_lines == 80 and e_l - shown_end <= 8:
                        shown_end = e_l
                    body = [f"L{n}: {lines[n - 1]}" for n in range(s_l, shown_end + 1)]
                    if shown_end < e_l:
                        body.append(f"... (続きは L{shown_end + 1}〜L{e_l} / 全 {total_l} 行 / {d_rel}:L{shown_end + 1}-L{e_l})")
                    def_blocks.append(f"### {d_rel}:L{s_l}-L{e_l} ({kind})\n" + "\n".join(body))

        if not def_blocks:
            # 定義の無い語は、そのまま本文を探して返す（「定義なし」だけ返すと Grep で探し直しになる）
            pool_f = [only_file] if only_file else _search_pool()
            n_f, found_f = _py_inspect_search(_re.compile(_re.escape(sym), _re.IGNORECASE), pool_f,
                                              _read_lines, _parse_py, max(600, per_budget))
            if not n_f and _re.search(r"[|*+?\[\]()^$\\]", sym):
                n_f, found_f = _py_inspect_search(_py_inspect_regex(f"/{sym}/"), pool_f,
                                                  _read_lines, _parse_py, max(600, per_budget))
            sec_f = f"## Target: {target}\n（定義なし。本文を探しました: {n_f} 件）\n{found_f}".rstrip()
            total_chars += len(sec_f)
            sections.append(sec_f)
            continue

        callers_total = 0
        caller_lines = []
        if include_callers:
            by_file_callers: dict[str, list[tuple[int, str]]] = {}
            t_short = sym.split(".")[-1]
            for rel, p in src_files:
                txt_c, lines = _read_lines(p)
                if t_short not in txt_c:
                    continue
                rel_ranges = [(s_r, e_r) for r_r, s_r, e_r in def_ranges if r_r == rel]
                skip_lit = _skip_literal_lines(p)
                for idx, ln in enumerate(lines, 1):
                    if idx in skip_lit or any(s_r <= idx <= e_r for s_r, e_r in rel_ranges):
                        continue
                    stripped = ln.lstrip()
                    if stripped.startswith("#") or stripped.startswith("//"):
                        continue
                    if tok_pat.search(ln):
                        callers_total += 1
                        by_file_callers.setdefault(rel, []).append((idx, stripped))
            caller_cap = 16 if per_budget > 2000 else 6
            shown_c = 0
            for rel, items in by_file_callers.items():
                if shown_c >= caller_cap:
                    break
                if len(items) <= 2:
                    for idx_i, cd_i in items[:max(1, caller_cap - shown_c)]:
                        caller_lines.append(f"- {rel}:L{idx_i}: {cd_i[:90]}")
                        shown_c += 1
                else:
                    take = max(1, min(len(items), caller_cap - shown_c, 6))
                    parts_c = " | ".join(f"L{idx_i}: {cd_i[:65]}" for idx_i, cd_i in items[:take])
                    more_c = f" (+{len(items) - take})" if len(items) > take else ""
                    caller_lines.append(f"- {rel} ({len(items)}件): {parts_c}{more_c}")
                    shown_c += take
            if callers_total > shown_c:
                caller_lines.append(f"... 他 {callers_total - shown_c} 件")

        tests_total = 0
        test_lines = []
        if include_tests:
            for rel, tp in test_files:
                txt_t, lines = _read_lines(tp)
                if sym.split(".")[-1] not in txt_t:
                    continue
                hit_linenos = [idx for idx, ln in enumerate(lines, 1) if tok_pat.search(ln)]
                if not hit_linenos:
                    continue
                tree_t = _parse_py(tp)
                matched_funcs = []
                used_lines = set()
                if tree_t is not None:
                    for node in _ast.walk(tree_t):
                        if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                            s_fn = node.lineno
                            e_fn = getattr(node, "end_lineno", s_fn)
                            in_fn = [n for n in hit_linenos if s_fn <= n <= e_fn]
                            if in_fn:
                                used_lines.update(in_fn)
                                matched_funcs.append((s_fn, node.name, in_fn[:3]))
                matched_funcs.sort(key=lambda x: x[0])
                if matched_funcs:
                    tests_total += len(matched_funcs)
                    if len(matched_funcs) == 1:
                        s_fn, fn_name, refs = matched_funcs[0]
                        ref_s = ", ".join(f"L{n}" for n in refs)
                        test_lines.append(f"- {rel}:L{s_fn} {fn_name} (参照: {ref_s})")
                    else:
                        fn_items = ", ".join(f"L{s_fn} {fn_name}" for s_fn, fn_name, _ in matched_funcs[:8])
                        more_t = f" 他{len(matched_funcs) - 8}件" if len(matched_funcs) > 8 else ""
                        test_lines.append(f"- {rel} ({len(matched_funcs)}件): {fn_items}{more_t}")
                else:
                    leftover = [n for n in hit_linenos if n not in used_lines]
                    if leftover:
                        tests_total += 1
                        ref_s = ", ".join(f"L{n}" for n in leftover[:5])
                        test_lines.append(f"- {rel} (モジュール参照: {ref_s})")
            if not test_lines:
                # 直の試験が無いときは、呼び元の関数を試している試験を出す（2026-12-09）
                t_short_v = sym.split(".")[-1]
                via = []
                for _rel_v, p in src_files:
                    if p.suffix.lower() != ".py":
                        continue
                    txt_c, lines_c = _read_lines(p)
                    if t_short_v not in txt_c:
                        continue
                    tree_c = _parse_py(p)
                    if tree_c is None:
                        continue
                    # コメント・文字列の中の名前は呼び出しではないので外す（呼び元の一覧と同じ見方）
                    skip_v = _skip_literal_lines(p)
                    hits_c = [i for i, ln in enumerate(lines_c, 1)
                              if i not in skip_v and not ln.lstrip().startswith("#") and tok_pat.search(ln)]
                    # 呼び元は一番外の関数（クラスの中ならメソッド・if や try の中の関数も）で数える。入れ子の小さな関数の名前は試験に出てこない
                    for node in _outermost_defs(tree_c):
                        e_v = getattr(node, "end_lineno", node.lineno)
                        if node.name != t_short_v and node.name not in via and any(node.lineno <= n <= e_v for n in hits_c):
                            via.append(node.name)
                by_file_v = {}  # 試験ファイル → ({行: 試験の名前}, 当たった呼び元)。同じファイルでも呼び元ごとの試験を全部数える
                for cname in via[:8]:
                    pat_c = _re.compile(rf"\b{_re.escape(cname)}\b")
                    for rel, tp in test_files:
                        txt_t, lines_t = _read_lines(tp)
                        if cname not in txt_t:
                            continue
                        tree_t = _parse_py(tp)
                        if tree_t is None:
                            continue
                        fns = [(node.lineno, node.name) for node in _ast.walk(tree_t)
                               if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef))
                               and node.name.startswith("test_")
                               and any(pat_c.search(lines_t[n - 1])
                                       for n in range(node.lineno, getattr(node, "end_lineno", node.lineno) + 1))]
                        if fns:
                            fn_map, names_v = by_file_v.setdefault(rel, ({}, []))
                            fn_map.update(fns)
                            names_v.append(cname)
                for rel, (fn_map, names_v) in by_file_v.items():
                    fns = sorted(fn_map.items())
                    tests_total += len(fns)
                    items_v = ", ".join(f"L{s} {nm}" for s, nm in fns[:5])
                    more_v = f" 他{len(fns) - 5}件" if len(fns) > 5 else ""
                    test_lines.append(f"- {rel}（呼び元 {'・'.join(names_v[:3])} 経由・{len(fns)}件）: {items_v}{more_v}")

        blk = [f"## Target: {target}"]
        blk.append("#### 1. 定義箇所")
        blk.append("\n\n".join(def_blocks) if def_blocks else "（定義なし）")
        if include_callers:
            blk.append(f"#### 2. 呼び出し元・参照箇所（{callers_total} 件）")
            blk.extend(caller_lines if caller_lines else ["（参照なし）"])
        if include_tests:
            blk.append(f"#### 3. 関連テスト（{tests_total} 件）")
            blk.extend(test_lines[:15] if test_lines else ["（関連テストなし）"])
            if len(test_lines) > 15:
                blk.append(f"... 他 {len(test_lines) - 15} ファイル")
        sec_txt = "\n".join(blk)
        if char_budget > 0 and len(sec_txt) > rem_chars and len(def_blocks) > 0:
            # 単一巨大ターゲット等で予算超過時は、定義箇所を詰めてファイル退避を防止する
            lines_sec = sec_txt.splitlines()
            kept_sec = []
            acc = 80
            for ln_s in lines_sec:
                if acc + len(ln_s) + 1 > rem_chars and len(kept_sec) > 5:
                    kept_sec.append(f"... (max_chars={char_budget} 上限により以降省略。続きは行範囲 target で取得)")
                    break
                kept_sec.append(ln_s)
                acc += len(ln_s) + 1
            sec_txt = "\n".join(kept_sec)
        # 調査の持ち越し: 同じ作業の中で同じ中身を返していたら、本文を送り直さない（ファイルが変われば中身が変わるので自然に無効化）
        _st_ai = globals().get("_AI_TURN_STATE") or {}
        _sess_key = _st_ai.get("start_ts") if (_time_now() - _st_ai.get("last_ts", 0)) <= 600 else None
        _seen = globals().setdefault("_PY_INSPECT_SEEN", {})
        if _seen.get("_sess") != _sess_key:
            _seen.clear()
            _seen["_sess"] = _sess_key
        _h_sec = hash(sec_txt)
        if _sess_key is not None and _h_sec in _seen:
            sec_txt = f"## Target: {target}\n（前に返した内容から変わっていません。前の返事をそのまま使ってください）"
        else:
            _seen[_h_sec] = True
        total_chars += len(sec_txt)
        sections.append(sec_txt)
    return "\n\n".join(sections) + "\n" + _track_ai_turn("inspect")

def _py_fix_review_note(res: str, root: Path | None = None) -> str:
    """直した関数と、その呼び元の行を挙げる。公開の前に AI が「この直しで呼び元が困らないか」を見直す材料（2026-12-10）。

    呼び元は ast で引く（同じ名前の別物や文字列の中の名前と分け、どの関数の中かも添える。中身は py_symbols.review_note）。
    """
    import py_symbols as _pysym
    return _pysym.review_note(res, root or Path(__file__).resolve().parent)


def _py_fix_test_for(test: str, publish: str, no_edits: bool = False) -> str:
    """公開するときは全部の試験を回すので、おまかせの当たる試験は二度手間として飛ばす（2026-12-11）。
    直す物なしの公開だけの呼び出しなら、名指しの試験も同じ理由で飛ばす（2026-12-24）。"""
    if (publish or "").strip() and (no_edits or str(test or "").strip().lower() in ("", "auto")):
        return "none"
    return test


def _py_fix_run_script(run, timeout: int = 110) -> tuple[bool, str]:
    """直した後の試し撃ち（py_fix の run）。1 行に 1 つ「[名前=値 …] 台本.py 引数…」を順に走らせ、(全部通ったか, 出力) を返す。
    台本の道はフルパスか、道具のフォルダ・その親から。走らせる場所は台本のフォルダ。落ちたら続きは撃たない（2026-12-25）。"""
    import subprocess
    import time as _tm
    root = Path(__file__).resolve().parent
    out = []
    for line in [x.strip() for x in str(run).splitlines() if x.strip()]:
        try:
            words = [w[1:-1] if len(w) > 1 and w[0] == w[-1] and w[0] in "\"'" else w for w in shlex.split(line, posix=False)]
        except ValueError as e:
            return False, "\n".join(out + [f"[NG] 試し撃ちの書き方が違います（{e}）: {line}"])
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        while words and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0]):
            k, v = words.pop(0).split("=", 1)
            env[k] = v
        if words and words[0] in ("py", "python"):
            words.pop(0)
        script = next((p for p in (root / words[0], root.parent / words[0]) if p.is_file()), None) if words else None
        if script is None or script.suffix.lower() != ".py":
            return False, "\n".join(out + [f"[NG] 試し撃ちの台本が見つかりません（.py だけ）: {line}"])
        t0 = _tm.time()
        p = subprocess.Popen([sys.executable, str(script), *words[1:]], cwd=str(script.parent), env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            raw, late = p.communicate(timeout=timeout)[0], ""
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)] if os.name == "nt" else ["kill", "-9", str(p.pid)],
                           capture_output=True)
            raw, late = p.communicate()[0], f"・{timeout} 秒で終わらないので止めた"
        text = (raw or b"").decode("utf-8", "replace").replace("\r\n", "\n").strip()
        ok = p.returncode == 0 and not late
        out.append(f"[{'OK' if ok else 'NG'}] 試し撃ち {script.name} {' '.join(words[1:])}（{_tm.time() - t0:.1f} 秒{late}）\n"
                   + ("…（前略）\n" + text[-4000:] if len(text) > 4000 else text))
        if not ok:
            return False, "\n".join(out)
    return True, "\n".join(out)


def _py_fix_then_publish(res: str, publish: str, run: str = "") -> str:
    """直しが通ったら、全部の試験を通してから commit し、push は裏で送る（落ちたら push しない。2026-12-10 速さより質）。
    直した関数の呼び元を [見直し] に付ける。"""
    msg = (publish or "").replace('"', "").replace("'", "").strip()
    if (msg or run) and res.startswith("使い方:"):
        res = ""  # edits なしの公開・試し撃ちだけの呼び出しでは使い方を出さない（2026-12-10）
    quiet = not res or res.startswith("使い方:") or res.rsplit("\n", 1)[-1].startswith("（試験だけ")
    if not msg and not run and quiet:
        return res  # 何も直していないので [見直し]・「直しました」は付けない（2026-12-24）
    if "[NG]" in res:
        return res + ("\n[push せず] 直しか試験が通っていないので止めました。" if msg else "")
    review = "" if quiet and not msg else _py_fix_review_note(res)
    if run:
        ok, shot = _py_fix_run_script(run)
        review += "\n" + shot
        if not ok:
            return (res + review).lstrip("\n") + "\n[結果] 試し撃ちが通っていません（push はしていません）。"
    if not msg:
        if quiet:
            return (res + review).lstrip("\n")
        return (res + review + "\n[結果] 直しました（push はしていません）。"
                "見直してよければ gas('publish \"題\" --full') で、全部の試験を通してから push します。")
    # 題は引用符で 1 つの引数にして渡す（改行を空白に潰さない。2 行目からは本文になり、Co-Authored-By などが題に混ざらない・2026-12-10）
    # push は裏で送る（全部の試験と commit が済んだら返事を返す。失敗は次の py の道具の返事に [注] で出る・2026-12-11）
    out = _gas_dispatch(f'publish --full --bg "{msg}"')
    pushed = "push 完了" in out
    if not pushed and "commit 済み" not in out:
        return res + review + "\n" + out + "\n[push せず] 全部の試験か公開の検査が通っていないので止めました（直しは書いたまま）。"
    m = re.search(r"@ ([0-9a-f]{7,40})\b", out)
    sha = f"（{m.group(1)[:7]}）" if m else ""
    ci = ("CI は裏で見張っています（前で待たずに報告する。落ちたら次の py の道具の返事に [注] が出る）。"
          if m and _start_ci_watch(m.group(1)) else "")
    done = "push しました" if pushed else "commit し、push は裏で送っています"
    return (res + review + "\n" + out).lstrip("\n") + f"\n[結果] 「{msg.splitlines()[0].strip()}」を直して、全部の試験を通して {done}{sha}。{ci}"


@mcp.tool(**_ALWAYS_LOAD)
@safe_tool
def py_fix_batch(edits: list | str = "", test: str = "auto", force_large: bool = False, publish: str = "",
                 run: str = "") -> str:
    """複数ファイル修正を1トランザクション・1リロード・1テストで一括適用。
    edits=[{"path": "a.py", "replacements": [{"old": "...", "new": "..."}], "line_edits": [{"start_line": 10, "end_line": 12, "expect_first": "...", "new_text": "..."}]}]
    replacements は名前でも指せる（.py）: {"symbol": "Cls.meth", "body": "def meth(...): ..."}＝def を丸ごと差し替え（飾りと字下げは道具が合わせる）/
    {"after": "名前", "body": "..."}・{"before": ...}＝後ろ・前に足す / {"symbol": "名前", "delete": true}＝消す / {"old", "new", "count": 3}＝3 か所とも。
    新しいファイルは edits に {"path": "x.py", "content": "全文"} で作る。
    数行の直しは old/new、関数の大半を書き直すなら symbol。引数を変えたら呼び元も同じ回で直すか既定値を付ける（合わない呼び元があれば書かずに場所を返す）。
    返事の [見直し] に直した関数の呼び元が出る。publish="コミットの題" で、全部の試験が通れば commit して push は裏で送る（落ちたら push しない）。
    呼び元や振る舞いに関わる直しは publish を付けずに撃ち、見直してから gas('publish "題" --full')。"""
    root = Path(__file__).resolve().parent
    res = _py_fix_batch_core(
        edits=edits,
        test=_py_fix_test_for(test, publish, _py_fix_no_edits(edits)),
        force_large=force_large,
        root=root,
        reload_fn=reload_tools,
        run_tests=_py_fix_run_tests,
    )
    return _py_fix_then_publish(res, publish, run)


@mcp.tool(**_ALWAYS_LOAD)
@safe_tool
def py_inspect(targets: list[str] | str, files: list[str] | str | None = None,
               include_tests: bool = True, max_lines_per_hit: int = 80,
               include_callers: bool = True, max_chars: int = _PY_INSPECT_CHARS) -> str:
    """読むのも探すのも 1 回で。targets に並べてまとめて渡す:
    "関数名" "ファイル.py:関数名" "ファイル.py:L10-L40" "ファイル.py"（見取り図） "関数名@語"
    "/正規表現/"（コード全部を探し、どの関数の中かと前後の行を付ける。定義の無い語もそのまま探すので Grep に分けなくてよい）。
    直す前に、直す関数の呼び元と試験まで読んでから直し方を決める。"""
    return _py_inspect_core(
        targets=targets,
        files=files,
        include_tests=include_tests,
        max_lines_per_hit=max_lines_per_hit,
        root=Path(__file__).resolve().parent,
        include_callers=include_callers,
        max_chars=max_chars,
    )


@mcp.tool(**_ALWAYS_LOAD)
@safe_tool
def py_fix(edits: list | str = "", test: str = "", undo: bool = False,
           line_edits: list | str | None = None, force_large: bool = False, publish: str = "", run: str = "") -> str:
    """道具のファイルを修正し、構文検査・再読込・関連試験を一括実行（ユーザー依頼時のみ使用）。
    edits=[{"file": "...", "old": "...", "new": "..."}] / line_edits=[{"file": "...", "start_line": 10, "end_line": 12, "expect_first": "...", "new_text": "..."}]（±5行ズレ自動補正）。
    edits の 1 本は名前でも指せる（.py）: {"file", "symbol": "Cls.meth", "body": "def ..."}＝丸ごと差し替え / "after"・"before": 名前＝足す / "delete": true＝消す。old/new に "count": N で N か所とも。
    新しいファイルは {"file": "x.py", "content": "全文"} で作る。
    40行超の巨大置換は自動停止(force_large=Trueで解除)。test: ""=関連のみ（publish 付きは全件を回すので省略） / "all"=全件 / "none"=省略 / "-k 語"=pytest引数。undo=Trueで直前を戻す。
    試験だけ回すなら edits を省いて test="all" 等だけで撃つ（何も書かない）。
    run="[名前=値] 台本.py 引数"（1 行に 1 つ）は直し・試験の後に続けて走らせて出力まで返す（落ちたら push しない）。
    書かずに返ったら、外れた物だけ {"redo": 番号, …} で送り直す。足りない import は道具が足す。
    返事の [見直し] に直した関数の呼び元が出る。publish="コミットの題" で、全部の試験が通れば commit して push は裏で送る（落ちたら push しない）。"""
    res = _py_fix_core(edits, test=_py_fix_test_for(test, publish, _py_fix_no_edits(edits, line_edits)), undo=undo,
                       root=Path(__file__).resolve().parent,
                       reload_fn=reload_tools, run_tests=_py_fix_run_tests,
                       line_edits=line_edits, force_large=force_large)
    if undo:
        if "[NG]" in res:
            return res
        return res + "\n[結果] 直前の直しを戻しました（push はしていません）。"
    return _py_fix_then_publish(res, publish, run)


_PYTEST_STANDBY_SCRIPT = (
    "import json, sys\n"
    "sys.stdout.reconfigure(encoding='utf-8', errors='replace')\n"
    "sys.stderr.reconfigure(encoding='utf-8', errors='replace')\n"
    "import pytest\n"
    "for _m in ('mcp', 'pydantic', 'httpx', 'urllib3'):\n"
    "    try:\n"
    "        __import__(_m)\n"
    "    except Exception:\n"
    "        pass\n"
    "sys.stdout.write('__STANDBY_READY__\\n')\n"
    "sys.stdout.flush()\n"
    "line = sys.stdin.readline()\n"
    "if not line:\n"
    "    sys.exit(0)\n"
    "rc = int(pytest.main(json.loads(line)))\n"
    "sys.stdout.flush()\n"
    "sys.stderr.flush()\n"
    "sys.exit(rc)\n"
)


def _pytest_standby_state():
    import atexit as _atexit
    import threading as _th
    st = globals().get("_PYTEST_STANDBY_STATE")
    if st is None:
        st = {"lock": _th.Lock(), "proc": None, "ready": False, "spawning": False, "atexit_reg": False}
        globals()["_PYTEST_STANDBY_STATE"] = st
    if not st.get("atexit_reg"):
        st["atexit_reg"] = True
        _atexit.register(_pytest_standby_close)
    return st


def _pytest_standby_close():
    st = globals().get("_PYTEST_STANDBY_STATE")
    if not st:
        return
    with st["lock"]:
        proc = st.get("proc")
        st["proc"] = None
        st["ready"] = False
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass


def _pytest_standby_prewarm():
    """アプリコード未ロードの1回使い切り pytest 子プロセスを裏で1本先読み起動しておく。"""
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("GAS_MCP_NO_PYTEST_STANDBY", "").strip() == "1":
        return
    import subprocess as _sp
    import threading as _th

    st = _pytest_standby_state()
    with st["lock"]:
        cur = st.get("proc")
        if (cur is not None and cur.poll() is None) or st.get("spawning"):
            return
        st["spawning"] = True

    def _boot():
        proc = None
        try:
            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
            proc = _sp.Popen(
                [sys.executable, "-u", "-c", _PYTEST_STANDBY_SCRIPT],
                cwd=str(Path(__file__).resolve().parent),
                stdin=_sp.PIPE,
                stdout=_sp.PIPE,
                stderr=_sp.PIPE,
                env=env,
                creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0),
            )
            ready_line = proc.stdout.readline()
            ok = bool(ready_line and b"__STANDBY_READY__" in ready_line and proc.poll() is None)
            with st["lock"]:
                if ok and st.get("proc") is None:
                    st["proc"] = proc
                    st["ready"] = True
                    proc = None
        except Exception:
            pass
        finally:
            with st["lock"]:
                st["spawning"] = False
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass

    _th.Thread(target=_boot, name="pytest-standby-boot", daemon=True).start()


def _pytest_standby_run(pytest_args: list[str], label: str, timeout: int = 900) -> str | None:
    """準備済みの1回使い切りスタンバイワーカーがあれば即実行し、結果を返す（未準備なら None）。"""
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("GAS_MCP_NO_PYTEST_STANDBY", "").strip() == "1":
        return None
    import json as _json
    import subprocess as _sp
    import time as _tm

    st = _pytest_standby_state()
    proc = None
    with st["lock"]:
        if st.get("ready") and st.get("proc") is not None and st["proc"].poll() is None:
            proc = st["proc"]
            st["proc"] = None
            st["ready"] = False
    _pytest_standby_prewarm()
    if proc is None:
        return None

    t0 = _tm.perf_counter()
    try:
        payload = (_json.dumps(pytest_args, ensure_ascii=False) + "\n").encode("utf-8")
        stdout_b, stderr_b = proc.communicate(input=payload, timeout=timeout)
    except _sp.TimeoutExpired:
        try:
            proc.kill()
            proc.communicate(timeout=3)
        except Exception:
            pass
        return f"[NG] {label}が {timeout} 秒で終わらなかったので止めました。"
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
        return None
    sec = _tm.perf_counter() - t0
    out = ((stdout_b or b"") + (stderr_b or b"")).decode("utf-8", "replace").replace("\r\n", "\n")
    return _format_repo_check_result(proc.returncode or 0, out, sec, label)


def _py_fix_run_tests(args, label="試験"):
    heavy_suites = {
        "test_gas_offline.py",
        "test_gas_ws_combo.py",
        "test_gas_turbo.py",
        "test_gas_ws_ask.py",
        "test_gas_ws_parity.py",
    }
    args_l = list(args)
    explicit_workers = any(
        a == "-n" or (a.startswith("-n") and not a.startswith("--")) or a.startswith("--maxprocesses")
        for a in args_l
    )
    file_targets = [Path(a).name for a in args_l if not a.startswith("-") and a.endswith(".py")]
    has_k_filter = "-k" in args_l
    use_single_proc = (
        not explicit_workers
        and bool(args_l)
        and (
            has_k_filter
            or (0 < len(file_targets) <= 3 and not any(fn in heavy_suites for fn in file_targets))
        )
    )
    if use_single_proc:
        pytest_args = ["-o", "addopts=", "-p", "no:xdist", "-p", "no:cacheprovider", "-q", "--no-header", "--tb=short"] + args_l
        warm_res = _pytest_standby_run(pytest_args, label)
        if warm_res is not None:
            return warm_res
        cmd = [sys.executable, "-m", "pytest"] + pytest_args
    else:
        cmd = [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider", "--tb=short"] + _pytest_worker_args(args_l) + args_l
    return _run_repo_check(cmd, label)


@mcp.tool()
@safe_tool
def py_outline(file_path: str) -> str:
    """Pythonファイル内の関数・クラスメソッド一覧（行範囲・文字数・種別）をAST高速解析で抽出します。

    Args:
        file_path: 対象のPythonファイルパス (例: "gas_client.py")
    """
    items = GasClient.py_outline(file_path)
    lines = [
        f"=== 🐍 Python 関数一覧 (py_outline): [{file_path}] (計 {len(items)} 個) ===",
        "| 行範囲 | 種別 | 名前 | 行数 | 文字数 |",
        "| --- | --- | --- | --- | --- |"
    ]
    for it in items:
        kind = "メソッド" if it["is_method"] else "関数"
        lines.append(f"| L{it['start_line']}-L{it['end_line']} | {kind} | {it['name']} | {it['lines_count']}行 | {it['chars_count']}文字 |")
    return "\n".join(lines)

@mcp.tool()
@safe_tool
def py_get_function(file_path: str, func_spec: str) -> str:
    """Pythonファイルから指定された関数・メソッドの定義（デコレータ含む）をAST高速特定で抽出します。

    Args:
        file_path: 対象のPythonファイルパス (例: "gas_client.py")
        func_spec: 関数名またはクラス.メソッド名 (例: "reload_tools", "GasClient.gas_dock")
    """
    res = GasClient.py_get_function(file_path, func_spec)
    return res.get("markdown_report", res.get("source", ""))

@mcp.tool()
@safe_tool
def py_patch_function(
    file_path: str,
    func_spec: str,
    target: str = "",
    replacement: str = "",
    new_code: str = "",
    replace_all: bool = False
) -> str:
    """Pythonファイル内の指定関数スコープ限定でコード置換を行います。置換後に自動で構文検査（compile）を行い、構文エラー時は自動ロールバックします。

    Args:
        file_path: 対象のPythonファイルパス (例: "gas_client.py")
        func_spec: 関数名またはクラス.メソッド名 (例: "reload_tools", "GasClient.gas_dock")
        target: 置換前の文字列 (部分一致)
        replacement: 置換後の文字列
        new_code: 関数定義丸ごと差し替える場合の全コード (省略可)
        replace_all: 関数内で一致する全箇所を置換するか (既定: False で1箇所目のみ)
    """
    res = GasClient.py_patch_function(
        file_path, func_spec,
        target=target,
        replacement=replacement,
        new_code=new_code,
        replace_all=replace_all
    )
    return res.get("markdown_report", "")

# ===== Workspace マネージャー（スプレッドシートと文書を会話で作る・直す）。くわしくは WORKSPACE.md =====
_ws = None

def get_ws():
    return _get_ws()


def _get_ws():
    global _ws
    if _ws is None:
        if os.environ.get("WS_SANDBOX") == "1":
            import gas_ws_ai
            _ws = gas_ws_ai.make_sandbox_ws(client=get_client())
        else:
            try:
                import gas_ws_browser
                gas_ws_browser.start_mcp_sync_server()
            except Exception:
                pass
            import gas_workspace
            _ws = gas_workspace.WorkspaceManager(client=get_client())
    return _ws

def _ws_run(fn, **kw):
    """WorkspaceError（利用者向けの日本語）はそのまま返し、想定外だけ [ERROR] にする"""
    import gas_workspace
    try:
        return fn(**kw)
    except gas_workspace.WorkspaceError as e:
        return str(e)

@mcp.tool()
@safe_tool
def ws_look(target: str = "", sheet: str = "", range: str = "", image: bool = False, ask: str = "", trace: str = "") -> str:
    """シート・文書の中身（値・式・入力規則・条件付き書式・固定・フィルタ・グラフ）とブック全体の健診（気づき）を返す。
    読むだけの問いは range="A1:Z60" で 1 回読んで根拠番地付きで回答。target=URL・ID・名前・"browser"・"recent"・空、sheet=読むシート名。
    撃った後の確かめはこれで値として読む。trace="予算!I5" で式の木を深さ3取得（相手不変）。image=True は視覚確認時のみ。"""
    return _ws_run(get_ws().look, target=target, sheet=sheet, range=range, image=image, ask=ask, trace=trace)

@mcp.tool()
@safe_tool
def ws_find(ask: str = "", kind: str = "") -> str:
    """棚の札（名前・引数・例）を検索（通信なし）。ask="頼み/語"・"分類:入力"・"棚:名前"・空(一覧)。kind=sheet|doc。"""
    return _ws_run(get_ws().find, ask=ask, kind=kind)

@mcp.tool()
@safe_tool
def ws_do(ask: str = "", ops: str = "", target: str = "", ok: bool = False, sheet: str = "", dry_run: bool = False) -> str:
    """シート・文書を操作（控え・検算・前→後付き）。ws_lookの実物から ops=[{"shelf":"棚",…}] を組んで撃つ（棚に無ければ api（Sheets API の batchUpdate）＝shelf="api"／shelf="script"）。
    ask="頼みの文そのまま" は定型処理の近道（撃てない所は組みかけopsを返す）。sheet=対象シート名、target=URL・ID・名前・"new:名"、dry_run=Trueで試し見。
    値を消さない手は聞き返さず ok なしで即撃つ。消す・上書きの ok=True は名指しで 1 つに決まるか許可後のみ。違えば ws_undo で戻す。"""
    return _ws_run(get_ws().do, ops=ops, target=target, ok=ok, ask=ask, sheet=sheet, dry_run=dry_run)

@mcp.tool()
@safe_tool
def ws_undo(to: str = "", list: bool = False, ok: bool = False) -> str:
    """直前の ws_do を控えから戻す（空=直前、to=番号、list=Trueで台帳、ok=Trueで人手修正後も強制復元）。新規ファイルは消さない。"""
    return _ws_run(get_ws().undo, to=to, list=list, ok=ok)
# ws_agent は MCP には出さない（呼んでいる AI がいるのに中で別の AI を回すと二重になり、遅く・使用量の上限で止まる）。
# GASコンボのサイドバー（AI のいない受け手）の裏方として gas_ws_combo から直に使う
def ws_agent(request: str = "", target: str = "", sheet: str = "", model: str = "", max_turns: int = 4,
             no_grade: bool = False, runs: bool = False) -> str:
    """頼みの文 1 つを道具が回す脳（Excel マネージャーの agent と同じ）。材料（ws_look）→ 先撃ち（ws_do(ask)）→ ヘッドレスの Claude Code（既定 sonnet・鍵なし）に
    聞く → 道具が撃つ → 結果を返す…を max_turns まで回し、関所（落とし物・仕上げ検査・別の会話の採点）を通して報告・控え・関所の通信簿を返す。
    人の値を消す・上書きする手は、頼みに承認の言葉（消してよい・削除して 等）があるときだけ撃つ。無ければ【人に判断してほしいこと】に並べる。
    runs=True で走行の台帳（いつ・どのシート・往復・秒・関所・控え）。no_grade=True で採点を止める。戻すのは ws_undo。"""
    import gas_ws_agent
    if runs:
        return gas_ws_agent.runs()
    if not str(request or "").strip():
        return "request に使う人の頼みの文を渡してください。"
    ag = gas_ws_agent.Agent(get_ws(), model=model or gas_ws_agent.DEFAULT_MODEL, max_turns=max_turns, grade=not no_grade)
    return _ws_run(ag.run, request=request, target=target, sheet=sheet)

# 表を直すだけの人向けの起こし方: GAS_MCP_ONLY=ws または --tools ws で ws の 4 本だけを出す
WS_TOOLS = ("ws_do", "ws_look", "ws_find", "ws_undo")
# 標準露出を厳選 11 本に絞る（他機能は gas(command) 窓口または --tool-tier extended|complete / GAS_MCP_ALL_TOOLS=1 で利用可能）
CORE_MCP_TOOLS = (
    "gas_shelf",
    "gas",
    "get_function",
    "patch_function",
    "deploy",
    "reload_tools",
    "py_fix",
    "py_fix_batch",
    "py_inspect",
    "ws_look",
    "ws_find",
    "ws_do",
    "ws_undo",
)

_INITIAL_TOOL_SNAPSHOT.clear()
_INITIAL_TOOL_SNAPSHOT.update(mcp._tool_manager._tools)
apply_runtime_config(gas_mcp_tiers.resolve_runtime_config(argv=[], environ=os.environ))

if __name__ == "__main__":
    _cli_cfg = gas_mcp_tiers.resolve_runtime_config(argv=sys.argv[1:], environ=os.environ)
    _active_tools = apply_runtime_config(_cli_cfg)
    if _cli_cfg.list_tools:
        try:
            sys.stdout.reconfigure(encoding="utf-8")   # パイプに出すときも UTF-8（Windows の既定 cp932 だと読む側で化ける・12/3）
        except Exception:
            pass
        print(gas_mcp_tiers.format_tools_summary(_active_tools, _INITIAL_TOOL_SNAPSHOT.keys(), _cli_cfg))
        sys.exit(0)
    if os.environ.get("WS_SANDBOX", "").strip() != "1":
        try:
            import gas_ws_browser as _gwb
            _gwb.start_mcp_sync_server()
        except Exception:
            pass
        try:
            import gas_ws_combo as _gwc
            _gwc.repair_local_bindings_if_stale()
        except Exception:
            pass
        # 直の道の鍵を裏で先にもらう（最初の頼みが GAS の起き上がりを待たない）
        def _prewarm_direct():
            try:
                import gas_workspace as _gw, gas_ws_direct as _gwd
                _gwd.prewarm(_gw.WorkspaceManager())
            except Exception:
                pass
        import threading as _th
        _th.Thread(target=_prewarm_direct, name="direct-prewarm", daemon=True).start()
        _pytest_standby_prewarm()
    mcp.run()
