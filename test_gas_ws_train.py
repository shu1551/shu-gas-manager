#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_gas_ws_train.py - 3 層ベンチマーク基盤（gas_ws_train.py）のスモークテスト
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gas_ws_train


def test_layer1_runs_with_zero_false_positives(tmp_path, monkeypatch):
    """Layer 1 評価がエラーなく完走し、ネガティブ誤爆が 0 件であること"""
    hist = tmp_path / "hist.jsonl"
    monkeypatch.setattr(gas_ws_train, "HISTORY_PATH", hist)

    summary = gas_ws_train.run_layer1(tag="test_l1")
    assert summary["false_positive_count"] == 0
    assert summary["voice_hit_rate"] == 100.0
    assert summary["rw_fire_rate"] == 100.0
    assert hist.exists()
    rows = [json.loads(l) for l in hist.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(rows) == 1 and rows[0]["tag"] == "test_l1"


def test_mock_workspace_manager_and_compare(tmp_path, monkeypatch, capsys):
    """モック WorkspaceManager の先撃ち・承認ガード・--compare 出力が正しく動くこと"""
    mgr = gas_ws_train._MockWorkspaceManager()
    # 1. 先撃ち成功ケース
    out_ok = mgr.do(ask="タイトルの文字の色を青にしてください。")
    assert "次の手: なし＝これで仕上がり" in out_ok
    assert any(o["shelf"] == "format" for o in mgr.recorded_ops)

    # 2. danger 棚は承認なし(ok=False)で止まる
    out_guard = mgr.do(ops=json.dumps([{"shelf": "clear.values", "range": "C4:C9"}]), ok=False)
    assert out_guard.startswith("止めました")

    # 3. 比較表示
    hist = tmp_path / "hist.jsonl"
    hist.write_text(
        json.dumps({"layer": 1, "tag": "r0", "rw_fire_rate": 100.0, "rw_shelf_rate": 98.7,
                    "voice_hit_rate": 37.5, "miss_promoted_rate": 25.0, "false_positive_count": 0, "avg_ms": 0.4}) + "\n"
        + json.dumps({"layer": 2, "tag": "r2", "model": "auto", "pass_rate": 100.0, "avg_secs": 2.7,
                      "p50_ai_secs": 4.9, "avg_turns": 0.8, "one_turn_rate": 70.0,
                      "avg_prompt_chars": 1794, "avg_output_chars": 481}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(gas_ws_train, "HISTORY_PATH", hist)
    gas_ws_train.show_compare()
    captured = capsys.readouterr().out
    assert "Layer 1 推移" in captured and "Layer 2 推移" in captured
