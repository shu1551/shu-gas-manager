// GASコンボ サイドパネル：今のタブのスプレッドシートを相手に、操作窓の画面（/exec）を中に開く。
// 窓の番地は py gas.py combo addon が combo_window.json に書く（人ごとに違う）。タブを替えたら相手も替える。
const frame = document.getElementById("combo");
const msg = document.getElementById("msg");
const loading = document.getElementById("loading");
// 窓の中身が届くまで（GAS の返事を待つ間は真っ白になる）、読み込み中を出しておく
let loadingTimer = 0;
let frameReady = false;

function showLoading() {
  loading.style.display = "flex";
  clearTimeout(loadingTimer);
  loadingTimer = setTimeout(hideLoading, 20000);
}
function hideLoading() {
  clearTimeout(loadingTimer);
  loading.style.display = "none";
}
frame.addEventListener("load", () => {
  frameReady = true;
  hideLoading();
});
let curId = "";
let curFileId = "";
let curUrlGid = "";
let lastFrameSource = null;
let lastFrameOrigin = "*";
let lastPushedSheet = "";

function pushSheetToFrame(sheet) {
  const s = String(sheet || "").trim();
  if (!s || s === lastPushedSheet) return;
  lastPushedSheet = s;
  try {
    const tgt = lastFrameSource || (frame && frame.contentWindow);
    if (tgt) tgt.postMessage({ type: "GAS_COMBO_SHEET_PUSH", sheet: s }, lastFrameOrigin || "*");
  } catch (_e) {}
}

async function pushActiveTabSheet(tabId) {
  if (!tabId) return;
  try {
    const r = await chrome.scripting.executeScript({
      target: { tabId },
      func: () => {
        const tabEl = document.querySelector(".docs-sheet-active-tab .docs-sheet-tab-name")
          || document.querySelector(".docs-sheet-tab[aria-selected='true'] .docs-sheet-tab-name")
          || document.querySelector(".docs-sheet-active-tab");
        return tabEl ? String(tabEl.textContent || "").trim() : "";
      },
    });
    const sheet = (r && r[0] && r[0].result) || "";
    if (sheet) pushSheetToFrame(sheet);
  } catch (_e) {}
}

// 拡張のファイル（フォルダの今の中身）の指紋。道具が拡張を直したかを見分ける（自分で入れ直しはしない）
const STAMP_FILES = ["manifest.json", "background.js", "content.js", "direct_bridge.js", "sidepanel.js", "sidepanel.html"];
async function diskStamp() {
  let h = 0;
  for (const f of STAMP_FILES) {
    try {
      const t = await (await fetch(chrome.runtime.getURL(f), { cache: "no-store" })).text();
      for (let i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) | 0;
    } catch (_e) {}
  }
  return String(h);
}

// フォルダの中身が入れたときと違っても、自分で入れ直さない（chrome.runtime.reload）。
// パッケージ化していない拡張は、入れ直しにしくじると Chrome の一覧から消えてしまう（2026-11-25 に起きた）。
// 指紋だけ覚え直す。サイドパネル・シートの中継はページを開き直せば新しい中身で動く。
(async () => {
  try {
    const cur = await diskStamp();
    const { stamp } = await chrome.storage.local.get("stamp");
    if (stamp !== cur) chrome.storage.local.set({ stamp: cur });
  } catch (_e) {}
})();

function show(text) {
  msg.textContent = text;
  msg.style.display = "block";
  frame.style.display = "none";
  hideLoading();
}

async function readWindowCfg() {
  try {
    const res = await fetch(chrome.runtime.getURL("combo_window.json"), { cache: "no-store" });
    if (!res.ok) return { base: "", token: "" };
    const j = await res.json();
    return {
      base: String((j && j.base) || ""),
      token: String((j && j.token) || "")
    };
  } catch (_e) {
    return { base: "", token: "" };
  }
}

async function base() {
  const cfg = await readWindowCfg();
  return cfg.base;
}

function stripDocsTitle(title) {
  return String(title || "").replace(/\s*-\s*Google\s*(スプレッドシート|ドキュメント|Sheets|Docs)\s*$/i, "").trim();
}

async function detectLiveTabState(tabId) {
  if (!tabId) return { sheet: "", range: "" };
  try {
    const r = await chrome.scripting.executeScript({
      target: { tabId },
      func: () => {
        const box = document.querySelector("#t-name-box") || document.querySelector("input.waffle-name-box");
        const rawRange = (box && document.activeElement !== box) ? String(box.value || "").trim() : "";
        const bang = rawRange.lastIndexOf("!");
        const range = (bang >= 0 ? rawRange.slice(bang + 1).trim() : rawRange).toUpperCase();
        const tabEl = document.querySelector(".docs-sheet-active-tab .docs-sheet-tab-name")
          || document.querySelector(".docs-sheet-tab[aria-selected='true'] .docs-sheet-tab-name")
          || document.querySelector(".docs-sheet-active-tab");
        const sheet = tabEl ? String(tabEl.textContent || "").trim() : "";
        return { sheet, range };
      },
    });
    return (r && r[0] && r[0].result) || { sheet: "", range: "" };
  } catch (_e) {
    return { sheet: "", range: "" };
  }
}

let targetAckSeq = 0;
const targetAckWaiters = new Map();

function pushTargetToFrameWithAck(payload) {
  return new Promise((resolve) => {
    const tgt = lastFrameSource;
    if (!tgt) {
      resolve(false);
      return;
    }
    const reqId = "tp_" + (++targetAckSeq);
    const timer = setTimeout(() => {
      targetAckWaiters.delete(reqId);
      resolve(false);
    }, 250);
    targetAckWaiters.set(reqId, () => {
      clearTimeout(timer);
      targetAckWaiters.delete(reqId);
      resolve(true);
    });
    try {
      tgt.postMessage(Object.assign({ type: "GAS_COMBO_TARGET_PUSH", reqId }, payload), lastFrameOrigin || "*");
    } catch (_e) {
      clearTimeout(timer);
      targetAckWaiters.delete(reqId);
      resolve(false);
    }
  });
}

async function probeLocalWindow(token) {
  if (!token) return false;
  try {
    const ac = new AbortController();
    const tid = setTimeout(() => ac.abort(), 250);
    const r = await fetch("http://127.0.0.1:18766/ping", { signal: ac.signal, cache: "no-store" });
    clearTimeout(tid);
    if (r.ok) {
      const j = await r.json();
      return !!(j && j.ok && j.localWindow && j.hasUiCache);
    }
  } catch (_e) {}
  return false;
}

async function refresh() {
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  const u = String((tab && tab.url) || "");
  const m = u.match(/docs\.google\.com\/(spreadsheets|document)\/d\/([\w-]+)/);
  if (!m) { if (!curId) show("スプレッドシートまたはドキュメントのタブで開くと、そのファイルを相手に GASコンボが使えます。"); return; }
  const kind = m[1] === "document" ? "doc" : "sheet";
  const fileId = m[2];
  const sig = kind + ":" + fileId;
  const mg = u.match(/[#?&]gid=([0-9]+)/);
  const gid = mg ? mg[1] : "";
  if (sig === curId) {
    if (kind === "sheet" && gid !== curUrlGid) {
      curUrlGid = gid;
      if (tab && tab.id) pushActiveTabSheet(tab.id);
    }
    return;
  }
  const cfg = await readWindowCfg();
  const b = cfg.base;
  const tok = cfg.token;
  // 既に操作窓が開いていて新方式に対応していれば postMessage で即切替し、未対応なら従来の再読込へ戻す
  if (frameReady && frame.style.display === "block" && lastFrameSource) {
    const live = (kind === "sheet" && tab && tab.id) ? await detectLiveTabState(tab.id) : { sheet: "", range: "" };
    const acked = await pushTargetToFrameWithAck({
      id: fileId,
      kind: kind,
      gid: gid || "",
      name: stripDocsTitle(tab && tab.title),
      sheet: live.sheet || "",
      range: live.range || ""
    });
    if (acked) {
      curId = sig;
      curFileId = fileId;
      curUrlGid = gid;
      lastPushedSheet = live.sheet || "";
      msg.style.display = "none";
      return;
    }
  }
  const canLocal = await probeLocalWindow(tok);
  if (!b && !canLocal) { show("GASコンボの画面の番地がまだありません。AI に「GASコンボを入れて」と頼む（py gas.py combo window）と番地が入るので、その後このサイドパネルを閉じて開き直してください。"); return; }
  curId = sig;
  curFileId = fileId;
  curUrlGid = gid;
  lastPushedSheet = "";
  lastFrameSource = null;
  frameReady = false;
  showLoading();
  if (canLocal) {
    frame.src = "http://127.0.0.1:18766/window?id=" + encodeURIComponent(fileId) +
      "&kind=" + encodeURIComponent(kind) + "&z=1&token=" + encodeURIComponent(tok);
  } else {
    frame.src = b + (b.indexOf("?") >= 0 ? "&" : "?") + "id=" + encodeURIComponent(fileId) + "&kind=" + encodeURIComponent(kind) + "&z=1";
  }
  msg.style.display = "none";
  frame.style.display = "block";
}

// GASコンボの画面から「直した所」へ移る頼みや、今の選択範囲の問い合わせが来たら、今のタブのシートへ渡す
const GOOGLE_SANDBOX_RE = /^https:\/\/[a-z0-9-]+\.googleusercontent\.com$/i;
const LOCAL_WINDOW_ORIGIN = "http://127.0.0.1:18766";
function isAllowedSidepanelOrigin(origin) {
  const o = String(origin || "");
  return o === "https://script.google.com" || o === LOCAL_WINDOW_ORIGIN || GOOGLE_SANDBOX_RE.test(o);
}

// 直結の合い言葉（combo_window.json）。本人の操作窓だけが同じ物を持つ
async function bridgeToken() {
  try {
    const res = await fetch(chrome.runtime.getURL("combo_window.json"), { cache: "no-store" });
    if (!res.ok) return "";
    const j = await res.json();
    return String((j && j.token) || "");
  } catch (_e) {
    return "";
  }
}
const NEEDS_TOKEN = { GAS_COMBO_PING_LOCAL: 1, GAS_COMBO_DIRECT_AI: 1, GAS_COMBO_FETCH_RECORDED_MACROS: 1 };

window.addEventListener("message", async (ev) => {
  const d = ev && ev.data;
  if (!d || !isAllowedSidepanelOrigin(ev.origin)) return;
  if (NEEDS_TOKEN[d.type]) {
    const t = await bridgeToken();
    if (!t || d.token !== t) return;
  }
  const targetOrigin = ev.origin && ev.origin !== "null" ? ev.origin : "*";
  if (ev.source) {
    lastFrameSource = ev.source;
    lastFrameOrigin = targetOrigin;
  }
  if (d.type === "GAS_COMBO_TARGET_PUSH_ACK" && d.reqId && targetAckWaiters.has(d.reqId)) {
    targetAckWaiters.get(d.reqId)();
    return;
  }
  if (d.type === "GAS_COMBO_CACHE_UI" && d.payload) {
    bridgeToken().then((tok) => {
      if (!tok) return;
      fetch("http://127.0.0.1:18766/ui-cache", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Combo-Token": tok },
        body: JSON.stringify(d.payload)
      }).catch(() => {});
    });
    return;
  }
  if (d.type === "GAS_COMBO_PING_LOCAL") {
    const reqId = String(d.reqId || "");
    const replyDone = (obj) => {
      try { ev.source.postMessage(Object.assign({ type: "GAS_COMBO_PING_LOCAL_DONE", reqId, inExtension: true }, obj), targetOrigin); } catch (_e) {}
    };
    try { ev.source.postMessage({ type: "GAS_COMBO_PING_LOCAL_ACK", reqId }, targetOrigin); } catch (_e) {}
    chrome.runtime.sendMessage({ type: "GAS_COMBO_PING_LOCAL_BG" }, (resp) => {
      if (chrome.runtime.lastError) {
        replyDone({ reachable: false, error: String(chrome.runtime.lastError.message || "extension_error") });
        return;
      }
      replyDone(resp || { reachable: false });
    });
    return;
  }
  if (d.type === "GAS_COMBO_DIRECT_AI") {
    const reqId = String(d.reqId || "");
    const payload = d.payload || {};
    const replyDone = (obj) => {
      // obj（裏方の { type: "done", ... }）を先に広げ、宛名の type を後で書く＝答えが「done」の名で捨てられないように
      try { ev.source.postMessage(Object.assign({}, obj, { type: "GAS_COMBO_DIRECT_AI_DONE", reqId, inExtension: true }), targetOrigin); } catch (_e) {}
    };
    const replyProgress = (eventObj) => {
      try { ev.source.postMessage({ type: "GAS_COMBO_DIRECT_AI_PROGRESS", reqId, inExtension: true, event: eventObj }, targetOrigin); } catch (_e) {}
    };
    try { ev.source.postMessage({ type: "GAS_COMBO_DIRECT_AI_ACK", reqId }, targetOrigin); } catch (_e) {}
    if (payload.stream === true && typeof chrome.runtime.connect === "function") {
      let finished = false;
      try {
        const port = chrome.runtime.connect({ name: "GAS_COMBO_DIRECT_STREAM" });
        port.onMessage.addListener((m) => {
          if (!m || finished) return;
          if (m.type === "progress") {
            replyProgress(m.event || {});
          } else if (m.type === "done") {
            finished = true;
            try { port.disconnect(); } catch (_e) {}
            replyDone(m);
          }
        });
        port.onDisconnect.addListener(() => {
          if (!finished) {
            finished = true;
            const errMsg = (chrome.runtime.lastError && chrome.runtime.lastError.message) || "ストリーミング接続が切断されました";
            replyDone({ reachable: false, error: String(errMsg) });
          }
        });
        port.postMessage({ type: "START", payload });
        return;
      } catch (_eConn) {
        if (finished) return;
      }
    }
    chrome.runtime.sendMessage({ type: "GAS_COMBO_DIRECT_AI_BG", payload }, (resp) => {
      if (chrome.runtime.lastError) {
        replyDone({ reachable: false, error: String(chrome.runtime.lastError.message || "extension_error") });
        return;
      }
      replyDone(resp || { reachable: false });
    });
    return;
  }
  if (d.type === "GAS_COMBO_FETCH_RECORDED_MACROS") {
    const reqId = String(d.reqId || "");
    const replyDone = (obj) => {
      try { ev.source.postMessage(Object.assign({ type: "GAS_COMBO_FETCH_RECORDED_DONE", reqId, inExtension: true }, obj), targetOrigin); } catch (_e) {}
    };
    try { ev.source.postMessage({ type: "GAS_COMBO_FETCH_RECORDED_ACK", reqId }, targetOrigin); } catch (_e) {}
    chrome.runtime.sendMessage({ type: "GAS_COMBO_FETCH_RECORDED_BG", payload: d.payload || {} }, (resp) => {
      if (chrome.runtime.lastError) {
        replyDone({ reachable: false, error: String(chrome.runtime.lastError.message || "extension_error") });
        return;
      }
      replyDone(resp || { reachable: false });
    });
    return;
  }
  if (d.type === "GAS_COMBO_GET_SEL") {
    const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    const replySel = (ok, range, sheet) => {
      try { ev.source.postMessage({ type: "GAS_COMBO_GET_SEL_DONE", ok: !!ok, range: range || "", sheet: sheet || "" }, targetOrigin); } catch (_e) {}
    };
    if (!tab || !tab.id) { replySel(false, "", ""); return; }
    chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => {
        const box = document.querySelector("#t-name-box") || document.querySelector("input.waffle-name-box");
        const range = box ? String(box.value || "").trim() : "";
        const tabEl = document.querySelector(".docs-sheet-active-tab .docs-sheet-tab-name")
          || document.querySelector(".docs-sheet-tab[aria-selected='true'] .docs-sheet-tab-name")
          || document.querySelector(".docs-sheet-active-tab");
        const sheet = tabEl ? String(tabEl.textContent || "").trim() : "";
        return { range, sheet };
      },
    }).then((r) => {
      const res = (r && r[0] && r[0].result) || {};
      replySel(!!(res.range || res.sheet), res.range || "", res.sheet || "");
    }).catch(() => replySel(false, "", ""));
    return;
  }
  if (d.type !== "GAS_COMBO_GOTO" || !d.range) return;
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  const reply = (ok, why) => { try { ev.source.postMessage({ type: "GAS_COMBO_GOTO_DONE", ok, why: why || "" }, targetOrigin); } catch (_e) {} };
  if (!tab || !tab.id) { reply(false, "シートのタブが見つかりません"); return; }
  // 拡張を再読み込みした後もシートのタブを開き直さずに効くよう、頼みのたびに差し込んで撃つ
  chrome.scripting.executeScript({
    target: { tabId: tab.id },
    args: [String(d.range)],
    func: (range) => {
      const box = document.querySelector("#t-name-box") || document.querySelector("input.waffle-name-box");
      if (!box) return false;
      box.focus();
      box.value = range;
      box.dispatchEvent(new Event("input", { bubbles: true }));
      for (const type of ["keydown", "keypress", "keyup"]) {
        box.dispatchEvent(new KeyboardEvent(type, { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
      }
      return true;
    },
  }).then((r) => {
    const ok = !!(r && r[0] && r[0].result);
    reply(ok, ok ? "" : "シートの名前ボックスが見つかりません");
  }).catch((e) => reply(false, String((e && e.message) || e)));
});

chrome.runtime.onMessage.addListener((m) => {
  if (m && m.type === "GAS_COMBO_SHEET_CHANGED" && m.sheet && (!curFileId || !m.id || m.id === curFileId)) {
    pushSheetToFrame(m.sheet);
  }
});

chrome.tabs.onActivated.addListener(refresh);
chrome.tabs.onUpdated.addListener((_id, info) => { if (info.url || info.status === "complete") refresh(); });
refresh();
