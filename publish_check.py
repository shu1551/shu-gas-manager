#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
publish_check.py - ガスマネージャー (gas-manager) GitHub公開前機械検査スクリプト
公開対象ファイルにローカル固有パス・認証トークン・不要な一時ファイルが混入していないか検査し、
公開可否を判定します（試験は回さない。試験も続けて回すのは MCP の gas('publish-check')）。
"""

import os
import re
import sys
import time
import subprocess
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

HERE = Path(__file__).resolve().parent

# GitHub に公開する正本ファイル一覧（ホワイトリスト）
PUBLIC_FILES = [
    ".gitignore",
    ".github/workflows/ci.yml",
    "LICENSE",
    "README.md",
    "SKILL.md",
    "requirements.txt",
    "gas.py",
    "gas_client.py",
    "gas_client_common.py",
    "gas_client_diag.py",
    "gas_client_recipes.py",
    "gas_client_ui.py",
    "gas_mcp_server.py",
    "gas_mcp_tiers.py",
    "gas_mcp_tool_tiers.json",
    "test_gas_mcp_tiers.py",
    "test_gas_py_fix.py",
    "py_symbols.py",
    "test_py_symbols.py",
    "gas_hooks.py",
    "test_gas_hooks.py",
    "gas_workspace.py",
    "gas_workspace_view.py",
    "workspace_engine.gs",
    "gas_ws_catalog.py",
    "ws_shelves/doc.gs",
    "ws_shelves/sheet_filter.gs",
    "ws_shelves/sheet_guard.gs",
    "ws_shelves/sheet_look.gs",
    "ws_shelves/sheet_make.gs",
    "ws_shelves/sheet_range.gs",
    "ws_shelves/sheet_rows.gs",
    "ws_shelves/sheet_sheet.gs",
    "test_gas_ws_catalog.py",
    "gas_ws_find.py",
    "gas_ws_check.py",
    "gas_print_page.py",
    "test_gas_print_page.py",
    "gas_ws_api.py",
    "gas_ws_ask.py",
    "ws_shelves/api.gs",
    "ws_shelves/script.gs",
    "gas_ws_agent.py",
    "ws_exam/phrases_api.tsv",
    "test_gas_ws_api.py",
    "test_gas_ws_ask.py",
    "test_gas_ws_wide.py",
    "ws_shelves/guide.txt",
    "ws_shelves/synonyms.txt",
    "ws_exam/answers.tsv",
    "test_gas_ws_find.py",
    "ws_exam/phrases_ijiwaru.tsv",
    "ws_exam/phrases_シート.tsv",
    "ws_exam/phrases_作る.tsv",
    "ws_exam/phrases_整える.tsv",
    "ws_exam/phrases_文書.tsv",
    "ws_exam/phrases_範囲.tsv",
    "ws_exam/phrases_絞る.tsv",
    "ws_exam/phrases_行と列.tsv",
    "ws_exam/phrases_見た目.tsv",
    "ws_exam/phrases_集計.tsv",
    "WORKSPACE.md",
    "conftest.py",
    "pytest.ini",
    "test_gas_offline.py",
    "check_client.py",
    "verify_gas_manager.py",
    "publish_check.py",
    "axe.min.js",
    "queue/README.md",
    "queue/001_sample_テンプレート指示書.md",
    # GASコンボ（シートのサイドバー・ライブラリの元）と Python の操作窓・ブラウザ連動の拡張
    "gas_ws_combo.py",
    "gas_ws_direct.py",
    "gas_turbo_core.js",
    "gas_turbo_runner.js",
    "test_gas_turbo.py",
    "gas_ws_insights.py",
    "gas_ws_browser.py",
    "test_gas_ws_browser.py",
    "test_gas_ws_realworld.py",
    "ws_exam/ask_realworld.tsv",
    "build_combo_templates.py",
    "ws_shared_defs.json",
    "combo_server_template.gs",
    "combo_server_parts/01_core_init.gs",
    "combo_server_parts/02_ops_exec.gs",
    "combo_server_parts/03_ai.gs",
    "combo_server_parts/04_mymacro_quick.gs",
    "combo_lite_server.gs",
    "combo_planner_template.js",
    "combo_phrases.json",
    "ws_ask_rules.json",
    "combo_sidebar_template.html",
    "combo_ui_parts/01_head_styles.html",
    "combo_ui_parts/02_body.html",
    "combo_ui_parts/03_state_direct.js",
    "combo_ui_parts/04_actions_events.js",
    "combo_ui_parts/05a_mymacro_runner.js",
    "combo_ui_parts/05_mymacro_init.js",
    "combo_window_template.gs",
    "test_gas_ws_combo.py",
    "test_data/combo_runner_probe_sheet.json",
    "test_gas_ws_parity.py",
    "test_gas_ws_direct_extra.py",
    "test_gas_ws_insights.py",
    "test_gas_date_guard.py",
    "test_gas_ws_doc_combo.py",
    "test_gas_ws_phase4.py",
    "test_gas_ws_agent_speed.py",
    "gas_ws_distill.py",
    "gas_ws_jsplan.py",
    "test_gas_ws_distill.py",
    "ws_window.py",
    "ws_window_ai.py",
    "native_host.py",
    "GAS操作窓を開く.bat",
    "ws_browser_ext/manifest.json",
    "ws_browser_ext/background.js",
    "ws_browser_ext/content.js",
    "ws_browser_ext/direct_bridge.js",
    "ws_browser_ext/sidepanel.html",
    "ws_browser_ext/sidepanel.js",
]

# 公開ファイル内に1件でも残っていたらNGとする禁止パターン
FORBID_PATTERNS = [
    (r"C:\\Users\\shu|C:/Users/shu|D:\\エクセル|shu1551@", "ローカル個人パス・メールアドレス"),
    (r"AIza[0-9A-Za-z_-]{30,}|GOCSPX-[0-9A-Za-z_-]{20,}|ya29\.[0-9A-Za-z_-]{20,}", "Google APIキー / OAuthシークレット"),
    (r"\?{3,}", "文字化け (クエスチョン3連続)"),
    (r"ws_tria[l]/|Tria[l]\.gs|\.ws_tria[l]\.json|WS試験_", "試験用の物（試験の入口・試験場・ws_trial）"),
    (r'shutil\.which\(\s*["\']agy["\']\s*\)|_AgySession|\bagy\s+-p\b', "Google(agy) CLI ラッパーの混入禁止"),
    (r'Access-Control-Allow-Origin["\']?\s*[,:]\s*["\']\*["\']', "CORS ワイルドカード(*) 禁止（Origin 制限必須）"),
    (r'CreateObject\(\s*["\']WScript\.Shell["\']\s*\)', "VBS (WScript.Shell) 生成の禁止"),
]


STRONG_WORDS = ["怪物", "爆速", "極限", "100%", "完全", "絶対", "根絶", "撲滅", "SaaS級", "最高峰", "一撃"]
STRONG_TARGET_FILES = ["SKILL.md", "README.md", "gas_mcp_server.py", "gas.py"]


def check_text_problems(rel_path: str, text: str) -> list[str]:
    """単一ファイルのテキストに対する公開禁止パターン・誇張語検査（py_fix 書込前ゲートと共用）。"""
    norm = rel_path.replace("\\", "/")
    out = []
    if norm in PUBLIC_FILES and norm != "publish_check.py":
        for pat, reason in FORBID_PATTERNS:
            if norm == ".gitignore" and reason.startswith("試験用の物"):
                continue
            for m in re.finditer(pat, text):
                line_no = text.count("\n", 0, m.start()) + 1
                out.append(f"{norm}:{line_no} に禁止パターン ({reason}): 「{m.group(0)}」")
    if norm in STRONG_TARGET_FILES:
        for word in STRONG_WORDS:
            for m in re.finditer(re.escape(word), text):
                line_no = text.count("\n", 0, m.start()) + 1
                out.append(f"{norm}:{line_no} に誇張の禁止語: 「{m.group(0)}」")
    return out


def main():
    t0 = time.perf_counter()
    bad = 0

    # 1. 必須公開ファイルの存在確認
    missing = [f for f in PUBLIC_FILES if not (HERE / f).is_file()]
    if missing:
        for m in missing:
            print(f"  [NG] 公開必須ファイルが見つかりません: {m}")
        bad += len(missing)

    # 2. 禁止文字列（個人パス・トークン・文字化け）スキャン
    checked_count = 0
    for fname in PUBLIC_FILES:
        fpath = HERE / fname
        if not fpath.is_file() or fname == "publish_check.py":
            continue
        checked_count += 1
        text = fpath.read_text(encoding="utf-8", errors="replace")
        for pat, reason in FORBID_PATTERNS:
            if fname == ".gitignore" and reason.startswith("試験用の物"):
                continue          # .gitignore は試験用の物を git に入れないために名前を書く
            for m in re.finditer(pat, text):
                line_no = text.count("\n", 0, m.start()) + 1
                print(f"  [NG] {fname}:{line_no} に禁止パターン ({reason}): 「{m.group(0)}」")
                bad += 1


    # 2b. 誇張の語・強すぎる言葉の禁止検査 (指示書109)
    STRONG_WORDS = ["怪物", "爆速", "極限", "100%", "完全", "絶対", "根絶", "撲滅", "SaaS級", "最高峰", "一撃"]
    STRONG_TARGET_FILES = ["SKILL.md", "README.md", "gas_mcp_server.py", "gas.py"]
    for fname in STRONG_TARGET_FILES:
        fpath = HERE / fname
        if not fpath.is_file():
            continue
        text = fpath.read_text(encoding="utf-8", errors="replace")
        for word in STRONG_WORDS:
            for m in re.finditer(re.escape(word), text):
                line_no = text.count("\n", 0, m.start()) + 1
                print(f"  [NG] {fname}:{line_no} に誇張の禁止語: 「{m.group(0)}」")
                bad += 1

    # 3. .gitignore の保護対象確認 ＆ ホワイトリスト外ファイル混入検査
    gitignore_text = (HERE / ".gitignore").read_text(encoding="utf-8", errors="replace") if (HERE / ".gitignore").is_file() else ""
    for must_ignore in ("aliases.json", ".backups/", ".cache.json", ".content_cache.json", ".last_run.json", ".gas-sync.json", ".clasprc.json", ".combo_bridge_token", "ws_browser_ext/combo_window.json", ".env"):
        if must_ignore not in gitignore_text:
            print(f"  [NG] .gitignore に '{must_ignore}' が含まれていません")
            bad += 1

    allowed_local = set(PUBLIC_FILES) | {".github", "queue", "combo_ui_parts", "combo_server_parts", "test_data", ".git", ".backups", ".pytest_cache", "__pycache__", ".cache.json", ".content_cache.json", ".last_run.json", ".gas-sync.json", ".ws_state.json", ".ws_agent_last.jsonl", ".ws_agent_runs.jsonl", ".py_turns.jsonl", ".mocks", "screenshots", "gas_local_extras.py", "aliases.json", "index_restored.html",
                                                  # 公開しない物（試験の道具・試験場の記録・手元の記録）。公開物に入らないことは、ホワイトリストと上の禁止パターンで見る
                                                  "ws_exam", "ws_shelves", "ws_trial", "gas_ws_ai.py", "gas_ws_coverage.py", "gas_ws_exam.py", "gas_ws_judge.py", "gas_ws_props.py", "gas_ws_sealreport.py", "gas_ws_shot.py", "gas_ws_tables.py", "gas_ws_trial.py",
                                                  "test_gas_ws_167.py", "test_gas_ws_ai.py", "test_gas_ws_coverage.py", "test_gas_ws_exam.py", "test_gas_ws_judge_extra.py", "test_gas_ws_lane.py", "test_gas_ws_props.py", "test_gas_ws_shot.py", "test_gas_ws_shot_sealed.py", "test_gas_ws_speed.py", "test_gas_ws_trial.py", "test_gas_ws_undo_side.py",
                                                  ".ws_engine_all.gs", ".ws_trial.json", ".print_pages.json", ".ws_api_uses.tsv", ".ws_misses.tsv", ".ws_turbo_fallbacks.tsv", ".ws_ledger.json",
                                                  ".combo_engine_state.json", ".combo_ui_cache.json", ".combo_watch.log", ".combo_watch.pid", ".ws_recent_targets.json", ".ws_window_ver.txt", ".ws_window_cmd.json", ".ws_window_cmd.json.tmp", ".ws_direct_fp.json", ".native_host.bat", ".native_host_manifest.json", ".combo_bridge_token", "ws_browser_ext", "gas_combo_ext", ".ws_browser_active.json", ".ws_ask_misses.tsv", ".ws_distill_cache.json", ".ws_train_history.jsonl", "gas_ws_train.py", "test_gas_ws_train.py"}
    for item in HERE.iterdir():
        # キャッシュを書き換える途中の一時ファイルは一瞬で消える（並べて回す試験と重なると点検が落ちた・2026-12-11）
        if re.match(r"\.(content_)?cache\.json\.tmp\.", item.name):
            continue
        if item.name not in allowed_local:
            print(f"  [NG] 公開ホワイトリスト外の未知のファイル/フォルダが存在します: {item.name}")
            bad += 1

    # 4. テンプレート部品同期 ＆ 共通定義 (ws_shared_defs.json) 整合検査
    try:
        import json as _json
        import build_combo_templates
        for msg in build_combo_templates.check_sync():
            print(f"  [NG] {msg}")
            bad += 1
        sdefs = _json.loads((HERE / "ws_shared_defs.json").read_text(encoding="utf-8"))
        sidebar_txt = (HERE / "combo_sidebar_template.html").read_text(encoding="utf-8")
        m_cm = re.search(r"var DIRECT_COLOR_MAP\s*=\s*(\{[\s\S]*?\});", sidebar_txt)
        if not m_cm or _json.loads(m_cm.group(1)) != sdefs.get("color_map"):
            print("  [NG] combo_sidebar_template.html の DIRECT_COLOR_MAP が ws_shared_defs.json と一致しません")
            bad += 1
    except Exception as e:
        print(f"  [NG] テンプレート・共通定義整合検査エラー: {e}")
        bad += 1

    # 試験は回さない（作るときに確かめて作る）。ここで見るのは、公開してはいけない物が混ざっていないかだけ
    elapsed = time.perf_counter() - t0
    status = "合格 (READY FOR GITHUB)" if bad == 0 else f"要修正 ({bad} 件の問題)"
    print(f"公開前検査: {status} （検査 {checked_count} ファイル・残り {bad} 件・所要 {elapsed:.2f}秒）")
    sys.exit(0 if bad == 0 else 1)


if __name__ == "__main__":
    main()
