# -*- coding: utf-8 -*-
"""頼み読み（棚当て）の正本は JS（combo_planner_template.js＝GASコンボが AI なしで実際に走らせる側）。12/4〜

Excel マネージャーと同じ形にする: Excel につながっていれば VBA（コンボ道具.先撃ち候補）を呼び、
無いときだけ Python の写し（vbam_prefire.shelf_pick）で判定する。GAS でも、node があれば JS の ComboPlanner を
常駐の node 1 本で回して答えを使い、node が無い・落ちたときだけ Python の写し（gas_ws_ask._plan_py）で判定する。
写しは node の無い所と試験のために残す。写しと正本の食い違いは test_gas_ws_parity と combo push の点検で止める。

GAS_PLANNER=py で写しに固定できる（食い違いを調べるとき）。
"""

import json
import os
import shutil
import subprocess
import threading

_WORKER_JS = r"""
const vm = require('vm'), rl = require('readline');
let P = null;
const it = rl.createInterface({ input: process.stdin });
it.on('line', (line) => {
  let out;
  try {
    const m = JSON.parse(line);
    if (m.init) {
      const ctx = vm.createContext({});
      vm.runInContext(m.init, ctx);
      P = ctx.ComboPlanner;
      out = { ok: true };
    } else {
      const p = P.plan(m.ask, m.kind, m.table, m.sheets, m.curSheet, m.lastScope);
      out = { ok: true, p: p };
    }
  } catch (e) {
    out = { ok: false, error: (e && e.stack) ? String(e.stack).slice(0, 600) : String(e) };
  }
  process.stdout.write(JSON.stringify(out) + '\n');
});
"""

_lock = threading.Lock()
_proc = None
_src_key = None
_dead = False
_has_node = None


def enabled():
    global _has_node
    if _dead:
        return False
    if (os.environ.get("GAS_PLANNER") or "").lower() == "py":
        return False
    if _has_node is None:
        _has_node = shutil.which("node") is not None
    return _has_node


def _planner_source():
    import gas_ws_combo
    return next(f["source"] for f in gas_ws_combo.build_combo_files() if f["name"] == "ComboPlanner")


def _start():
    global _proc, _src_key
    src = _planner_source()
    p = subprocess.Popen(["node", "-e", _WORKER_JS], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, encoding="utf-8", bufsize=1,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))   # 黒い窓を出さない（12/4）
    p.stdin.write(json.dumps({"init": src}, ensure_ascii=False) + "\n")
    p.stdin.flush()
    r = json.loads(p.stdout.readline() or "{}")
    if not r.get("ok"):
        p.kill()
        raise RuntimeError("ComboPlanner の読み込みに失敗: " + str(r.get("error")))
    _proc, _src_key = p, len(src)


def _ask(msg):
    if _proc is None or _proc.poll() is not None:
        _start()
    _proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
    _proc.stdin.flush()
    line = _proc.stdout.readline()
    if not line:
        raise RuntimeError("node の棚当てが応えません")
    r = json.loads(line)
    if not r.get("ok"):
        raise RuntimeError(r.get("error") or "棚当ての例外")
    return r["p"]


def plan_js(ask, finder, kind="", table=None, sheets=None, cur_sheet="", last_scope=None):
    """JS の ComboPlanner.plan を呼んで gas_ws_ask.Plan に詰め直す。失敗は例外（呼び元が写しに落とす）。"""
    import gas_ws_ask
    with _lock:
        d = _ask({"ask": ask, "kind": kind or "", "table": table, "sheets": list(sheets or []),
                  "curSheet": cur_sheet or "", "lastScope": last_scope})
    p = gas_ws_ask.Plan()
    p.ops = d.get("ops") or []
    p.fire = bool(d.get("fire"))
    p.read_only = bool(d.get("readOnly"))
    p.choices = d.get("choices") or []
    p.reasons = d.get("reasons") or []
    p.missing = d.get("missing") or []
    p.guide = d.get("guide") or []
    by_name = {s["name"]: s for s in finder.cat.shelves} if finder is not None else {}
    names = [(c.get("name") if isinstance(c, dict) else c) for c in (d.get("cards") or [])]
    p.cards = [by_name[n] for n in names if n in by_name]
    p.source = "js"
    return p


def reset():
    """棚の元を直した後に、次の頼みで JS を読み直させる（常駐の node を畳む）。"""
    global _proc, _has_node
    with _lock:
        if _proc is not None:
            try:
                _proc.kill()
            except Exception:
                pass
        _proc = None
        _has_node = None


def mark_dead():
    global _dead
    _dead = True
