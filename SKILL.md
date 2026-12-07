---
name: gas-manager
description: Google Apps Script (GAS) のプロジェクトを clasp やブラウザを使わず、MCP サーバー gas-manager で直接・高速・安全に読み書き・ピンポイント修正・深層診断・実機ベンチマーク・本番デプロイするスキル。
---

# ガスマネージャー (`gas-manager`) 操作スキル

Google Apps Script (GAS) および Google スプレッドシート／ドキュメントの操作は、`gas-manager` の MCP ツール（`call_mcp_tool`）を活用して安全かつ効率的に行います。

## 1. 基本方針（AI が主役で手を組み、棚は確かな部品として使う）

- **スプレッドシート・文書の操作**（`ws_look` / `ws_find` / `ws_do` / `ws_undo`。どの手にも控え・検算・前→後が付き、`ws_undo` で戻せます）:
  - 相手は `target`（ID・URL・名前）、シートは `sheet` で毎回名指しします。`ws_look` で別のシートを読んだ後も、撃つシートを外しません。
  - **見る・答えるだけ** → `ws_look(target, sheet, range="A1:Z60")`。中身とブック全体の健診（気づき）が返ります。脇の情報には、入力規則・条件付き書式・固定・フィルタと表示中の行・グラフ（種類・題・横軸と系列の元の範囲・置き場所）も出ます。撃った後の確かめは、これを値として読みます。式がどこから来ているか（シートをまたぐ参照のずれなど）は `ws_look(target, trace="予算!I5")` の式の木で見ます。答えには根拠の番地と内訳・割合を添えます。否認・キャンセル・表記ゆれが効くときは、それを反映した別の値も出します。前の手の後の数は読み直してから答えます。
  - **直す・作る・整える・集計する** → 頭（呼んでいる AI）が手を組みます。
    1. `ws_look` で読んだ表の実物（列にある値そのもの・範囲）から `ws_do(ops=[...], sheet)` を組んで撃ちます。札は `ws_find`、棚に無い設定は `shelf="api"`（batchUpdate）です。棚にも api にも無い手（込み入った並べ替え・行ごとの計算・まとめて作る 等）は `shelf="script"` に Apps Script の本文を書きます（`ss` と `sheet` が使え、`return` した値は返事に出ます）。触るシートを撃つ前に控えるので `ws_undo` で戻ります。ほかのシートも触るなら `sheets` に並べます。消す・クリアする手を含む本文は ok が要ります。ほかのファイル・メール・外への通信に届く語は道具が断ります。
    2. 汚れの掃除・一括の整形・まとめ棚のように、頼みの文がそのまま棚に決まるときは `ws_do(ask="頼みの文そのまま", sheet)` 1 回で済ませても構いません。撃てない所は撃たずに、組みかけの ops を返します。
    3. 人の判断が要る物（どちらを残す・消す）は撃たずに番地で聞きます。
    4. 撃った後は検算・前→後を読みます。合わない・頼みと違うなら `ws_undo` で戻して組み直します。
  - 報告は要点だけ 3〜5 行です。何をどこに直したかを番地で書き、検算の数とその手に効く気づきを添えます。
  - **頭は呼んでいる AI 自身です。** 道具の中で別の AI（ヘッドレスの Claude Code・API）を呼ぶ手は使いません。（`gas_ws_agent` は AI のいない GASコンボのサイドバーの裏方で、MCP には出しません。）
  - **GAS コードの改善・修正**: 1 手目は必ず `gas_shelf(project=..., query=頼み文そのまま)` で既存 33 棚を優先し、棚に無い修正のみ `get_function` → `patch_function` へ進みます。
- **まとめ棚（マイマクロ）の活用**: 複数棚を束ねた定型処理は別概念を作らず、マイマクロ内で `shelf([{shelf:"..."}, ...])` または `shelf("棚名", {...})` を呼ぶ「まとめ棚」として組めます（MCP からは `gas('combo quick <id> list|run <名前>')` で操作可能）。
- **ピンポイント修正と安全確認**: コード修正時は対象の関数や差分を確認した上で、正確に変更を反映します。
- **デプロイ管理**: 既存の特定デプロイ URL を更新する場合は、`deploy(project=..., deployment_id="AKfy...")` または `gas('push ... --deploy')` を使用します。

## 2. 推奨される操作フロー

### パターンA: ローカル編集と同期
1. ローカルファイルを編集後、`gas('push <project> <local_dir> --deploy')` を実行してクラウド反映・デプロイを行います。
2. 必要に応じて `gas('pull <project> <local_dir>')` で最新のクラウド状態とローカルを同期します。

### パターンB: クラウド上のピンポイント修正
1. `gas_shelf(project=..., query=...)` を 1 手目に実行します（E01/E02 は `apply` 省略で即反映）。
2. 棚で対応できない場合のみ `gas('outline <project>')` や `get_function` で対象関数を確認し、`patch_function`（複数箇所は `gas('batch ...')`）で安全に反映します。
3. 変更完了後、必要に応じて `deploy` で本番反映します。

### パターンC: スプレッドシート付属（コンテナバインド）スクリプトの利用
スプレッドシートやドキュメントに付属するスクリプトは Google Drive の通常一覧検索から除外される仕様です。
初回のみスクリプトIDとプロジェクト名を紐付けることで、以降は名前だけで操作可能になります。
- **ユーザーからの指示例**: 「スクリプトID `xxxx` を『〇〇』として登録して」「このID `xxxx` をプロジェクト『〇〇』に追加して」
- **対応フロー**: `gas('alias <プロジェクト名> <script_id>')` を実行。以降は `gas('files <プロジェクト名>')` 等で通常プロジェクト同様に直接操作可能になります。登録済み一覧は `gas('aliases')` で確認できます。

### パターンD: GASコンボ（シートを言葉で直す道具）とマイマクロ
「GASコンボを入れて」と頼まれたら、AI が次の順に進めます。GASコンボは道具（このリポジトリ・Python・Chrome 拡張）を自分の PC に入れて使う物です。何も入れずにシートのコピーだけで使いたい人・人に配りたいときは、AI を使わない別の道具の GASクイックの役目です（12/4 に GASコンボのアドオン版・テンプレート版・つなぎコード版はやめました）。
1. `gas('setup --open')` で点検します。
   - `needs_login`: AI が `gas('login')` を撃ちます（clasp も Node.js も要りません）。ブラウザに出る Google の許可だけ人に押してもらいます。
   - `needs_api_enable`: 開いた設定画面で「Google Apps Script API」をオンにしてもらいます。
2. `ready` になったら `gas('combo window')` を 1 回撃ちます（本体のライブラリと操作窓＝拡張のサイドパネルが開く窓を、その人の Drive に作り、PC の受け手も入れます）。
3. 拡張をまだ入れていない人には、返事の `chrome_extension.install_guide` を同じく 1 段ずつ手ほどきします（任意・おすすめ）。chrome://extensions →「デベロッパー モード」をオン →「パッケージ化されていない拡張機能を読み込む」→ `chrome_extension.folder`（`ws_browser_ext`）→ パズルのアイコンでピン留め → シートで拡張のアイコンか Alt+G で右のサイドパネルに GASコンボが開きます。入れ済みなら要りません（拡張のファイルが変わったら、シートのタブを読み込み直します。裏方の `background.js` が変わったときだけ chrome://extensions で再読み込みを押します。自分で入れ直す仕組みは、しくじると拡張が一覧から消えるので持たせていません）。なお `ws_browser_ext`（`sidepanel.js` + `direct_bridge.js`）が入っていれば、**サイドパネル・操作窓・シート内サイドバー**のどれでも `127.0.0.1:18766/resolve` 経由のローカル直結 AI が動作します（PC 側は `combo watch` が `127.0.0.1:18766` で頼みを待ちます）。
4. **マイマクロ（まとめ棚）**: マイマクロは `// 説明`・`// 棚: 言い方1, 言い方2` を頭につけて保存すると、`comboRunAsk` の自然文からも自動で呼び出せます。内部では `shelf([{shelf:"..."}, ...])` や `shelf("棚名", {...})` で既存の 182 棚を束ねられます。MCP からは `gas('combo quick <script_id> list')` で一覧確認、`gas('combo quick <script_id> run <macro_name>')` で実行できます。

## 3. GAS設計のベストプラクティス

1. **スプレッドシート**: ループ内の `getValue/setValue` 連打を避け、`getValues()` → メモリ処理 → `setValues()` で一括代入。
2. **外部通信**: 直列の `UrlFetchApp.fetch()` ではなく `fetchAll()` を検討。
3. **プロパティ・キャッシュ**: ループ外で `getProperties()` を取るなど通信回数を抑える。

## 4. 主要ツール一覧（標準露出 10 ツール＋統合窓口 `gas`）

標準起動時はトークン節約のため下記 **11 本** が MCP ツールとして直接露出しています（`GAS_MCP_ALL_TOOLS=1` で全機能個別露出）。

### 直接 MCP ツール（11 本）

| カテゴリ | MCP ツール | 役割・主な引数 |
| :--- | :--- | :--- |
| **GAS 1号機** | `gas_shelf` | **先撃ち総合棚ルーター**（全 33 棚: R01〜R13 / S01〜S08 / K01〜K04 / D01〜D06 / E01〜E02）。まず `project` と `query` を渡す |
| **GAS 1号機** | `gas` | **統合コマンド窓口** (`gas('help')` で一覧)。一覧・構造・診断・同期・ベンチ・コンボ・棚育成を一括実行 |
| **GAS 1号機** | `get_function` | `(project, filename, func_name)` で指定関数のコードを抽出 |
| **GAS 1号機** | `patch_function` | `(project, filename, func_name, target, replacement, deploy=False)` で構文検査付きピンポイント置換 |
| **GAS 1号機** | `deploy` | `(project, description, deployment_id=...)` で本番 Web アプリを更新デプロイ |
| **GAS 1号機** | `reload_tools` | 常駐 MCP サーバーのコードをメモリ上で再読込 |
| **道具の直し** | `py_fix` | `(edits=[{file, old, new}], test="")` 道具の .py 等を直し、構文の確かめ・読み直し・直したモジュールの試験まで 1 回で回す。`undo=True` で戻す。既定では出ていない（MCP の登録で環境変数 `GAS_MCP_PY_FIX=1` を渡したときだけ出る） |
| **Workspace 2号機** | `ws_look` | **状態確認＋棚引き** (`target="", sheet="", range="", image=False, ask=""`)。`target="browser"` でブラウザ強制取得、`"recent"` で最近開いた一覧 |
| **Workspace 2号機** | `ws_find` | **棚札の検索 (通信なし)** (`ask="", kind="sheet"|"doc"`) |
| **Workspace 2号機** | `ws_do` | **作成・修正の実行** (`ask="", ops="", target="", ok=False, dry_run=False`)。まず `ask` に頼み文そのままを渡す。`dry_run=True`（または `ops` 内 `dry_run: true`）で本番へ書かずに差分試し見 |
| **Workspace 2号機** | `ws_undo` | **直前・過去へ巻き戻し** (`to="", list=False, ok=False`) |

### `gas(command)` 経由の主な機能

| 目的 | コマンド例 | 備考 |
| :--- | :--- | :--- |
| **プロジェクト・ファイル一覧** | `gas('list')` / `gas('files <p>')` | Google Drive 上の GAS 一覧・ファイル一覧 |
| **構造・コード取得・検索** | `gas('outline <p>')` / `gas('get <p> <f>')` / `gas('grep <p> <pat>')` | 関数構造マップ・コード取得・横断検索 |
| **一括修正・同期** | `gas('batch <p> <ops_json>')` / `gas('push <p> <dir> --deploy')` / `gas('pull <p> <dir>')` | アトミック一括置換・ローカル同期 |
| **診断・レシピ・骨格・UI** | `gas('dock <p>')` / `gas('recipe <p>')` / `gas('scaffold <p>')` / `gas('skin <p>')` / `gas('xray <p>')` | 総合診断・高速化・骨格・デザイン・レントゲン |
| **実行・ベンチ・復元** | `gas('run <p> <fn>')` / `gas('bench <p> <fn>')` / `gas('diff-prod <p>')` / `gas('restore-version <p> <v>')` | リモート実行・速度計測・本番差分・バージョン復元 |
| **別名・トリガー・環境点検** | `gas('alias <名> <id>')` / `gas('alias discover [--apply]')` / `gas('triggers <p> ...')` / `gas('setup --open')` | コンテナバインド自動発見・トリガー重複防止管理・認証点検 |
| **GASコンボ＆マイマクロ** | `gas('combo window')` / `gas('combo quick <id> list|run <名>')` | 配備・マイマクロ一覧/実行・言い方登録 (`combo phrase`) |
| **Workspace 棚育成・検査** | `gas('ws-check')` / `gas('ws-misses [limit]')` / `gas('ws-grow [limit] [--apply]')` / `gas('ws-turbo-stats [limit]')` | 全 183 棚の札/ガード検査・外れ集計・AI正解からの自己育成・GASターボ統計 |
| **道具を直す・上げる（最速 1 発）** | `py_inspect(["fn", "a.py:L10-L40", "fn@kw"])` → `py_fix(line_edits=[...])` / `py_fix_batch(edits=[...], test="auto")` → `gas('publish "<msg>"')` | **① `py_inspect`（キャッシュ済み・行範囲指定・`@語`ピンポイント抽出・長大関数の内部定義目次）で調査1ターン完結 ② `line_edits` / `py_fix_batch`（AST変更関数絞り込み＋待機済みスタンバイテストで差分試験0.5〜1秒・構文エラー時±3行返却・ニアミス±5行返却）③ `gas('publish "<msg>"')` で検査〜push 一括** |
| **ブラウザ連動・最近一覧** | `gas('ws-active [--recent]')` / `gas('ws-recent [limit]')` | 拡張・ウィンドウ検知の診断、Drive の最近開いたファイル一覧 |

#### Workspace 最速 1 発直撃ルール（長考・無駄な往復の禁止）
1. **スキーマ `.json` の読み込み省略**: 上表の通り引数は確定しているため、`ws_look.json` や `ws_do.json` を `read_file` せず初手から直接 `call_mcp_tool` を呼び出します。
2. **`ws_look` は 1 回で済ませる**: スプレッドシートの中身確認は `ws_look(target=..., range="A1:Z30")` の **1 回のみ** で完了させます。頼まれていない別シートまで連続で `ws_look` して「今の相手シート」を勝手に切り替えないでください。
3. **`ws_do` は考え込まず 1 発で棚にかける**:
   - `ws_do(ask="ユーザーの頼みの文そのまま")` で撃つ際、AI が勝手に括弧 `（A1）` 等の余計な語を足して文を改変しないでください。
   - 書式変更（`format` 棚）など型が自明な操作は、`ops='[{"shelf":"format","title":true,"color":"青"}]'` または `ask` で即座に 1 発実行し、成功後に確認の `ws_look` は撃たずに即答してください。
4. **シート名の確認だけは ws-active を使う**: 開いているシート名・URL・選択セルの確認だけなら通信不要の `gas('ws-active')` を優先し、表構造や中身確認が必要なときだけ `ws_look` を呼び出します。
5. **気づきの伝達と根拠セルの明記**:
   - `ws_look` や `ws_do` の返事に「気づき:」が含まれているときは、返事の最後にその内容を 1〜2 行そのまま伝えてください。
   - シートを読んで質問に答えるときは、根拠となるセル番地（必要なら割合や内訳も）を添えて答えてください。合計や件数を答えるとき、キャンセル行や値引きメモなどの気づきが効く場合は、それを除いた値や反映した別の値もあわせて添えてください。

## 5. 道具の使い分け指針

- **スプレッドシート・文書の中身や書式を直接操作したい場合**:
  → **Workspace 操作 4 道具 (`ws_look` / `ws_find` / `ws_do` / `ws_undo`)** を使用（使い捨てコードは書かない）。
- **GAS コード全体の高速化・健康診断・デザイン刷新・骨格導入・文字/定数置換を行いたい場合**:
  → **`gas_shelf`**（全 33 棚）を 1 手目として使用。
- **特定ファイルのコード確認・ピンポイント修正・バージョン管理・マイマクロ操作・棚検査を行いたい場合**:
  → **`get_function` / `patch_function` / `deploy` / `gas(...)`** を使用。
