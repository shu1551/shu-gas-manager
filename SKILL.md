---
name: gas-manager
description: Google Apps Script (GAS) のプロジェクトを clasp やブラウザを使わず、MCP サーバー gas-manager で直接・高速・安全に読み書き・ピンポイント修正・深層診断・実機ベンチマーク・本番デプロイするスキル。
---

# ガスマネージャー (`gas-manager`) 操作スキル

## 1. 最速原則（ターン・トークン削減）
- **ツールスキーマ `.json` の `read_file` 禁止**: 下記引数仕様をそのまま使って初手から `call_mcp_tool` を呼ぶ。
- **Workspace 確認の最小化**: シート名・URL・選択セルだけなら通信不要の `gas('ws-active')`。表データ確認は `ws_look(target, sheet, range="A1:Z30")` **1 回のみ**（別シート連続 `ws_look` で相手シートを外さない）。
- **`ws_do` の 1 発実行**: 定型処理は `ws_do(ask="頼み文そのまま", sheet)`（AI が勝手な括弧等を足さない）、型が明確なら `ops=[...]` で即実行し、成功後の確認 `ws_look` は不要。
- **報告は 3〜5 行の要点のみ**: 直した番地・検算の数・返事に「気づき:」があれば 1〜2 行そのまま伝達。質問回答は根拠セル・割合・キャンセル等の反映値を添える。

## 2. 道具と用途の使い分け

| 対象 | ツール / 引数 | ルール・要点 |
|---|---|---|
| **シート・文書** | `ws_look(target, sheet, range="A1:Z60", trace="", image=False)`<br>`ws_find(ask, kind="sheet\|doc")`<br>`ws_do(ask, ops, target, ok=False, sheet, dry_run=False)`<br>`ws_undo(to, list=False, ok=False)` | ・`ws_look` の実物から `ops` 構成（棚無ければ `"api"` batchUpdate / `"script"`）。<br>・`trace="予算!I5"` で参照元の木を深さ3取得。<br>・不消去系は `ok` 不要で即撃つ。消去/上書きは名指し確定か許可後のみ `ok=True`。判断が要る時は番地で聞く。<br>・別 AI は呼ばない（`ws_agent` はコンボ裏方専用）。 |
| **GASコード (棚優先)** | `gas_shelf(project, query, shelf_id="", filename="", func_name="", apply=None, deploy=False)` | **コード修正 1 手目は必ずこれ**（全 33 棚: R/S/K/D/E）。`query` に頼み文そのまま。E01/E02 は `apply` 省略で即反映、Web 画面は `deploy=True`。`search_code` 等で先探ししない。 |
| **GASコード (手動修正)** | `get_function(project, filename, func_name)`<br>`patch_function(project, filename, func_name, target, replacement, deploy=False)`<br>`deploy(project, description, deployment_id="")` | ・`gas_shelf` に無い修正のみ使用（複数箇所は `gas('batch ...')`）。HTML関数外は `func_name=""`。<br>・`[完了]` 時は読み直さず **1行20字以内** で即答（確認 URL は `/dev` 番地を添える）。<br>・ループ内 `getValue`/`setValue` 禁止（`getValues`/`setValues` 一括、`fetchAll`・Properties キャッシュ活用）。 |
| **GAS統合コマンド** | `gas(command)` (`gas('help')`) | `list` / `files <p>` / `outline <p>` / `get <p> <f>` / `grep <p> <pat>` / `push <p> <dir> --deploy` / `pull` / `dock` / `recipe` / `scaffold` / `skin` / `xray` / `run` / `bench` / `diff-prod` / `restore-version` / `triggers` / `ws-active` / `ws-recent` |
| **コンテナバインド別名** | `gas('alias <名> <script_id>')` / `gas('aliases')` / `gas('alias discover [--apply]')` | スプレッドシート付属 GAS は Drive 一覧に出ないため、初回のみ ID 紐付けし以降は名前で操作。 |
| **GASコンボ & マイマクロ** | `gas('setup --open')` / `gas('login')` / `gas('combo window')`<br>`gas('combo quick <id> list\|run <名>')`<br>`gas('combo phrase "文" [ops]')` / `gas('combo push --ask "..."')` | ・導入依頼時は `setup --open` → `needs_login` なら `login`、`needs_api_enable` なら有効化案内 → `combo window` → 拡張未導入なら `chrome_extension.install_guide` を **1段ずつ** 手ほどき（導入済みは不要）。<br>・マイマクロは `project='マイマクロ'` で `gas_shelf→patch_function`、先頭手引き直下に `// 説明`・`// 棚: 言い方` 記述（`shelf([...])` でまとめ棚可、末尾 `_` は非公開）。 |
| **棚育成・検査** | `gas('ws-check')` / `gas('ws-misses [n]')` / `gas('ws-grow [n] [--apply]')` / `gas('ws-turbo-stats')` | 全 183 棚の札/ガード検査・外れ集計・AI 正解からの自己育成・速度統計。 |
| **道具の改修 (最速)** | `py_inspect(targets, include_tests=True, include_callers=True)`<br>`py_fix(edits, line_edits, test="", undo=False, force_large=False)`<br>`py_fix_batch(edits, test="auto", force_large=False)`<br>`gas('bench-tests [N]')` / `gas('publish "<msg>"')` | **ターン予算厳守（計5〜6ターン・2分以内）**: シェルでの `pytest`/`python` 直接実行禁止。<br>**① 調査(最大2ターン)**: `py_inspect`（`関数名`・`ファイル.py:関数名`・`/正規表現/` を並べて渡す。定義の無い語はコードを探して関数名と前後の行を返すので Grep は要らない。import自動添付・`test_*`自動発見）や `gas('bench-tests')` で必要箇所を並列一括取得。<br>**② 実装(1〜2ターン)**: `py_fix_batch` で全ファイル一括適用（途中は差分テスト0.5秒のみ、全件テスト連打禁止）。新しいファイルは `{"path", "content"}` で作る。<br>**③ 完了(1ターン)**: `gas('publish "<msg>"')` で公開前検査〜push完結。 |

（注）標準公開ツールは省トークンのため主要 **10 本**（`GAS_MCP_ALL_TOOLS=1` で全露出、`GAS_MCP_PY_FIX=1` で `py_inspect` / `py_fix` / `py_fix_batch` 露出）。`reload_tools()` でメモリ再読込。py_* を使うなら `py gas_hooks.py --install` を 1 回（Claude Code のフックに、頼みからの秒数を数える印と、頼みの文に出た関数の定義を先に差し込む仕掛けを足す。外すのは `--uninstall`）。
