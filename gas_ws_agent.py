# -*- coding: utf-8 -*-
"""
gas_ws_agent.py - 頼みの文 1 つを道具が回す脳（Excel マネージャーの agent の写し・2026-11-27）

輪: 材料（ws_look・ブック全体の健診）→ 先撃ち（ws_do(ask)＝棚当て・汚れの直し・残り・次の手）
    → AI に聞く（JSON 1 個: やることの一覧・手・done・報告）→ 道具が撃つ（look / trace / find / do / undo）
    → 結果を AI に返す …（max_turns まで）→ 関所 → 報告
関所: (0) 落とし物＝一覧に「未」が残ったままの done は受け付けない
      (1) 仕上げ検査＝撃った手の返事に ⚠（検算の食い違い・新しいエラー）が残ったままの done は受け付けない
      (2) 採点＝別の会話の AI に、頼み・道具が読み直した現物・報告だけを渡し、満たしていない点を挙げさせる（no_grade で止める）
人の値を消す・上書きする手（ok=True）は、頼みに承認の言葉があるときだけ通す。無ければ ok を外して撃ち、止まった物は
【人に判断してほしいこと】に並べる。台帳は .ws_agent_runs.jsonl（1 走行 1 行）。
"""
import atexit
import json
import os
import re
import shutil
import subprocess
import threading
import queue
import time
from pathlib import Path

import ws_window_ai

HERE = Path(__file__).resolve().parent
RUNS_PATH = HERE / ".ws_agent_runs.jsonl"
LAST_LOG = HERE / ".ws_agent_last.jsonl"     # 直前の走行の往復の全文
DEFAULT_MODEL = "sonnet"
# 込み入った頼みでよく使う棚（札に必ず載せる）。名前の無い物は道具が落とす
CORE_SHELVES = ("calc.col", "calc.if", "total", "write", "format", "cf.add", "sort", "filter", "summary", "seiri")
AI_TIMEOUT = 180
OUT_CAP = 3500

APPROVAL_RE = re.compile(r"消してよい|消していい|削除してよい|削除していい|置き換えてよい|置き換えていい|上書きしてよい|上書きしていい|"
                         r"消して|削除して|取り除いて|クリアして|"
                         r"(?:上書き|消|削除|置き換え|変更|書き換え)して(?:も)?(?:OK|ok|ＯＫ|オーケー|大丈夫|構いません|かまいません|問題ありません)")
_LONG_FORMULA_RE = re.compile(r"\{=([^}\n]{101,})\}")


def _compact_prefire_formulas(text):
    """100文字超の {=数式} を先頭60文字+… へ短縮し、プロンプト文字数を削減する。"""
    s = str(text or "")
    if "{=" not in s:
        return s
    return _LONG_FORMULA_RE.sub(lambda m: "{=" + m.group(1)[:60] + "…}", s)

SYSTEM_PROMPT = (
    "あなたは Google スプレッドシートを直す AI エージェントの頭です。道具（GAS マネージャー）が材料を集め、あなたの手を撃ち、結果を返します。\n"
    "必ず有効な JSON オブジェクト 1 個だけを返してください（説明文や ``` は付けない）。形:\n"
    '{"plan":[{"item":"やること","state":"済|未"}],'
    '"actions":[{"type":"look","sheet":"シート","range":"A1:Z60"}|{"type":"trace","cell":"シート!A1"}|{"type":"find","ask":"語"}|'
    '{"type":"do","sheet":"シート","ops":[{"shelf":"棚",...}],"ok":false}|{"type":"undo"}],'
    '"done":true,"report":"使う人への完了返事（2〜3行）","ask_human":["人に判断してほしいこと"]}\n'
    "決まり:\n"
    "1. 頼みを分けて plan に並べる（各 15 字以内で簡潔に）。手の無い頼みを黙って落とさない。できない物は report に「できなかったこと」と人がやるなら何をするかを書く。\n"
    "2. 先撃ち（道具が棚当てで撃った結果）の「次の手」に従う。「なし」なら手を足さずに done で報告してよい。\n"
    "3. 手を組むときは、列名・値・範囲を材料の実物から取る（頼みの言葉を値にしない）。do には sheet を必ず書く。"
    "棚に無い設定は shelf=api（Sheets API の batchUpdate の requests）、棚にも api にも無い手は shelf=script（Apps Script の本文・ss と sheet が使える）。\n"
    "4. 撃った後に ⚠ や失敗が返ったら直すか undo して組み直す。候補棚に無い物は {\"type\":\"find\",\"ask\":\"語\"} で探す。\n"
    "5. 人の値を消す・上書きする手の ok は、道具が承認の有無で決める。承認の言葉が『なし』のときは消す・上書きの棚（clear.* や *.delete 等）を撃たず、1 手目で plan: []・actions: []・done: true・ask_human: [確認事項] で返す。\n"
    "6. どちらを残す・どれが正しい等、人の判断が要る物は撃たずに plan: []・actions: []・done: true・ask_human: [...] で返す。\n"
    "7. 1 回で終わる操作は必ず 1 手目から actions と done: true を同時に返すこと"
    "（エラー・止めました・⚠ が出たときは道具が自動で差し戻すため、結果確認だけのために done: false にしない）。"
    "1 手完了の do は {\"actions\":[...],\"done\":true} だけでもよい（plan・report 省略可。道具が実行結果から自動生成する）。"
    "plan の state は、この返事の actions で済む項目を「済」にする（撃った結果を見るためだけに「未」で残さない＝往復が 1 回むだに増える）。"
    "読む（look・trace）が要るときは、同じ返事で読める物を全部まとめて読む。"
    "確認や質問だけで手を撃たないときは plan: []・actions: []・done: true で 1 回で返す（report に簡潔に書く）。\n"
    "8. 読むだけの問い・確認返し・複合まとめの report は要点だけ 1〜3 行（番地・検算の数・気づき）。"
)

GRADE_PROMPT = (
    "あなたはスプレッドシートの仕事の採点係です。頼み・道具が読み直した今の現物・担当者の報告だけを見て、"
    "頼みのうち満たしていない点を挙げてください。必ず JSON 1 個だけ: {\"unmet\":[\"満たしていない点\"]}（全部満たしていれば空の配列）。"
    "人の判断を待つと報告に書いてある物・頼みに無い物は挙げない。"
)


class _Session(ws_window_ai._HeadlessClaudeSession):
    """claude -p の常駐会話（system prompt だけ替える）"""
    MAX_TURNS = 30

    def __init__(self, model, system_prompt):
        super().__init__(model=model)
        self.system_prompt = system_prompt

    def start(self):
        if self.alive():
            return
        exe = shutil.which("claude")
        if not exe:
            raise RuntimeError("claude コマンドが見つかりません（Claude Code をインストールしてログインしてください）。")
        cmd = [exe] + ws_window_ai._CC_ARGS + ["--model", self.model, "--system-prompt", self.system_prompt]
        kw = {"cwd": ws_window_ai._neutral_cwd(), "stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        self.err = []
        self.lines = queue.Queue()
        self.turns = 0
        self.last_rec = {}
        self.last_used_at = time.monotonic()
        self.proc = subprocess.Popen(cmd, **kw)
        threading.Thread(target=self._pump, args=(self.proc.stdout, self.lines), daemon=True).start()
        threading.Thread(target=self._pump, args=(self.proc.stderr, None), daemon=True).start()


class _SessionPool:
    """未使用の _Session をプリウォーム待機させ（haiku は最大 2 本・その他 1 本）、使い終わったセッションを非同期クローズする。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._ready = {}
        self._extra_ready = {}
        self._warming = set()
        self._warm_events = {}

    @staticmethod
    def _prewarm_enabled():
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return False
        if os.environ.get("GAS_COMBO_PREWARM", "1").strip().lower() in ("0", "false", "no"):
            return False
        return bool(shutil.which("claude"))

    def _pop_ready_locked(self, key):
        sess = self._ready.pop(key, None)
        if sess is not None:
            return sess
        extra = self._extra_ready.get(key)
        if extra:
            sess = extra.pop(0)
            if not extra:
                self._extra_ready.pop(key, None)
            return sess
        return None

    def _ready_count_locked(self, key):
        cnt = 1 if (key in self._ready and self._ready[key] is not None) else 0
        cnt += len(self._extra_ready.get(key) or ())
        return cnt

    def acquire(self, model, system_prompt):
        key = (model, system_prompt)
        wait_ev = None
        with self._lock:
            sess = self._pop_ready_locked(key)
            if sess is None and key in self._warming:
                wait_ev = self._warm_events.get(key)
        if sess is None and wait_ev is not None:
            wait_ev.wait(timeout=1.5)
            with self._lock:
                sess = self._pop_ready_locked(key)
        if sess is not None:
            age = (time.monotonic() - sess.last_used_at) if sess.last_used_at > 0 else 0.0
            if sess.alive() and sess.turns == 0 and age < _Session.IDLE_TTL_SEC:
                return sess
            self.close_async(sess)
        return _Session(model, system_prompt)

    def prewarm(self, model, system_prompt):
        if not self._prewarm_enabled():
            return
        key = (model, system_prompt)
        cap = 2 if str(model or "").lower() == "haiku" else 1
        with self._lock:
            existing = self._ready.get(key)
            if existing is not None and not (existing.alive() and existing.turns == 0):
                self._ready.pop(key, None)
                self.close_async(existing)
            if self._ready_count_locked(key) >= cap:
                return
            if key in self._warming:
                return
            self._warming.add(key)
            ev = threading.Event()
            self._warm_events[key] = ev

        def _worker():
            sess = None
            sess_ok = False
            try:
                sess = _Session(model, system_prompt)
                sess.start()
                sess_ok = True
                with self._lock:
                    prev = self._ready.get(key)
                    if prev is None or not prev.alive():
                        self._ready[key] = sess
                        sess = None
                    elif len(self._extra_ready.get(key) or ()) < (cap - 1):
                        self._extra_ready.setdefault(key, []).append(sess)
                        sess = None
            except Exception:
                pass
            finally:
                if sess is not None:
                    try:
                        sess.close()
                    except Exception:
                        pass
                need_chain = False
                with self._lock:
                    self._warming.discard(key)
                    cur_ev = self._warm_events.pop(key, None)
                    if cur_ev is not None:
                        cur_ev.set()
                    if sess_ok and self._prewarm_enabled() and self._ready_count_locked(key) < cap:
                        need_chain = True
                if need_chain:
                    self.prewarm(model, system_prompt)

        threading.Thread(target=_worker, daemon=True).start()

    @staticmethod
    def close_async(sess):
        if sess is None:
            return
        threading.Thread(target=sess.close, daemon=True).start()

    def close_all(self):
        with self._lock:
            items = list(self._ready.values())
            for lst in self._extra_ready.values():
                items.extend(lst)
            self._ready.clear()
            self._extra_ready.clear()
        for sess in items:
            try:
                sess.close()
            except Exception:
                pass


_SESSION_POOL = _SessionPool()


def prewarm_session(model=DEFAULT_MODEL, system_prompt=SYSTEM_PROMPT):
    """指定モデル・プロンプトの未使用 Claude セッションをバックグラウンドで 1 本待機させる。auto 時は haiku/sonnet 両方を温める。"""
    m = (model or DEFAULT_MODEL).strip().lower()
    if m == "auto":
        _SESSION_POOL.prewarm("haiku", system_prompt)
        _SESSION_POOL.prewarm("sonnet", system_prompt)
        return
    _SESSION_POOL.prewarm(model or DEFAULT_MODEL, system_prompt)


_COMPLEX_MODEL_RE = re.compile(
    r"スクリプト|Apps\s*Script|api|batchUpdate|クロス集計|ピボット|突合|突き合わせ|別シート.*集計|集計.*別シート|"
    r"条件付き書式.*(?:かつ|または|と)|グラフ|合お|適当|いい感じ|どちら|どれ",
    re.IGNORECASE,
)


def choose_model(request, prefire="", turn=1):
    """auto モード時に依頼文と先撃ち状況から haiku（高速）と sonnet（精密）を振り分ける。"""
    if int(turn or 1) >= 2:
        return "sonnet"
    req = str(request or "").strip()
    pf = str(prefire or "")
    # 曖昧確認や「当たる棚がありません」系、複合節・難題は sonnet
    if "当たる棚がありません" in pf or "人にしか分かりません" in pf:
        return "sonnet"
    if _COMPLEX_MODEL_RE.search(req):
        return "sonnet"
    if len(re.findall(r"[、,。\n]|それから|ついでに|そのあと|その後", req)) >= 2:
        return "sonnet"
    # 単シートの読み取り質問（先撃ちで中身取得済み）は haiku で高速応答
    if "次の手: なし＝これで仕上がり" in pf and ("表の中身" in pf or "中身（行番号" in pf):
        return "haiku"
    if "候補の札:" in pf or "組みかけ:" in pf or "棚の候補" in pf or "不足:" in pf:
        return "haiku"
    return "sonnet"


def close_session_pool():
    """待機中のプリウォーム済みセッションをすべて終了する"""
    _SESSION_POOL.close_all()


atexit.register(close_session_pool)


def _summarize_prefire_report(prefire):
    """先撃ち完了時の結果テキストからユーザー向け報告の要点を抽出する"""
    keep = []
    for raw in str(prefire or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(("---", "次の手:", "控え #", "控え:")):
            continue
        keep.append(line)
        if len(keep) >= 6:
            break
    return "\n".join(keep) if keep else "先撃ちで処理を完了しました。"


_PENDING_REPORT_RE = re.compile(
    r"(?:撃つ|確認してから報告|確認して報告|操作を組みました|手を組みました|実行します|試します)(?:する)?[。．.]?"
)


def _summarize_action_report(outs, ai_report):
    """純粋 do/undo が 1 手で完了した際の報告を整形する（未完了調なら道具の実行結果を優先）"""
    rep = str(ai_report or "").strip()
    if rep and not _PENDING_REPORT_RE.search(rep):
        return rep
    keep = []
    for out in outs or []:
        for raw in str(out).splitlines():
            line = raw.strip()
            if not line or line.startswith(("▼ ", "対象:", "https://", "---", "次の手:", "控え")):
                continue
            if line.startswith(("直した所:", "前→後:", "検算:", "気づき:", "止めました:")):
                keep.append(line)
    if keep:
        return "\n".join(keep[:6])
    return rep or "処理を実行して完了しました。"


def _cap(s, n=OUT_CAP):
    s = str(s or "")
    return s if len(s) <= n else s[:n] + f"\n…（{len(s) - n} 字を省略）"


def _parse(raw):
    t = ws_window_ai._strip_json_fence(raw)
    d = json.loads(t)
    if isinstance(d, list):                       # ops の配列だけが来た
        d = {"actions": [{"type": "do", "ops": d}]}
    if not isinstance(d, dict):
        raise ValueError("JSON オブジェクトではありません")
    # 形のゆれを吸う（棚の札の例に引かれて ws_do の形で返すことがある・11/27 実測で 4 往復とも）
    if not d.get("actions"):
        a = None
        if isinstance(d.get("args"), dict) and (d.get("tool") or "").endswith(("do", "look", "undo", "find")):
            a = dict(d["args"], type=str(d["tool"]).replace("ws_", ""))
        elif d.get("ops"):
            a = {"type": "do", "sheet": d.get("sheet", ""), "ops": d["ops"], "ok": d.get("ok", False)}
        elif d.get("shelf"):
            a = {"type": "do", "sheet": d.get("sheet", ""), "ops": [{k: v for k, v in d.items() if k != "sheet"}]}
        if a:
            if a.get("type") == "do" and not isinstance(a.get("ops"), list):
                a["ops"] = [a.get("ops")] if a.get("ops") else []
            d["actions"] = [a]
    if not d.get("report"):
        for alt_k in ("reply", "message", "answer", "text"):
            v = d.get(alt_k)
            if isinstance(v, str) and v.strip():
                d["report"] = v.strip()
                break
    d.setdefault("plan", [])
    d.setdefault("actions", [])
    return d


def _open_items(plan):
    return [p.get("item") for p in (plan or []) if isinstance(p, dict) and str(p.get("state") or "") != "済"]


class Agent:
    def __init__(self, mgr, model=DEFAULT_MODEL, max_turns=4, grade=True, budget_sec=None,
                 grade_model="haiku", use_pool=True, on_event=None):
        self.mgr = mgr
        self.model = model or DEFAULT_MODEL
        self.max_turns = max(1, int(max_turns or 4))
        self.grade = grade
        self.budget_sec = budget_sec       # 待てる秒（サイドバーは拡張が 65 秒で切るので 55 秒）。None は上限なし
        self.grade_model = grade_model or "haiku"
        self.use_pool = bool(use_pool)
        self.on_event = on_event if callable(on_event) else None   # サイドバーに「今どこ」を出す（流しの道だけ）

    def _say(self, msg):
        if self.on_event:
            try:
                self.on_event({"type": "status", "message": msg})
            except Exception:
                pass

    # ------------------------------------------------------------ 手を撃つ
    def _act(self, a, target, approved, log):
        typ = str(a.get("type") or "")
        if typ == "look":
            return self.mgr.look(target=target, sheet=a.get("sheet") or "", range=a.get("range") or "A1:Z60")
        if typ == "trace":
            return self.mgr.look(target=target, trace=a.get("cell") or "")
        if typ == "find":
            # AI が ask でなく query・q・text に書いてくることがある（12/2 これで棚の分類一覧しか返らず往復を 3 回むだにした）
            return self.mgr.find(ask=a.get("ask") or a.get("query") or a.get("q") or a.get("text") or "")
        if typ == "undo":
            out = self.mgr.undo()
            log["undo"] += 1
            return out
        if typ == "do":
            ops = a.get("ops") or []
            ops = ops if isinstance(ops, list) else [ops]
            want_ok = bool(a.get("ok")) or any(isinstance(o, dict) and o.get("ok") for o in ops)
            ok = want_ok and approved
            if want_ok and not approved:
                ops = [{k: v for k, v in o.items() if k != "ok"} if isinstance(o, dict) else o for o in ops]
                log["ok_stripped"] += 1
            out = self.mgr.do(ops=json.dumps(ops, ensure_ascii=False), target=target, sheet=a.get("sheet") or "", ok=ok)
            log["do"] += 1
            log["last_ops"] = ops
            m = re.search(r"控え #(\w+)", out)
            if m:
                log["backups"].append(m.group(1))
            for ln in out.splitlines():
                if ln.startswith("直した所"):
                    log["changed"].append(ln[len("直した所: "):] if ln.startswith("直した所: ") else ln)
            return out
        return f"（知らない手「{typ}」は撃っていません。type は look / trace / find / do / undo）"

    # ------------------------------------------------------------ 輪
    def run(self, request, target="", sheet="", selection=""):
        t0 = time.time()
        ai_sec = tool_sec = 0.0
        approved = bool(APPROVAL_RE.search(request or ""))
        log = {"do": 0, "undo": 0, "ok_stripped": 0, "backups": [], "changed": [], "last_ops": None}
        gates = {"落とし物": 0, "仕上げ検査": 0, "採点": 0}
        selection = str(selection or "").strip().upper()

        tt = time.time()
        # 1手目は先撃ち（ws_do(ask)）から入る。読むだけ・撃っていませんのときは prefire 内に表の中身と健診が入るため、
        # 最初の重複 look は省き、先撃ちがシートを書き換えた（控えができた）あとだけ最新のシートを look して材料にする。
        if sheet and target:
            st0 = self.mgr._load()
            t0_cur = st0.get("target") or {}
            if t0_cur.get("id") == target and t0_cur.get("sheet") != sheet:
                t0_cur["sheet"] = sheet
                self.mgr._save(st0)
        # 頼んだ時点の選択セルを「ここ・選択セル」にする（無いと先撃ちが前に撃った範囲を「ここ」と取り違える）
        if selection and target:
            try:
                import gas_ws_ask
                sc = gas_ws_ask.parse_selection_scope(selection)
                if sc:
                    st1 = self.mgr._load()
                    st1["last_scope"] = {"id": target, "sheet": sheet or "", "scope": sc, "selection": selection}
                    self.mgr._save(st1)
            except Exception:
                pass
        self._say("棚当てで撃てるか見ています…")
        try:
            prefire = self.mgr.do(ask=request, target=target, ok=approved, sheet=sheet)
        except Exception as e:
            prefire = f"（先撃ちは撃てませんでした: {e}）"
        st = self.mgr._load()
        tgt = st.get("target") or {}
        sheet = sheet or tgt.get("sheet") or ""
        target = tgt.get("id") or target
        m = re.search(r"控え #(\w+)", prefire)
        if m:
            log["backups"].append(m.group(1))
        for ln in prefire.splitlines():
            if ln.startswith("直した所: "):
                log["changed"].append(ln[len("直した所: "):])

        prefire_fast_done = (
            "次の手: なし＝これで仕上がり" in prefire
            and "⚠" not in prefire
            and bool(log["backups"] or log["changed"])
        )
        prefire_stopped_approval = (
            not approved
            and prefire.startswith("止めました:")
            and ("人の承認" in prefire or "承認" in prefire)
        )
        turns, parsed, last_outs, report, ask_human = 0, None, [], "", []
        trail = []                                   # 往復の全文（検分の材料・Excel の _last_agent_log.jsonl と同じ）

        if prefire.startswith("[道具の答え]"):
            # 読むだけの問いに道具が表の値から答えた → AI に回さずそのまま返す（12/3）
            tool_sec += time.time() - tt
            parsed = {"done": True}
            report = prefire.split("\n", 1)[1].strip() if "\n" in prefire else prefire
        elif prefire_fast_done:
            tool_sec += time.time() - tt
            parsed = {"done": True}
            report = _summarize_prefire_report(prefire)
        elif prefire_stopped_approval:
            tool_sec += time.time() - tt
            parsed = {"done": True}
            ask_human = ["消す・上書きの操作を実行してよいか確認してください"]
            report = prefire.strip()
        else:
            if ("中身（行番号・列記号・数式つき）:" in prefire or "表の中身（行番号・列記号・数式つき）:" in prefire) and not m:
                material = ""
            else:
                material = self.mgr.look(target=target, sheet=sheet, range="A1:Z60")
            try:
                import gas_ws_find
                if "次の手: なし＝これで仕上がり" in prefire:
                    cards = ""
                else:
                    has_inline_cards = "候補の札:" in prefire or "棚の候補" in prefire
                    cards = gas_ws_find.build_ai_shelf_prompt(
                        self.mgr.finder,
                        request,
                        kind="sheet",
                        detail_limit=500,
                        top_args=6 if has_inline_cards else 10,
                        priority_names=CORE_SHELVES,
                        include_all=False,
                        include_detail=(not has_inline_cards),
                    )
                    # 棚の名前を全部 1 行で添える（札に無い棚を「無い」と思い込んで find を 3 往復した・12/2）
                    all_nm = [x["name"] for x in self.mgr.finder.cat.shelves if x.get("searchable", True) and x.get("kind") in ("sheet", "", None)]
                    if all_nm:
                        cards += "\n【棚の名前（全部。引数が分からなければ find で札を見る）】\n" + " ".join(all_nm)[:2200]
            except Exception:
                cards = ""
            tool_sec += time.time() - tt

            run_model = choose_model(request, prefire, turn=1) if str(self.model).lower() == "auto" else self.model
            sess = _SESSION_POOL.acquire(run_model, SYSTEM_PROMPT) if self.use_pool else _Session(run_model, SYSTEM_PROMPT)
            sel_line = (f"【選択中のセル】シート「{sheet}」の {selection}（頼みの「ここ・選択セル・選択範囲」はこの範囲）\n\n"
                        if selection else "")
            mat_block = (f"【材料（ws_look・シート「{sheet}」）】\n"
                         f"{_cap(_compact_prefire_formulas(material), 4000)}\n\n" if material else "")
            cards_cap = 3400 if ("候補の札:" in prefire or "棚の候補" in prefire) else 3800
            cards_block = f"{_cap(cards, cards_cap)}\n\n" if cards else ""
            is_readonly_pf = ("次の手: なし＝これで仕上がり" in prefire and not cards)
            tail_inst = (
                "返事は決まりの JSON 1 個のみ。変更不要なら actions:[]・done:true・report で簡潔に答える。"
                if is_readonly_pf
                else "返事は決まりの JSON 1 個のみ。棚の手は actions の {\"type\":\"do\",\"sheet\":…,\"ops\":[…]} に入れる。"
            )
            prompt = (f"【頼み】\n{request}\n\n{sel_line}【承認の言葉】{'あり（消す・上書きの ok を通す）' if approved else 'なし（消す・上書きは止まる）'}\n\n"
                      f"{mat_block}"
                      f"【先撃ち（道具が棚当てで撃った結果）】\n{_cap(_compact_prefire_formulas(prefire))}\n\n{cards_block}"
                      f"{tail_inst}")
            try:
                while turns < self.max_turns + 2:          # 関所の差し戻しは別枠（2 回まで）
                    left = None if self.budget_sec is None else self.budget_sec - (time.time() - t0)
                    if left is not None and left < 12:
                        report = (parsed or {}).get("report") or "（待てる時間の中で終わりませんでした。ここまでにやったことは下の「変わった所」。続きは同じ頼みをもう一度）"
                        break
                    turns += 1
                    self._say(f"AI が次の手を考えています（{turns} 往復目）…")
                    ta = time.time()
                    try:
                        raw = sess.ask(prompt, timeout=AI_TIMEOUT if left is None else max(10, int(left - 2)))
                    except TimeoutError:
                        ai_sec += time.time() - ta
                        report = (parsed or {}).get("report") or "（AI の返事が待てる時間の中に来ませんでした。ここまでにやったことは下の「変わった所」）"
                        break
                    ai_sec += time.time() - ta
                    trail.append({"turn": turns, "prompt": prompt, "raw": raw})
                    try:
                        parsed = _parse(raw)
                    except Exception as e:
                        prompt = f"返事が JSON として読めませんでした（{e}）。決まりの形の JSON 1 個だけで返してください。"
                        continue
                    # 人への問いを actions に {"type":"ask"} で入れてくることがある＝撃たずに ask_human へ回して返す
                    for a_q in list(parsed.get("actions") or []):
                        if isinstance(a_q, dict) and str(a_q.get("type") or "") in ("ask", "ask_human", "question", "confirm"):
                            q_txt = str(a_q.get("question") or a_q.get("text") or a_q.get("ask") or "").strip()
                            if q_txt:
                                parsed.setdefault("ask_human", []).append(q_txt)
                            parsed["actions"].remove(a_q)
                    if parsed.get("ask_human") and not parsed.get("actions"):
                        parsed["done"] = True
                    ask_human = [x for x in (parsed.get("ask_human") or []) if x]
                    outs, all_ok, act_types = [], True, []
                    tt = time.time()
                    for a in (parsed.get("actions") or [])[:8]:
                        if not isinstance(a, dict):
                            continue
                        act_types.append(str(a.get("type") or ""))
                        self._say({"do": "シートに撃っています…", "look": "表を読んでいます…", "trace": "式をたどっています…",
                                   "find": "棚を探しています…", "undo": "控えから戻しています…"}.get(str(a.get("type") or ""), "手を撃っています…"))
                        try:
                            o = self._act(a, target, approved, log)
                        except Exception as e:
                            o = f"失敗: {e}"
                        if o.startswith(("失敗", "止めました")) or "\n失敗" in o or "⚠" in o:
                            all_ok = False
                        outs.append(f"▼ {a.get('type')} {json.dumps({k: v for k, v in a.items() if k != 'type'}, ensure_ascii=False)[:300]}\n{_cap(o)}")
                    tool_sec += time.time() - tt
                    if outs:
                        last_outs = outs
                    auto_done = (
                        not parsed.get("done")
                        and bool(outs)
                        and all_ok
                        and bool(act_types)
                        and all(t in ("do", "undo") for t in act_types)
                        and not _open_items(parsed.get("plan"))
                        and not ask_human
                    )
                    if parsed.get("done") or auto_done:
                        if outs and not all_ok and any("映していた表全体が #REF!" in o for o in outs):
                            # 式の映しで止めた＝承認の話ではない（ok=True でも撃たない）。止めた文をそのまま返す（12/3）
                            parsed["done"] = True
                            report = str(parsed.get("report") or "").strip() or next(
                                (ln for o in outs for ln in str(o).splitlines() if ln.startswith("止めました:")), "式の映しの範囲なので書かずに止めました。")
                            break
                        if outs and not all_ok and not approved and all("止めました" in o for o in outs):
                            parsed["done"] = True
                            if not ask_human:
                                ask_human = ["消す・上書きの操作を実行してよいか確認してください"]
                            report = str(parsed.get("report") or "").strip() or "承認が必要な操作のため実行を止めました。実行してよいかご指示ください。"
                            break
                        if outs and not all_ok and turns < self.max_turns:
                            if str(self.model).lower() == "auto" and run_model == "haiku":
                                # haiku が失敗・警告を出したら 2 ターン目は sonnet へ自動エスカレーション
                                old_sess = sess
                                run_model = "sonnet"
                                sess = _SESSION_POOL.acquire("sonnet", SYSTEM_PROMPT) if self.use_pool else _Session("sonnet", SYSTEM_PROMPT)
                                if self.use_pool:
                                    _SESSION_POOL.close_async(old_sess)
                                else:
                                    old_sess.close()
                            prompt = ("\n\n".join(outs) + "\n\n失敗または警告がありました。結果を確認して修正するか、"
                                      "人の判断が要る場合は ask_human と report に書いて done: true で返してください。")
                            continue
                        open_items = _open_items(parsed.get("plan"))
                        is_pure_reply = (not outs and bool(parsed.get("done")) and (bool(ask_human) or bool(str(parsed.get("report") or "").strip())))
                        if open_items and not (outs and all_ok) and not is_pure_reply:
                            if gates["落とし物"] < 1:
                                gates["落とし物"] += 1
                                prompt = ("\n\n".join(outs) + "\n\n" if outs else "") + \
                                    "関所(0) 落とし物: 一覧に「未」が残ったまま done です: " + "・".join(map(str, open_items)) + \
                                    "。済ませるか、できない理由を report の「できなかったこと」に書いてから done にしてください。"
                                continue
                        if any("⚠" in o for o in last_outs) and gates["仕上げ検査"] < 1:
                            gates["仕上げ検査"] += 1
                            prompt = "\n\n".join(last_outs) + "\n\n関所(1) 仕上げ検査: 撃った手の返事に ⚠（検算の食い違い・新しいエラー）が残っています。直すか undo して組み直してから done にしてください。"
                            continue
                        # 先撃ち（prefire）1発で「次の手: なし＝これで仕上がり」となり、AIが追加の do を撃たず ⚠ も無いときは
                        # 道具側の検算をすでに通過しているため、別会話AIによる二重採点（_grade）を省く。
                        prefire_finished = ("次の手: なし＝これで仕上がり" in prefire and log["do"] == 0 and "⚠" not in prefire)
                        if (self.grade and not prefire_finished
                                and (self.budget_sec is None or self.budget_sec - (time.time() - t0) > 25)
                                and log["do"] + (1 if log["backups"] else 0) > 0 and gates["採点"] < 1):
                            tg = time.time()
                            grade_left = None if self.budget_sec is None else max(10, int(self.budget_sec - (time.time() - t0) - 2))
                            unmet = self._grade(request, target, sheet, parsed.get("report") or "", timeout=grade_left)
                            ai_sec += time.time() - tg
                            if unmet:
                                gates["採点"] += 1
                                prompt = "関所(2) 採点（別の会話の AI が現物を見た結果）: 頼みのうち満たしていない点: " + " ／ ".join(unmet) + \
                                    "。一覧に「未」で足して済ませるか、人の判断が要る物は ask_human に回してから done にしてください。"
                                continue
                        if auto_done or (outs and all_ok and not str(parsed.get("report") or "").strip()):
                            parsed["done"] = True
                            report = _summarize_action_report(outs, parsed.get("report") or "")
                        else:
                            report = parsed.get("report") or ""
                        break
                    if not outs:
                        rep_txt = str(parsed.get("report") or "").strip()
                        if rep_txt or ask_human:
                            parsed["done"] = True
                            report = rep_txt or "確認が必要です。"
                            break
                    if turns >= self.max_turns + sum(gates.values()):
                        report = parsed.get("report") or "（往復の上限に達しました。ここまでにやったことは下の「変わった所」）"
                        break
                    prompt = ("\n\n".join(outs) + "\n\n結果を読んで、次の JSON を返してください。") if outs else (
                        "返事に actions も done もありませんでした。決まりの形 "
                        '{"plan":[…],"actions":[{"type":"do","sheet":"…","ops":[…]}],"done":false,"report":""} の JSON 1 個で返してください。')
            finally:
                if self.use_pool:
                    _SESSION_POOL.close_async(sess)
                    _SESSION_POOL.prewarm(run_model, SYSTEM_PROMPT)
                else:
                    sess.close()
                try:
                    LAST_LOG.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in trail), encoding="utf-8")
                except Exception:
                    pass

        secs = time.time() - t0
        passed = sum(gates.values())
        verdict = "一発合格" if passed == 0 else "関所で直して合格"
        if (not prefire_fast_done and parsed and parsed.get("done") and log["do"] == 1
                and log["undo"] == 0 and log["ok_stripped"] == 0 and not ask_human and log.get("last_ops")
                and not any("⚠" in o or "失敗" in o or "止めました" in o for o in last_outs)):
            try:
                import gas_ws_distill
                st_d = self.mgr._load() if hasattr(self.mgr, "_load") else {}
                tc_d = (st_d.get("table_cache") or {}) if isinstance(st_d, dict) else {}
                tbl_d = tc_d.get("table") if tc_d.get("id") == target else None
                gas_ws_distill.record_success(request, log["last_ops"], table=tbl_d, sheet=sheet)
            except Exception:
                pass
        used_model = run_model if not (prefire_fast_done or prefire_stopped_approval or prefire.startswith("[道具の答え]")) else self.model
        rec = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "target": target, "sheet": sheet, "request": request,
               "turns": turns, "secs": round(secs, 1), "ai_secs": round(ai_sec, 1), "tool_secs": round(tool_sec, 1),
               "done": bool(parsed and parsed.get("done")), "gates": gates, "backups": log["backups"], "do": log["do"],
               "undo": log["undo"], "model": used_model,
               "path": ("道具の答え" if prefire.startswith("[道具の答え]") else "先撃ち" if (prefire_fast_done or prefire_stopped_approval) else "AI")}
        self.last_rec = rec
        try:
            with RUNS_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
        lines = [f"入口: agent（{used_model}・往復 {turns}・{secs:.1f} 秒＝AI {ai_sec:.1f}・道具 {tool_sec:.1f}）",
                 report.strip() or "（報告なし）"]
        spill_stop = "映していた表全体が #REF!" in report     # 式の映しで止めたときは承認の話ではない（ok=True でも撃たない）
        if ask_human or (log["ok_stripped"] and not spill_stop):
            lines.append("【人に判断してほしいこと】")
            lines += [f"- {x}" for x in ask_human]
            if log["ok_stripped"] and not spill_stop:
                lines.append("- 消す・上書きの手は、頼みに承認の言葉が無いので止めました（「消してよい」と言っていただければ撃ちます）")
        if log["changed"]:
            lines.append("変わった所: " + " ／ ".join(log["changed"][:6]) + (f"（ほか {len(log['changed']) - 6} 件）" if len(log["changed"]) > 6 else ""))
        if log["backups"]:
            lines.append(f"控え: #{'・#'.join(log['backups'])}（新しい順に ws_undo で戻せます）")
        lines.append(f"関所の差し戻し: 落とし物 {gates['落とし物']}・仕上げ検査 {gates['仕上げ検査']}・採点 {gates['採点']} ＝ {verdict}")
        return "\n".join(lines)

    def _grade(self, request, target, sheet, report, timeout=None):
        try:
            now = self.mgr.look(target=target, sheet=sheet, range="A1:Z60")
            g_model = self.grade_model or "haiku"
            g = _SESSION_POOL.acquire(g_model, GRADE_PROMPT) if self.use_pool else _Session(g_model, GRADE_PROMPT)
            try:
                t_out = AI_TIMEOUT if timeout is None else max(10, int(timeout))
                raw = g.ask(f"【頼み】\n{request}\n\n【今の現物】\n{_cap(now, 6000)}\n\n【担当者の報告】\n{report}\n\nJSON 1 個で。", timeout=t_out)
            finally:
                if self.use_pool:
                    _SESSION_POOL.close_async(g)
                else:
                    g.close()
            d = json.loads(ws_window_ai._strip_json_fence(raw))
            return [str(x) for x in (d.get("unmet") or []) if str(x).strip()][:5]
        except Exception:
            return []


def runs(n=20):
    """本番の走行台帳（新しい順）"""
    if not RUNS_PATH.exists():
        return "走行の記録はまだありません。"
    rows = [json.loads(x) for x in RUNS_PATH.read_text(encoding="utf-8").splitlines() if x.strip()][-n:]
    out = []
    for r in reversed(rows):
        g = r.get("gates") or {}
        out.append(f"{r['time']}  {r.get('sheet', '')}  「{r['request'][:30]}」  往復 {r['turns']}・{r['secs']} 秒・"
                   f"{'done' if r.get('done') else '未完'}・関所 {sum(g.values())}・控え {'・'.join(r.get('backups') or []) or 'なし'}")
    return "\n".join(out)
