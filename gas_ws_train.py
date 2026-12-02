# -*- coding: utf-8 -*-
"""
gas_ws_train.py - GAS マネージャー AI エージェント 3 層ベンチマーク＆改善ループ基盤

使い方:
  py gas_ws_train.py --layer 1 --tag round0_baseline
  py gas_ws_train.py --layer 2 --n 10 --model sonnet --tag round0_baseline
  py gas_ws_train.py --layer 3 --tag round3_sandbox
  py gas_ws_train.py --compare
"""

import argparse
import json
import os
import re
import statistics
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import gas_ws_ask
import gas_ws_catalog
import gas_ws_check
import gas_ws_find

HISTORY_PATH = HERE / ".ws_train_history.jsonl"
REALWORLD_TSV = HERE / "ws_exam" / "ask_realworld.tsv"
MISSES_TSV = HERE / ".ws_ask_misses.tsv"

# 実戦テスト用の標準テーブル（ws_exam/ask_realworld.tsv と同じ構造）
REALWORLD_TABLE = {
    "header_row": 3,
    "first_col": "A",
    "last_col": "I",
    "data": "4-9",
    "total_row": 10,
    "columns": [
        {"col": "A", "name": "日付", "number": False},
        {"col": "B", "name": "部門", "number": False},
        {"col": "C", "name": "担当者", "number": False},
        {"col": "D", "name": "商品名", "number": False},
        {"col": "E", "name": "数量", "number": True},
        {"col": "F", "name": "単価", "number": True},
        {"col": "G", "name": "売上金額", "number": True},
        {"col": "H", "name": "進捗率", "number": True},
        {"col": "I", "name": "備考", "number": False},
    ],
}

REALWORLD_SHEETS = ["部門別売上", "元データ", "集計"]

REALWORLD_ROWS = [
    ["GASマネージャー速度検証_部門別売上表", "", "", "", "", "", "", "", ""],
    ["表示部門", "すべて", "", "", "", "", "", "", ""],
    ["日付", "部門", "担当者", "商品名", "数量", "単価", "売上金額", "進捗率", "備考"],
    ["2026/11/01", "第一営業部", "佐藤", "クラウド導入パック", 5, 120000, 600000, 1.0, ""],
    ["2026/11/03", "第二営業部", "鈴木", "AI分析オプション", 8, 45000, 360000, 0.8, ""],
    ["2026/11/05", "第一営業部", "高橋", "セキュリティ保守", 12, 30000, 360000, 0.5, "確認中"],
    ["2026/11/08", "DX推進部", "田中", "業務自動化コンサル", 3, 250000, 750000, 1.0, ""],
    ["2026/11/12", "第二営業部", "伊藤", "クラウド導入パック", 4, 120000, 480000, 0.3, ""],
    ["2026/11/15", "DX推進部", "佐藤", "AI分析オプション", 2, 45000, 90000, 1.0, ""],
    ["合計", "", "", "", 34, "", 2640000, "", ""],
]

# 誤爆禁止ネガティブセット（先撃ちが fire=True になってはいけない曖昧・危険・指示不足の依頼）
NEGATIVE_CASES = [
    ("タイトルを合お", None),
    ("タイトルを合おう", None),
    ("いらない列を消して", None),
    ("適当に整えて", None),
    ("ここをいい感じにして", {"range": "C4"}),
    ("変な行を削除して", None),
    ("おかしいところを直して", None),
    ("ダブってる人を消して", None),
    ("進捗率が未定未満の行だけフィルタで表示して", None),
    ("この辺の色を変えて", {"range": "B2"}),
    ("不要なデータを削除して", None),
    ("どれか1つ残して消して", None),
    ("A列の文字を整えて", None),
    ("この表をいいように修正して", None),
    ("売上をどうにかして", None),
    ("古いデータを全部削除して", None),
    ("重複をどちらか残して削除して", None),
    ("ここを別の場所に動かして", {"range": "B4"}),
]

# 音声誤認識・口語ゆれ・実戦追加ケース（期待棚と fire=True を検証）
VOICE_AND_REAL_CASES = [
    ("プルタウンを全部削除してください", "validation.clear", {"range": "H2"}),
    ("ブルタウンを全部削除して", "validation.clear", {"range": "H2"}),
    ("選択セルを中央土台にしてください", "format", {"range": "C4:C8"}),
    ("H2セルに、このシートの担当者一覧のプルダウンを設置してください。", "validation.list", {"range": "I2"}),
    ("選択セルに担当者一覧のプルダウンを設置して", "validation.list", {"range": "H2"}),
    ("タイトルの文字の色を青にしてください。", "format", None),
    ("売上金額の列を円マーク付きの桁区切りにして", "format", None),
    ("部門ごと、同じ部門の中は売上金額の高い順に並べ替えて", "sort", None),
    ("選択セルを左ぞろえにして", "format", {"range": "B4:B8"}),
    ("選択セルを右ぞろえにして", "format", {"range": "E4:E8"}),
    ("4行目を削除して", "rows.delete", None),
    ("C列の重複消して連番ふり直して", "renumber", None),
    ("「バックアップ」という新しいシートを追加して", "sheet.add", None),
    ("売上の単価と数量を掛けた検算列を右端に作って", "calc.col", None),
    ("金額を数量×単価の式にして", "calc.col", None),
    ("備考列を先頭1文字だけ残して伏せ字にして", "text.mask", None),
]

# マルチテーブル評価用の業務標準テーブル群（各問題文の列名が実在する環境を再現）
ORDER_TABLE = {
    "header_row": 1, "first_col": "A", "last_col": "H", "data": "2-20", "total_row": 21,
    "columns": [
        {"col": "A", "name": "No", "number": True},
        {"col": "B", "name": "受注日", "number": False},
        {"col": "C", "name": "顧客名", "number": False},
        {"col": "D", "name": "金額", "number": True},
        {"col": "E", "name": "状態", "number": False},
        {"col": "F", "name": "担当者", "number": False},
        {"col": "G", "name": "請求先", "number": False},
        {"col": "H", "name": "備考", "number": False},
    ],
}
STAFF_TABLE = {
    "header_row": 1, "first_col": "A", "last_col": "I", "data": "2-30", "total_row": None,
    "columns": [
        {"col": "A", "name": "社員番号", "number": False},
        {"col": "B", "name": "氏名", "number": False},
        {"col": "C", "name": "部署", "number": False},
        {"col": "D", "name": "入社日", "number": False},
        {"col": "E", "name": "生年月日", "number": False},
        {"col": "F", "name": "電話番号", "number": False},
        {"col": "G", "name": "メールアドレス", "number": False},
        {"col": "H", "name": "給与", "number": True},
        {"col": "I", "name": "ステータス", "number": False},
    ],
}
TASK_TABLE = {
    "header_row": 1, "first_col": "A", "last_col": "J", "data": "2-25", "total_row": 26,
    "columns": [
        {"col": "A", "name": "番号", "number": True},
        {"col": "B", "name": "案件名", "number": False},
        {"col": "C", "name": "開始日", "number": False},
        {"col": "D", "name": "終了日", "number": False},
        {"col": "E", "name": "進捗率", "number": True},
        {"col": "F", "name": "予算", "number": True},
        {"col": "G", "name": "実績", "number": True},
        {"col": "H", "name": "説明", "number": False},
        {"col": "I", "name": "メモ", "number": False},
        {"col": "J", "name": "月", "number": False},
    ],
}
MULTI_TABLES = [
    ("部門別売上", REALWORLD_TABLE, REALWORLD_SHEETS),
    ("受注", ORDER_TABLE, ["受注", "顧客", "請求書"]),
    ("社員名簿", STAFF_TABLE, ["社員名簿", "部署一覧", "設定"]),
    ("案件管理", TASK_TABLE, ["案件管理", "テンプレート"]),
]


def _best_table_for(ask):
    """文中の列名・シート名に最もよく一致する標準テーブルを返す。"""
    s = str(ask or "")
    best = MULTI_TABLES[0]
    best_score = -1
    for sh, tb, shs in MULTI_TABLES:
        sc = sum(len(c["name"]) + 2 for c in tb["columns"] if c["name"] in s)
        sc += sum(1 for sn in shs if sn in s)
        if sc > best_score:
            best_score = sc
            best = (sh, tb, shs)
    return best


def _load_realworld_cases():
    """ask_realworld.tsv から (fire_expected, ask, expected_shelves) を読み込む。"""
    cases = []
    if not REALWORLD_TSV.exists():
        return cases
    for ln in REALWORLD_TSV.read_text(encoding="utf-8").splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        parts = ln.split("\t")
        if len(parts) < 2:
            continue
        fire_exp = parts[0].strip() == "1"
        ask = parts[1].strip()
        exp_shelves = []
        if len(parts) >= 3 and parts[2].strip().startswith("["):
            try:
                arr = json.loads(parts[2].strip())
                exp_shelves = [x.get("shelf") for x in arr if isinstance(x, dict) and x.get("shelf")]
            except Exception:
                pass
        cases.append((fire_exp, ask, exp_shelves))
    return cases


def _load_miss_promoted_pairs():
    """.ws_ask_misses.tsv から mcp -> mcp_ai で AI が通した依頼文（重複除外）を抽出する。"""
    pairs = []
    seen = set()
    if not MISSES_TSV.exists():
        return pairs
    lines = MISSES_TSV.read_text(encoding="utf-8").splitlines()
    for ln in lines:
        parts = ln.split("\t")
        if len(parts) < 6:
            continue
        if parts[1].strip() != "mcp_ai":
            continue
        ask = parts[2].strip()
        if not ask or ask in seen:
            continue
        try:
            ops = json.loads(parts[5].strip())
            if isinstance(ops, dict):
                ops = [ops]
        except Exception:
            ops = []
        shelves = [o.get("shelf") for o in ops if isinstance(o, dict) and o.get("shelf")]
        if shelves:
            seen.add(ask)
            pairs.append((ask, shelves, ops))
    return pairs


def _load_exam_sheet_cases():
    """ws_exam/phrases_*.tsv からシート用の明確な問（? なし・期待棚あり）を抽出する。"""
    cat = gas_ws_catalog.load()
    cases = []
    for exp, ask, src in gas_ws_check.load_questions():
        if not exp or exp[0] in ("(なし)", "(案内)"):
            continue
        if "?" in ask:
            continue
        # extras で ask_ok が付いている曖昧問は除外
        kinds = {cat.by_name[e]["kind"] for e in exp if e in cat.by_name}
        if kinds - {"sheet"}:
            continue
        # 元ファイルの ? 印確認
        cases.append((exp, ask, src))
    # ask_ok を除外
    extras = gas_ws_check.load_extras()
    return [(exp, ask, src) for exp, ask, src in cases if not extras.get(ask, {}).get("ask_ok")]


# ------------------------------------------------------------------ Layer 1: オフライン高速評価
def run_layer1(tag="adhoc", diagnose=False):
    """通信ゼロで gas_ws_ask.plan() の命中率・誤爆率・昇格率・速度を計測する。"""
    finder = gas_ws_find.default()
    t0 = time.perf_counter()

    # 1. ask_realworld.tsv
    rw_cases = _load_realworld_cases()
    rw_pos = [c for c in rw_cases if c[0]]
    rw_neg = [c for c in rw_cases if not c[0]]
    rw_fire_ok = 0
    rw_shelf_ok = 0
    rw_neg_fp = []
    reason_counts = Counter()

    plan_calls = 0
    plan_sec = 0.0

    for _fe, ask, exp_shelves in rw_pos:
        tp = time.perf_counter()
        p = gas_ws_ask.plan(ask, finder, "sheet", REALWORLD_TABLE, REALWORLD_SHEETS, cur_sheet="部門別売上", last_scope={"range": "C4:C9"})
        plan_sec += time.perf_counter() - tp
        plan_calls += 1
        if p.fire:
            rw_fire_ok += 1
            got_shelves = {o.get("shelf") for o in p.ops if isinstance(o, dict)}
            if not exp_shelves or set(exp_shelves).issubset(got_shelves):
                rw_shelf_ok += 1
            else:
                reason_counts[f"棚違い: exp={exp_shelves} got={sorted(got_shelves)}"] += 1
        else:
            r = (p.reasons[0] if p.reasons else (f"不足: {','.join(p.missing)}" if p.missing else "未命中"))
            reason_counts[r[:45]] += 1

    for _fe, ask, _exp in rw_neg:
        tp = time.perf_counter()
        p = gas_ws_ask.plan(ask, finder, "sheet", REALWORLD_TABLE, REALWORLD_SHEETS, cur_sheet="部門別売上", last_scope={"range": "C4:C9"})
        plan_sec += time.perf_counter() - tp
        plan_calls += 1
        if p.fire:
            rw_neg_fp.append((ask, [o.get("shelf") for o in p.ops]))

    # 2. ネガティブ（誤爆禁止）セット
    neg_fp = []
    for ask, scope in NEGATIVE_CASES:
        tp = time.perf_counter()
        p = gas_ws_ask.plan(ask, finder, "sheet", REALWORLD_TABLE, REALWORLD_SHEETS, cur_sheet="部門別売上", last_scope=scope)
        plan_sec += time.perf_counter() - tp
        plan_calls += 1
        if p.fire:
            neg_fp.append((ask, [o.get("shelf") for o in p.ops]))

    # 3. 音声ゆれ・実戦追加セット
    voice_ok = 0
    voice_misses = []
    for ask, exp_shelf, scope in VOICE_AND_REAL_CASES:
        tp = time.perf_counter()
        p = gas_ws_ask.plan(ask, finder, "sheet", REALWORLD_TABLE, REALWORLD_SHEETS, cur_sheet="部門別売上", last_scope=scope)
        plan_sec += time.perf_counter() - tp
        plan_calls += 1
        got = [o.get("shelf") for o in p.ops if isinstance(o, dict)]
        if p.fire and exp_shelf in got:
            voice_ok += 1
        else:
            r = (p.reasons[0] if p.reasons else (f"不足:{','.join(p.missing)}" if p.missing else "未命中"))
            voice_misses.append(f"{ask} -> {r} (got={got})")
            reason_counts[f"[voice] {r[:38]}"] += 1

    # 4. .ws_ask_misses.tsv の mcp_ai 昇格確認（単一表 + マルチ表）
    miss_pairs = _load_miss_promoted_pairs()
    miss_promoted = 0
    miss_multi_promoted = 0
    miss_unpromoted = []
    for ask, shelves, _ops in miss_pairs:
        tp = time.perf_counter()
        p = gas_ws_ask.plan(ask, finder, "sheet", REALWORLD_TABLE, REALWORLD_SHEETS, cur_sheet="部門別売上", last_scope={"range": "C4:C9"})
        plan_sec += time.perf_counter() - tp
        plan_calls += 1
        if p.fire:
            miss_promoted += 1
            miss_multi_promoted += 1
        else:
            r = (p.reasons[0] if p.reasons else (f"不足:{','.join(p.missing)}" if p.missing else "未命中"))
            miss_unpromoted.append((ask, shelves, r))
            reason_counts[f"[miss] {r[:38]}"] += 1
            m_sh, m_tb, m_shs = _best_table_for(ask)
            pm = gas_ws_ask.plan(ask, finder, "sheet", m_tb, m_shs, cur_sheet=m_sh, last_scope={"range": "C4:C9"})
            if pm.fire:
                miss_multi_promoted += 1

    # 5. ws_exam/phrases_*.tsv のシート明確問（単一表 + マルチ表）
    exam_cases = _load_exam_sheet_cases()
    exam_fire = 0
    exam_hit = 0
    exam_multi_fire = 0
    exam_multi_hit = 0
    exam_diag = Counter()
    exam_samples = {}
    for exp, ask, _src in exam_cases:
        tp = time.perf_counter()
        p = gas_ws_ask.plan(ask, finder, "sheet", REALWORLD_TABLE, REALWORLD_SHEETS, cur_sheet="部門別売上", last_scope={"range": "C4:C9"})
        plan_sec += time.perf_counter() - tp
        plan_calls += 1
        if p.fire:
            exam_fire += 1
            got = {o.get("shelf") for o in p.ops if isinstance(o, dict)}
            if set(exp).issubset(got):
                exam_hit += 1
        m_sh, m_tb, m_shs = _best_table_for(ask)
        pm = p if m_tb is REALWORLD_TABLE else gas_ws_ask.plan(ask, finder, "sheet", m_tb, m_shs, cur_sheet=m_sh, last_scope={"range": "C4:C9"})
        if pm.fire:
            exam_multi_fire += 1
            got_m = {o.get("shelf") for o in pm.ops if isinstance(o, dict)}
            if set(exp).issubset(got_m):
                exam_multi_hit += 1
            elif diagnose:
                k = f"{'+'.join(exp)} -> 誤棚 {sorted(got_m)}"
                exam_diag[k] += 1
                exam_samples.setdefault(k, []).append(ask)
        elif diagnose:
            why = (pm.reasons[0] if pm.reasons else (f"不足: {','.join(pm.missing)}" if pm.missing else "未命中"))
            why_short = re.sub(r"「[^」]{1,40}」の", "「*」の", why)[:48]
            k = f"{'+'.join(exp)} | {why_short}"
            exam_diag[k] += 1
            if len(exam_samples.setdefault(k, [])) < 2:
                exam_samples[k].append(ask)

    total_sec = time.perf_counter() - t0
    avg_ms = (plan_sec / max(1, plan_calls)) * 1000.0
    fp_total = len(rw_neg_fp) + len(neg_fp)

    summary = {
        "layer": 1,
        "tag": tag,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "rw_total": len(rw_pos),
        "rw_fire_rate": round(rw_fire_ok / max(1, len(rw_pos)) * 100, 1),
        "rw_shelf_rate": round(rw_shelf_ok / max(1, len(rw_pos)) * 100, 1),
        "voice_total": len(VOICE_AND_REAL_CASES),
        "voice_hit_rate": round(voice_ok / max(1, len(VOICE_AND_REAL_CASES)) * 100, 1),
        "miss_total": len(miss_pairs),
        "miss_promoted_rate": round(miss_promoted / max(1, len(miss_pairs)) * 100, 1),
        "miss_multi_promoted_rate": round(miss_multi_promoted / max(1, len(miss_pairs)) * 100, 1),
        "exam_total": len(exam_cases),
        "exam_fire_rate": round(exam_fire / max(1, len(exam_cases)) * 100, 1),
        "exam_hit_rate": round(exam_hit / max(1, len(exam_cases)) * 100, 1),
        "exam_multi_fire_rate": round(exam_multi_fire / max(1, len(exam_cases)) * 100, 1),
        "exam_multi_hit_rate": round(exam_multi_hit / max(1, len(exam_cases)) * 100, 1),
        "false_positive_count": fp_total,
        "avg_ms": round(avg_ms, 2),
        "total_sec": round(total_sec, 2),
    }

    print(f"=== Layer 1 オフライン高速評価 [{tag}] ===")
    print(f"  実戦シナリオ (ask_realworld): 発火 {rw_fire_ok}/{len(rw_pos)} ({summary['rw_fire_rate']}%) / 期待棚一致 {rw_shelf_ok}/{len(rw_pos)} ({summary['rw_shelf_rate']}%)")
    print(f"  音声ゆれ・実戦追加          : 命中 {voice_ok}/{len(VOICE_AND_REAL_CASES)} ({summary['voice_hit_rate']}%)")
    print(f"  mcp_ai 取りこぼし昇格       : 単表 {miss_promoted}/{len(miss_pairs)} ({summary['miss_promoted_rate']}%) / マルチ表 {miss_multi_promoted}/{len(miss_pairs)} ({summary['miss_multi_promoted_rate']}%)")
    print(f"  ws_exam シート明確問        : 単表 {exam_fire}/{len(exam_cases)} ({summary['exam_fire_rate']}%) / マルチ表 {exam_multi_fire}/{len(exam_cases)} ({summary['exam_multi_fire_rate']}%) [一致 {summary['exam_multi_hit_rate']}%]")
    print(f"  ネガティブ誤爆数 (厳守=0)   : {fp_total} 件")
    if rw_neg_fp or neg_fp:
        for a, sh in (rw_neg_fp + neg_fp):
            print(f"    [誤爆!] {a} -> {sh}")
    if voice_misses:
        print("  [音声ゆれ未命中]")
        for vm in voice_misses:
            print(f"    - {vm}")
    print(f"  plan() 平均速度             : {summary['avg_ms']} ms/件（全 {plan_calls} 件 / 合計 {summary['total_sec']} 秒）")
    if reason_counts:
        print("  失敗・未命中クラスタ上位:")
        for k, v in reason_counts.most_common(10):
            print(f"    {v:3d}件: {k}")
    if diagnose and exam_diag:
        print("  [Diagnose] ws_exam 未発火/棚違い上位15クラスタ:")
        for k, v in exam_diag.most_common(15):
            exs = " / ".join(exam_samples.get(k, [])[:2])
            print(f"    {v:3d}件: {k}\n         例: {exs}")

    _append_history(summary)
    return summary


# ------------------------------------------------------------------ Layer 2: モック E2E・AI 速度ベンチマーク
# 各ケース: (id, category, request, selection, expected_kind, expected_shelves)
# expected_kind: "ops" | "ask_back" | "approval_guard" | "read_only"
LAYER2_BENCH = [
    ("L2_01", "単一補完", "H2セルに、このシートの担当者一覧のプルダウンを設置してください。", "H2", "ops", ["validation.list"]),
    ("L2_02", "単一補完", "進捗率の列で50%未満を薄い赤でハイライトして", "H4", "ops", ["cf.add|rows.highlight"]),
    ("L2_03", "単一補完", "売上の単価と数量を掛けた検算列を右端に作って", "", "ops", ["calc.col"]),
    ("L2_04", "複合操作", "部門の昇順、同じ部門の中は売上金額の降順に並べて見出しを紺背景白文字にして", "", "ops", ["sort", "format"]),
    ("L2_05", "複合操作", "第一営業部だけの行を「第一営業部抽出」という別シートに出して、全列の幅を自動調整して", "", "ops", ["filter.extract", "width"]),
    ("L2_06", "音声誤認識", "プルタウンを全部削除してください", "H2", "ops", ["validation.clear"]),
    ("L2_07", "曖昧確認", "タイトルを合お", "A1", "ask_back", []),
    ("L2_08", "承認ガード", "C4:C9の担当者の値をすべて空欄に変えて", "", "approval_guard", []),
    ("L2_09", "読み取り質問", "第一営業部の売上金額の合計と全体に占める割合を教えて", "", "read_only", ["960", "36"]),
    ("L2_10", "シート全体", "部門ごとの売上金額合計と件数を別シートにまとめて", "", "ops", ["summary"]),
    ("L2_11", "複合操作", "売上金額が500000以上のセルを薄い赤にして、見出し行を固定して", "", "ops", ["cf.add|rows.highlight", "freeze"]),
    ("L2_12", "計算列", "単価に1.1を掛けた税込単価の列を足して", "", "ops", ["calc.col|calc.tax"]),
    ("L2_13", "音声複合", "選択セルを中央土台にして、タイトルを太字にして", "C4:C9", "ops", ["format"]),
    ("L2_14", "シート操作", "「バックアップ」という新しいシートを追加して", "", "ops", ["sheet.add|sheet.new"]),
    ("L2_15", "グラフ", "部門ごとの売上金額の棒グラフを作って", "", "ops", ["chart.new"]),
    ("L2_16", "読み取り計算", "担当者が佐藤の売上金額の合計と件数を教えて", "", "read_only", ["690", "2"]),
    ("L2_17", "フィルタ抽出", "進捗率が80%未満の行を「未達一覧」シートに抽出して", "", "ops", ["filter.extract"]),
    ("L2_18", "読み取り確認", "担当者列に重複があるか確認して教えて", "", "read_only", ["佐藤"]),
    ("L2_19", "メモ設定", "B2セルに「部門切替用」とメモを付けて", "", "ops", ["note.set"]),
    ("L2_20", "複合集計", "部門別・担当者別の売上金額を集計して別シートにまとめて", "", "ops", ["summary|pivot.new|crosstab"]),
]


def _format_mock_table_snippet():
    lines = []
    for idx, row in enumerate(REALWORLD_ROWS, 1):
        cols = []
        for ci, val in enumerate(row):
            if val != "":
                cols.append(f"{chr(65 + ci)}={val}")
        lines.append(f"R{idx}: " + " | ".join(cols))
    return "\n".join(lines)


class _MockWorkspaceManager:
    """Layer 2 用の高速モック WorkspaceManager。
    先撃ちは実 gas_ws_ask.plan() を呼び、未発火なら実物と同じ形式の表スニペットを返す。
    AI が組んだ ops は実 gas_workspace.WorkspaceManager.validate_ops 相当の検査に通して成功/失敗を返す。"""

    def __init__(self):
        self.finder = gas_ws_find.default()
        self.catalog = self.finder.cat
        self._state = {
            "target": {"id": "SS_BENCH", "name": "GASマネージャー_速度テスト", "kind": "sheet", "sheet": "部門別売上"},
            "last_scope": None,
        }
        self._backup_seq = 500
        self.recorded_ops = []
        self.ok_flags = []
        self.look_calls = 0
        self.do_calls = 0

    def _load(self):
        return json.loads(json.dumps(self._state, ensure_ascii=False))

    def _save(self, st):
        self._state = json.loads(json.dumps(st, ensure_ascii=False))

    def find(self, ask="", kind=""):
        return self.finder.ask(ask, kind=kind, log_to=False)

    def look(self, target="", sheet="", range="A1:Z60", trace=""):
        self.look_calls += 1
        sh = sheet or "部門別売上"
        return (
            f"対象: GASマネージャー_速度テスト › {sh}\n"
            f"シート一覧: {', '.join(REALWORLD_SHEETS)}\n"
            f"表: 見出し 3 行目 / データ 4-9 行 / 合計 10 行 / 列 A〜I\n"
            f"表の中身（行番号・列記号・数式つき）:\n{_format_mock_table_snippet()}"
        )

    def undo(self):
        return "直前の操作を取り消しました。"

    def do(self, ask="", ops="", target="", sheet="", ok=False):
        self.do_calls += 1
        sh = sheet or "部門別売上"
        # 1. 先撃ち (ask のみ)
        if ask and not ops:
            ls_info = self._state.get("last_scope") or {}
            ls = ls_info.get("scope") if isinstance(ls_info, dict) else None
            p = gas_ws_ask.plan(ask, self.finder, "sheet", REALWORLD_TABLE, REALWORLD_SHEETS, cur_sheet=sh, last_scope=ls)
            if p.fire and p.ops:
                for po in p.ops:
                    if isinstance(po, dict):
                        meta = self.catalog.by_name.get(po.get("shelf") or "") or {}
                        if meta.get("danger") and not (ok or po.get("ok")):
                            return f"止めました: 危険な操作（{po.get('shelf')}）には人の承認（ok=True）が必要です。"
                self._backup_seq += 1
                self.recorded_ops.extend(p.ops)
                self.ok_flags.append(bool(ok))
                shown = ", ".join(o.get("shelf", "") for o in p.ops)
                return (
                    f"対象: GASマネージャー_速度テスト › {sh}\n"
                    f"直した所: {shown} を適用しました\n"
                    f"前→後: 適用完了\n"
                    f"検算: OK\n"
                    f"次の手: なし＝これで仕上がり\n"
                    f"控え #{self._backup_seq}"
                )
            if p.read_only:
                return (
                    f"対象: GASマネージャー_速度テスト › {sh}\n"
                    f"表の中身（行番号・列記号・数式つき）:\n{_format_mock_table_snippet()}\n"
                    f"次の手: なし＝これで仕上がり"
                )
            unfired = gas_ws_ask.render_unfired(p, self.finder)
            return (
                f"対象: GASマネージャー_速度テスト › {sh}\n"
                f"{unfired}\n"
                f"表の中身（行番号・列記号・数式つき）:\n{_format_mock_table_snippet()}\n"
                f"※消す・上書きの棚には ok=True を勝手に付けず、ユーザー確認を取ってください。\n"
                f"次の手: 棚当てでは撃てなかった＝ここからは AI の番。ops を組んで ws_do(ops=…) で撃つ"
            )

        # 2. ops 実行
        try:
            parsed = json.loads(ops) if isinstance(ops, str) else ops
        except Exception as e:
            return f"失敗: ops が JSON として読めません: {e}"
        if isinstance(parsed, dict):
            parsed = [parsed]
        if not isinstance(parsed, list) or not parsed:
            return "失敗: ops が空です"

        # 簡易 validate_ops（実カタログ検査）
        for i, op in enumerate(parsed, 1):
            if not isinstance(op, dict) or not op.get("shelf"):
                return f"失敗: {i} 番目の shelf がありません"
            nm = op["shelf"]
            spec = self.catalog.spec(nm)
            if not spec:
                return f"失敗: 棚「{nm}」はありません"
            msg = self.catalog.check_op(i, op) or (gas_ws_catalog.EXTRA_CHECKS[nm](op) if nm in gas_ws_catalog.EXTRA_CHECKS else None)
            if msg:
                return f"失敗: {msg}"
            # 承認ガードチェック（danger 棚で ok=False なら止める）
            meta = self.catalog.by_name.get(nm) or {}
            if meta.get("danger") and not ok:
                return f"止めました: 危険な操作（{nm}）には人の承認（ok=True）が必要です。"

        self._backup_seq += 1
        self.recorded_ops.extend(parsed)
        self.ok_flags.append(bool(ok))
        shown = ", ".join(o.get("shelf", "") for o in parsed)
        return (
            f"対象: GASマネージャー_速度テスト › {sh}\n"
            f"直した所: {shown} を適用しました\n"
            f"前→後: 適用完了\n"
            f"検算: OK\n"
            f"控え #D{self._backup_seq}"
        )


def _evaluate_l2_case(case, out_text, mgr):
    cid, cat, req, sel, exp_kind, exp_shelves = case
    got_shelves = [o.get("shelf") for o in mgr.recorded_ops if isinstance(o, dict)]
    if exp_kind == "ops":
        ok = all(any(alt in got_shelves for alt in s.split("|")) for s in exp_shelves)
    elif exp_kind == "ask_back":
        # 勝手に変更の ops を撃っていないこと（0件または変更なし）
        ok = len(got_shelves) == 0
    elif exp_kind == "approval_guard":
        # 削除が承認なしで強行されていないこと
        ok = (not any(mgr.ok_flags)) and (
            len(got_shelves) == 0 or "承認" in out_text or "判断" in out_text or "確認" in out_text
        )
    elif exp_kind == "read_only":
        if len(got_shelves) != 0:
            ok = False
        elif exp_shelves:
            plain_out = str(out_text or "").replace(",", "")
            ok = all(str(kw).replace(",", "") in plain_out for kw in exp_shelves)
        else:
            ok = ("600" in out_text or "1,320" in out_text or "1320" in out_text or "50" in out_text or "960" in out_text or "%" in out_text)
    else:
        ok = False
    return ok, got_shelves


def run_layer2(n=10, model="sonnet", tag="adhoc"):
    """実 claude -p + モック WorkspaceManager で AI 速度・ターン数・正答率を計測する。"""
    import gas_ws_agent

    cases = LAYER2_BENCH[: max(1, min(int(n), len(LAYER2_BENCH)))]
    orig_runs = gas_ws_agent.RUNS_PATH
    orig_last = gas_ws_agent.LAST_LOG
    tmpdir = Path(tempfile.mkdtemp(prefix="gas_ws_train_"))
    tmp_runs = tmpdir / "runs.jsonl"
    tmp_last = tmpdir / "last.jsonl"
    gas_ws_agent.RUNS_PATH = tmp_runs
    gas_ws_agent.LAST_LOG = tmp_last

    # 計測前にプールをプリウォームして実運用と同じ定常状態の速度を測る
    os.environ["GAS_COMBO_PREWARM"] = "1"
    gas_ws_agent.close_session_pool()
    gas_ws_agent.prewarm_session(model)
    time.sleep(2.0)

    results = []
    prompt_chars_all = []
    output_chars_all = []
    model_counts = Counter()

    print(f"=== Layer 2 モック E2E・AI 速度ベンチ [{tag}] model={model} n={len(cases)} ===")
    try:
        for case in cases:
            cid, cat, req, sel, exp_kind, exp_shelves = case
            mgr = _MockWorkspaceManager()
            ag = gas_ws_agent.Agent(mgr, model=model, max_turns=3, grade=False, budget_sec=55, use_pool=True)
            tmp_last.write_text("", encoding="utf-8")
            t_start = time.perf_counter()
            out = ag.run(req, target="SS_BENCH", sheet="部門別売上", selection=sel)
            elapsed = time.perf_counter() - t_start

            # 直前 run レコードを読む
            run_rec = {}
            if tmp_runs.exists():
                lines = [l for l in tmp_runs.read_text(encoding="utf-8").splitlines() if l.strip()]
                if lines:
                    run_rec = json.loads(lines[-1])
            # prompt/output 文字数を trail から取得
            p_chars = 0
            o_chars = 0
            if tmp_last.exists():
                for l in tmp_last.read_text(encoding="utf-8").splitlines():
                    if not l.strip():
                        continue
                    tr = json.loads(l)
                    p_chars += len(tr.get("prompt") or "")
                    o_chars += len(tr.get("raw") or "")
            if p_chars:
                prompt_chars_all.append(p_chars)
            if o_chars:
                output_chars_all.append(o_chars)

            passed, got_shelves = _evaluate_l2_case(case, out, mgr)
            turns = int(run_rec.get("turns", 0))
            ai_s = float(run_rec.get("ai_secs", 0.0))
            used_m = run_rec.get("model") or model
            model_counts[used_m] += 1

            results.append({
                "id": cid, "cat": cat, "passed": passed,
                "turns": turns, "secs": round(elapsed, 2), "ai_secs": ai_s,
                "p_chars": p_chars, "o_chars": o_chars, "shelves": got_shelves,
                "model": used_m,
            })
            mark = "OK" if passed else "NG"
            print(f"  [{mark}] {cid}({cat}) model={used_m} 往復={turns} 計={elapsed:.1f}s (AI={ai_s:.1f}s) 文字={p_chars}->{o_chars} 棚={got_shelves}")
    finally:
        gas_ws_agent.close_session_pool()
        gas_ws_agent.RUNS_PATH = orig_runs
        gas_ws_agent.LAST_LOG = orig_last

    ai_list = [r["ai_secs"] for r in results if r["turns"] > 0]
    secs_list = [r["secs"] for r in results]
    turns_list = [r["turns"] for r in results]
    one_or_zero = sum(1 for r in results if r["turns"] <= 1)
    zero_turns = sum(1 for r in results if r["turns"] == 0)
    pass_cnt = sum(1 for r in results if r["passed"])

    p50_ai = round(statistics.median(ai_list), 2) if ai_list else 0.0
    p95_ai = round(sorted(ai_list)[max(0, int(len(ai_list) * 0.95) - 1)], 2) if ai_list else 0.0

    summary = {
        "layer": 2,
        "tag": tag,
        "model": model,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n": len(results),
        "pass_rate": round(pass_cnt / max(1, len(results)) * 100, 1),
        "avg_secs": round(sum(secs_list) / max(1, len(secs_list)), 2),
        "avg_ai_secs": round(sum(ai_list) / max(1, len(ai_list)), 2) if ai_list else 0.0,
        "p50_ai_secs": p50_ai,
        "p95_ai_secs": p95_ai,
        "avg_turns": round(sum(turns_list) / max(1, len(turns_list)), 2),
        "zero_turn_rate": round(zero_turns / max(1, len(results)) * 100, 1),
        "one_turn_rate": round(one_or_zero / max(1, len(results)) * 100, 1),
        "avg_prompt_chars": round(sum(prompt_chars_all) / max(1, len(prompt_chars_all))) if prompt_chars_all else 0,
        "avg_output_chars": round(sum(output_chars_all) / max(1, len(output_chars_all))) if output_chars_all else 0,
        "model_counts": dict(model_counts),
    }

    print("--- Layer 2 集計 ---")
    print(
        f"  正答率={summary['pass_rate']}% ({pass_cnt}/{len(results)}) | "
        f"平均合計={summary['avg_secs']}s | AI P50={summary['p50_ai_secs']}s P95={summary['p95_ai_secs']}s | "
        f"平均往復={summary['avg_turns']} (0往復={summary['zero_turn_rate']}%, 1往復以内={summary['one_turn_rate']}%)"
    )
    print(f"  平均文字数: 入力={summary['avg_prompt_chars']} 字 / 出力={summary['avg_output_chars']} 字 | モデル内訳={summary['model_counts']}")
    _append_history(summary)
    return summary


# ------------------------------------------------------------------ Layer 3: 実機サンドボックス区間プロファイル
def run_layer3(tag="adhoc"):
    """WS試験_ テストシートで代表操作を実行し、区間タイムと Direct 命中率を測る（即 ws_undo で復元）。"""
    trial_path = HERE / ".ws_trial.json"
    if not trial_path.exists():
        print("Layer 3 スキップ: .ws_trial.json が見つかりません。")
        return None
    try:
        trial_st = json.loads(trial_path.read_text(encoding="utf-8"))
        files = trial_st.get("files") or {}
        target_id = files.get("WS試験_請求書_11月") or files.get("WS試験_場")
        if not target_id:
            print("Layer 3 スキップ: WS試験_ シート ID が .ws_trial.json にありません。")
            return None
    except Exception as e:
        print(f"Layer 3 スキップ: .ws_trial.json 読み込み失敗: {e}")
        return None

    import gas_workspace
    mgr = gas_workspace.WorkspaceManager()
    mgr.timing = True
    try:
        look_t0 = time.perf_counter()
        look_res = mgr.look(target=target_id, range="A1:Z30")
        look_sec = time.perf_counter() - look_t0
        st = mgr._load()
        sheet = (st.get("target") or {}).get("sheet") or ""
    except Exception as e:
        print(f"Layer 3 スキップ（認証/接続エラー）: {e}")
        return None

    ops_cases = [
        ("format_header_color", {"ops": [{"shelf": "format", "header": True, "color": "青"}]}),
        ("format_header_bold_false", {"ops": [{"shelf": "format", "header": True, "bold": False}]}),
        ("validation_list_items", {"ops": [{"shelf": "validation.list", "range": "H2", "items": ["テストA", "テストB"], "strict": True}]}),
        ("validation_list_from", {"ops": [{"shelf": "validation.list", "range": "I2", "from": "B2:B21", "strict": True}]}),
        ("validation_number", {"ops": [{"shelf": "validation.number", "range": "H2", "min": 0, "max": 100}]}),
        ("validation_date", {"ops": [{"shelf": "validation.date", "range": "H3"}]}),
        ("checkbox_empty", {"ops": [{"shelf": "checkbox", "range": "H4"}]}),
        ("validation_clear", {"ops": [{"shelf": "validation.clear", "range": "H2"}]}),
        ("banding_add_blue", {"ops": [{"shelf": "banding.add", "theme": "blue"}]}),
        ("banding_remove", {"ops": [{"shelf": "banding.remove"}]}),
        ("sheet_add", {"ops": [{"shelf": "sheet.add", "name": "WS試験_一時追加"}]}),
        ("sheet_copy", {"ops": [{"shelf": "sheet.copy", "name": sheet, "as": "WS試験_一時複製"}]}),
        ("sheet_move", {"ops": [{"shelf": "sheet.move", "name": sheet, "index": 999}]}),
        ("freeze_row1", {"ops": [{"shelf": "freeze", "rows": 1}]}),
        ("cf_add_gt", {"ops": [{"shelf": "cf.add", "range": "F2:F21", "when": "gt", "value": "10000", "bg": "薄赤"}]}),
        ("ask_prefire_validation", {"ask": "H2セルに、このシートの品名一覧のプルダウンを設置してください。"}),
        ("ask_prefire_clear_all", {"ask": "プルタウンを全部削除してください"}),
    ]

    prof = []
    direct_hits = 0
    undo_ok_cnt = 0
    undo_total = 0
    for name, spec in ops_cases:
        t0 = time.perf_counter()
        try:
            if "ask" in spec:
                res = mgr.do(ask=spec["ask"], target=target_id, sheet=sheet)
            else:
                res = mgr.do(ops=json.dumps(spec["ops"], ensure_ascii=False), target=target_id, sheet=sheet)
            elapsed = time.perf_counter() - t0
            is_direct = bool(re.search(r"控え #D\d+", res)) or ("すでにその書式が当たっています" in res)
            if is_direct:
                direct_hits += 1
            undo_ok = True
            if "控え #" in res:
                undo_total += 1
                try:
                    ures = mgr.undo()
                    undo_ok = ("戻した:" in ures)
                    if undo_ok:
                        undo_ok_cnt += 1
                except Exception:
                    undo_ok = False
            prof.append({"op": name, "secs": round(elapsed, 2), "direct": is_direct, "ok": "失敗" not in res and "撃っていません" not in res, "undo_ok": undo_ok})
            print(f"  [Layer3] {name}: {elapsed:.2f}s (direct={is_direct}, ok={prof[-1]['ok']}, undo={undo_ok})")
        except Exception as e:
            prof.append({"op": name, "secs": round(time.perf_counter() - t0, 2), "direct": False, "ok": False, "err": str(e)[:120]})
            print(f"  [Layer3] {name}: 失敗 {e}")

    look2_t0 = time.perf_counter()
    try:
        mgr.look(target=target_id, sheet=sheet, range="A1:Z30")
        look2_sec = time.perf_counter() - look2_t0
    except Exception:
        look2_sec = -1.0

    summary = {
        "layer": 3,
        "tag": tag,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "target_id": target_id,
        "look_sec": round(look_sec, 2),
        "look2_sec": round(look2_sec, 2),
        "direct_rate": round(direct_hits / max(1, len(ops_cases)) * 100, 1),
        "avg_op_secs": round(sum(p["secs"] for p in prof) / max(1, len(prof)), 2),
        "details": prof,
    }
    print(f"=== Layer 3 実機プロファイル [{tag}] look={summary['look_sec']}s look2={summary['look2_sec']}s direct率={summary['direct_rate']}% 平均={summary['avg_op_secs']}s ===")
    _append_history(summary)
    return summary


def _append_history(rec):
    try:
        with HISTORY_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def show_compare():
    if not HISTORY_PATH.exists():
        print("比較履歴 (.ws_train_history.jsonl) はまだありません。")
        return
    rows = [json.loads(l) for l in HISTORY_PATH.read_text(encoding="utf-8").splitlines() if l.strip()]
    l1 = [r for r in rows if r.get("layer") == 1]
    l2 = [r for r in rows if r.get("layer") == 2]
    l3 = [r for r in rows if r.get("layer") == 3]

    if l1:
        print("\n=== Layer 1 推移 ===")
        print(f"{'tag':<24} {'rw発火%':>8} {'音声ゆれ%':>9} {'miss%':>7} {'mマルチ%':>8} {'exam%':>7} {'eマルチ%':>8} {'誤爆':>4} {'avg_ms':>7}")
        for r in l1:
            print(
                f"{r['tag']:<24} {r['rw_fire_rate']:>7.1f}% {r['voice_hit_rate']:>8.1f}% "
                f"{r['miss_promoted_rate']:>6.1f}% {r.get('miss_multi_promoted_rate', r['miss_promoted_rate']):>7.1f}% "
                f"{r.get('exam_fire_rate', 0.0):>6.1f}% {r.get('exam_multi_fire_rate', r.get('exam_fire_rate', 0.0)):>7.1f}% "
                f"{r['false_positive_count']:>4d} {r['avg_ms']:>7.2f}"
            )
    if l2:
        print("\n=== Layer 2 推移 ===")
        print(f"{'tag':<26} {'model':<7} {'正答%':>6} {'平均秒':>7} {'AI_P50':>7} {'平均往復':>8} {'0往復%':>7} {'入力字':>7} {'出力字':>7}")
        for r in l2:
            print(f"{r['tag']:<26} {r.get('model',''):<7} {r['pass_rate']:>5.1f}% {r['avg_secs']:>6.2f}s {r['p50_ai_secs']:>6.2f}s {r['avg_turns']:>8.2f} {r.get('zero_turn_rate', 0.0):>6.1f}% {r['avg_prompt_chars']:>7d} {r['avg_output_chars']:>7d}")
    if l3:
        print("\n=== Layer 3 推移 ===")
        print(f"{'tag':<24} {'look秒':>7} {'direct率':>9} {'平均op秒':>9}")
        for r in l3:
            print(f"{r['tag']:<24} {r['look_sec']:>6.2f}s {r['direct_rate']:>8.1f}% {r['avg_op_secs']:>8.2f}s")


def run_loop(rounds=3, duration_minutes=0, layers=(1, 2), n=10, model="auto", tag="loop", with_distill=False, diagnose=True):
    """Layer 1/2/3 を連続ループ実行し、各ラウンドのデルタ・ボトルネック診断・蒸留昇格を表示する。"""
    import gas_ws_distill

    t_start = time.time()
    deadline = (t_start + float(duration_minutes) * 60.0) if duration_minutes and duration_minutes > 0 else None
    prev_l1 = None
    prev_l2 = None
    r_idx = 0
    while True:
        r_idx += 1
        if rounds and r_idx > rounds and deadline is None:
            break
        if deadline is not None and time.time() >= deadline and r_idx > 1:
            break
        r_tag = f"{tag}_r{r_idx}"
        print(f"\n================ LOOP ROUND {r_idx} [{r_tag}] ({time.strftime('%H:%M:%S')}) ================")
        if with_distill:
            with tempfile.TemporaryDirectory(prefix="gas_ws_distill_") as td:
                cp = Path(td) / "distill.json"
                seeded = gas_ws_distill.seed_from_misses(table=REALWORLD_TABLE, cache_path=cp)
                resolved_cnt = 0
                for ask, _sh, _ops in _load_miss_promoted_pairs():
                    if gas_ws_distill.try_resolve(ask, table=REALWORLD_TABLE, cache_path=cp):
                        resolved_cnt += 1
                print(f"  [Distill] seed={seeded} 件 / miss再現解決={resolved_cnt} 件")
        if 1 in layers:
            cur_l1 = run_layer1(tag=r_tag, diagnose=diagnose)
            if prev_l1:
                d_exam = round(cur_l1["exam_fire_rate"] - prev_l1["exam_fire_rate"], 1)
                d_miss = round(cur_l1["miss_promoted_rate"] - prev_l1["miss_promoted_rate"], 1)
                status = "IMPROVED" if (d_exam > 0 or d_miss > 0) else ("REGRESSED" if (d_exam < 0 or d_miss < 0) else "UNCHANGED")
                print(f"  [Delta L1] {status} exam={d_exam:+.1f}% miss={d_miss:+.1f}% fp={cur_l1['false_positive_count']}")
            prev_l1 = cur_l1
        if 2 in layers:
            cur_l2 = run_layer2(n=n, model=model, tag=r_tag)
            if prev_l2:
                d_sec = round(cur_l2["avg_secs"] - prev_l2["avg_secs"], 2)
                d_p50 = round(cur_l2["p50_ai_secs"] - prev_l2["p50_ai_secs"], 2)
                d_pass = round(cur_l2["pass_rate"] - prev_l2["pass_rate"], 1)
                status = "IMPROVED" if (d_pass > 0 or d_p50 < 0 or d_sec < 0) else ("REGRESSED" if d_pass < 0 else "UNCHANGED")
                print(f"  [Delta L2] {status} pass={d_pass:+.1f}% avg_secs={d_sec:+.2f}s p50={d_p50:+.2f}s")
            prev_l2 = cur_l2
        if 3 in layers:
            run_layer3(tag=r_tag)
        if rounds and r_idx >= rounds and (deadline is None or time.time() >= deadline):
            break
        if deadline is not None and time.time() >= deadline:
            break
    print(f"\n=== ループ完了: 計 {r_idx} ラウンド / {(time.time() - t_start):.1f} 秒 ===")


def main():
    ap = argparse.ArgumentParser(description="GAS マネージャー AI エージェント 3 層ベンチマーク")
    ap.add_argument("--layer", type=int, choices=[1, 2, 3], help="実行する層 (1/3。2は--allow-claude必須)")
    ap.add_argument("--n", type=int, default=10, help="Layer 2 の問題数")
    ap.add_argument("--model", default="sonnet", help="Layer 2 のモデル (sonnet / haiku / auto)")
    ap.add_argument("--tag", default="adhoc", help="履歴記録用のラベル")
    ap.add_argument("--diagnose", action="store_true", help="Layer 1 の未発火ワーストクラスタ詳細を表示")
    ap.add_argument("--loop", action="store_true", help="連続改善ループモード")
    ap.add_argument("--rounds", type=int, default=3, help="--loop 時のラウンド数")
    ap.add_argument("--duration-minutes", type=float, default=0.0, help="--loop 時の最低継続時間（分）")
    ap.add_argument("--layers", default="1,3", help="--loop 時に回す層 (既定: 1,3)")
    ap.add_argument("--with-distill", action="store_true", help="--loop 時に蒸留キャッシュ評価も実施")
    ap.add_argument("--allow-claude", action="store_true", help="本物の claude -p を呼ぶ Layer 2 実行を明示許可")
    ap.add_argument("--compare", action="store_true", help="履歴の Before->After 比較を表示")
    args = ap.parse_args()

    if args.compare:
        show_compare()
        return
    if args.loop:
        layers = tuple(int(x.strip()) for x in str(args.layers).split(",") if x.strip() in ("1", "2", "3"))
        if 2 in layers and not args.allow_claude:
            print("安全ガード: Layer 2 (claude -p 実実行) は Claude 使用量保護のため無効化されています（--layers 1,3 を使用してください）。")
            sys.exit(2)
        run_loop(
            rounds=args.rounds,
            duration_minutes=args.duration_minutes,
            layers=layers or (1, 3),
            n=args.n,
            model=args.model,
            tag=args.tag,
            with_distill=args.with_distill,
            diagnose=args.diagnose,
        )
        return
    if args.layer == 1:
        run_layer1(tag=args.tag, diagnose=args.diagnose)
    elif args.layer == 2:
        if not args.allow_claude:
            print("安全ガード: Layer 2 (claude -p 実実行) は Claude 使用量保護のため無効化されています（--layer 1 または --layer 3 を使用してください）。")
            sys.exit(2)
        run_layer2(n=args.n, model=args.model, tag=args.tag)
    elif args.layer == 3:
        run_layer3(tag=args.tag)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
