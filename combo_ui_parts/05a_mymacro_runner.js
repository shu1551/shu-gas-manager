  // ---- マイマクロを画面の中で走らせる（GAS を起こさない） ----
  // 純JS正本コア comboMacroRunnerCore() は build_combo_templates.py により ../gas_turbo_core.js から直前に埋め込まれます。

  // Worker の中の入口。読む所は同期の XHR（Worker の中なので画面は止まらない）
  function comboMacroWorkerBoot(makeCore) {
    var core = makeCore();
    self.onmessage = function (ev) {
      var job = (ev && ev.data) || {};
      var io = {
        http: function (method, url, body) {
          var x = new XMLHttpRequest();
          x.open(method, url, false);
          try { x.timeout = 15000; } catch (eT) {}
          x.setRequestHeader("Authorization", "Bearer " + job.token);
          if (body !== undefined) x.setRequestHeader("Content-Type", "application/json");
          x.send(body === undefined ? null : JSON.stringify(body));
          var json = null;
          try { json = JSON.parse(x.responseText); } catch (eJ) {}
          return { status: x.status, json: json };
        }
      };
      var out;
      try { out = core.run(job, io); } catch (e) { out = { kind: "fallback", reason: "走り手の失敗: " + ((e && e.message) || e) }; }
      try { self.postMessage(out); } catch (eP) { self.postMessage({ kind: "fallback", reason: "結果を返せません" }); }
    };
  }

  var macroWorkerUrl = "";
  function getMacroWorkerUrl() {
    if (!macroWorkerUrl) {
      var code = "(" + comboMacroWorkerBoot.toString() + ")(" + comboMacroRunnerCore.toString() + ");";
      macroWorkerUrl = URL.createObjectURL(new Blob([code], { type: "text/javascript" }));
    }
    return macroWorkerUrl;
  }

  // ---- 先読み: 今のシートの中身を実行の前に読んでおき、実行のときの読む往復を省く ----
  // 使ってよいのは「この窓に焦点があるうちに読み始め、その後この窓の外に出ていない・何も書いていない」ものだけ。
  // 窓の外（シートの画面や別のタブ）に出たら、そこで書き換えられたかもしれないので捨てる。
  var MACRO_PRE_TTL = 60000;
  var macroPre = null;          // { key, at, json, pending, waits, blind }
  var macroPreLeftAt = 0;
  var macroPreFields = "";
  function macroPreKey(sheetName) { return String(state.target.id || "") + "\n" + String(sheetName || ""); }
  function macroPreWanted() {
    var cc = state.quick && state.quick.codeCache;
    return !!(cc && typeof cc.src === "string" && cc.src);
  }
  // 捨てるたびに番号を上げ、読み始めたときの番号が今と違う先読みは使わない（実行中や書く前に読み始めた物を確実に外す）
  var macroPreGen = 0;
  function macroPreUsable(p, sheetName) {
    return !!(p && !p.blind && p.gen === macroPreGen && p.key === macroPreKey(sheetName) && p.at > macroPreLeftAt && Date.now() - p.at < MACRO_PRE_TTL);
  }
  function dropMacroPre() { macroPre = null; macroPreGen++; }
  function prefetchMacroSheet(sheetName) {
    if (state.busy) return;
    if (!macroPreWanted() || !sheetName || !state.oauthToken || !state.target.id || state.target.kind !== "sheet" || typeof fetch !== "function") return;
    if (macroPre && macroPre.key === macroPreKey(sheetName) && macroPreUsable(macroPre, sheetName)) return;
    var focused = false;
    try { focused = typeof document !== "undefined" && document.hasFocus && document.hasFocus(); } catch (eF) {}
    if (!macroPreFields) macroPreFields = comboMacroRunnerCore().FIELDS;
    var me = { key: macroPreKey(sheetName), at: Date.now(), gen: macroPreGen, json: null, pending: true, waits: [], blind: !focused };
    macroPre = me;
    var url = "https://sheets.googleapis.com/v4/spreadsheets/" + encodeURIComponent(state.target.id) +
      "?ranges=" + encodeURIComponent("'" + String(sheetName).replace(/'/g, "''") + "'") +
      "&fields=" + encodeURIComponent(macroPreFields);
    fetch(url, { method: "GET", cache: "no-store", headers: { "Authorization": "Bearer " + state.oauthToken } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .catch(function () { return null; })
      .then(function (js) {
        me.pending = false;
        me.json = js || null;
        var ws = me.waits; me.waits = [];
        ws.forEach(function (f) { f(); });
      });
  }
  // 使える先読みを引き取る（読み途中なら届くまで待つ）。使えなければ null
  function grabMacroPre(sheetName) {
    var p = macroPre;
    if (!macroPreUsable(p, sheetName)) return null;
    macroPre = null;
    return function (cb) {
      if (!p.pending) { cb(p.json); return; }
      p.waits.push(function () { cb(p.json); });
    };
  }
  // 何かを始めたら捨て、終わったら読み直す（setBusy・callGas から呼ぶ）
  function macroPreOnBusy(busy) {
    if (busy) { dropMacroPre(); return; }
    setTimeout(function () { if (!state.busy) prefetchMacroSheet(state.curSheet || ""); }, 0);
  }
  if (typeof window !== "undefined" && window.addEventListener) {
    window.addEventListener("blur", function () { macroPreLeftAt = Date.now(); dropMacroPre(); });
    window.addEventListener("focus", function () { if (!state.busy) prefetchMacroSheet(state.curSheet || ""); });
    if (typeof document !== "undefined" && document.addEventListener) {
      document.addEventListener("visibilitychange", function () {
        if (document.hidden) { macroPreLeftAt = Date.now(); dropMacroPre(); }
      });
    }
  }

  // 3 万セル超の大きいシートでも、選んだ所や固定の狭い範囲しか触らないマクロなら、読む範囲（A1）を返す
  function inferLargeSheetPartialRange(item, sheetName) {
    var cc = state.quick && state.quick.codeCache;
    var fnSrc = (cc && cc.map && typeof cc.map[item.name] === "string") ? cc.map[item.name] : "";
    if (!fnSrc) return "";
    if (/\b(getDataRange|getLastRow|getLastColumn|appendRow|getDataRegion|getNextDataCell|getSheetByName|getSheets)\s*\(/.test(fnSrc)) return "";
    var colIdx = function (s) { var n = 0; for (var i = 0; i < s.length; i++) n = n * 26 + (s.charCodeAt(i) - 64); return n - 1; };
    var colStr = function (c0) { var s = "", n = c0 + 1; while (n > 0) { var m = (n - 1) % 26; s = String.fromCharCode(65 + m) + s; n = Math.floor((n - 1) / 26); } return s; };
    var box = null;
    var addRect = function (r1, c1, r2, c2) {
      var a = Math.min(r1, r2), b = Math.min(c1, c2), c = Math.max(r1, r2), d = Math.max(c1, c2);
      if (!box) box = { r1: a, c1: b, r2: c, c2: d };
      else { box.r1 = Math.min(box.r1, a); box.c1 = Math.min(box.c1, b); box.r2 = Math.max(box.r2, c); box.c2 = Math.max(box.c2, d); }
    };
    var addA1 = function (raw) {
      var t = String(raw || "").trim().toUpperCase();
      var bang = t.indexOf("!");
      if (bang >= 0) t = t.slice(bang + 1).trim();
      var m = /^([A-Z]{1,3})(\d+)(?::([A-Z]{1,3})(\d+))?$/.exec(t);
      if (!m) return false;
      addRect(+m[2] - 1, colIdx(m[1]), m[4] ? +m[4] - 1 : +m[2] - 1, m[3] ? colIdx(m[3]) : colIdx(m[1]));
      return true;
    };
    var selRaw = (els.chkSync && els.chkSync.checked) ? String(state.selection || "").trim() : "";
    var parts = (selRaw || "A1").split(/\s*,\s*/).filter(Boolean);
    for (var i = 0; i < parts.length; i++) {
      if (!addA1(parts[i])) return "";
    }
    var reStr = /\.getRange\s*\(\s*["']([^"']+)["']\s*\)/g, mS;
    while ((mS = reStr.exec(fnSrc))) {
      if (!addA1(mS[1])) return "";
    }
    var reNum = /\.getRange\s*\(\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*(\d+))?(?:\s*,\s*(\d+))?\s*\)/g, mN;
    while ((mN = reNum.exec(fnSrc))) {
      var rr = +mN[1] - 1, cc0 = +mN[2] - 1, hh = mN[3] ? +mN[3] : 1, ww = mN[4] ? +mN[4] : 1;
      if (rr < 0 || cc0 < 0 || hh < 1 || ww < 1) return "";
      addRect(rr, cc0, rr + hh - 1, cc0 + ww - 1);
    }
    // 計算式の getRange(row, ...) 等があっても先頭見出し・先頭表なら届くよう A1:Z60 も余裕があれば含める
    if (/\bgetRange\s*\(/.test(fnSrc) && (!box || (box.r2 < 60 && box.c2 < 26))) {
      addRect(0, 0, 59, 25);
    }
    if (!box) return "";
    var dims = state.sheetDimsMap && state.sheetDimsMap[sheetName];
    if (dims) {
      if (Number(dims.maxRows) > 0) box.r2 = Math.min(box.r2, Number(dims.maxRows) - 1);
      if (Number(dims.maxCols) > 0) box.c2 = Math.min(box.c2, Number(dims.maxCols) - 1);
    }
    if (box.r2 < box.r1 || box.c2 < box.c1) return "";
    var cells = (box.r2 - box.r1 + 1) * (box.c2 - box.c1 + 1);
    if (cells > 30000) return "";
    return colStr(box.c1) + (box.r1 + 1) + ":" + colStr(box.c2) + (box.r2 + 1);
  }

  // 画面の中で走らせられないときの理由（空なら走らせる）
  function myMacroInBrowserBlocker(item, sheetName, isDry) {
    if (!item || item.src !== "my" || !item.name) return "マイマクロでない";
    if (typeof Worker !== "function" || typeof Blob !== "function" || typeof URL === "undefined" || !URL.createObjectURL || typeof fetch !== "function") return "この画面では Worker が使えない";
    if (!state.oauthToken || !state.target.id || state.target.kind !== "sheet" || !sheetName) return "対象のシートが分からない";
    if (!isDry && els.chkBackup && els.chkBackup.checked) return "控えが ON";
    var cc = state.quick && state.quick.codeCache;
    if (!cc || typeof cc.src !== "string" || !cc.src || !state.quick.myStamp || cc.stamp !== state.quick.myStamp) return "マクロの元がまだ届いていない";
    var dims = state.sheetDimsMap && state.sheetDimsMap[sheetName];
    if (dims && Number(dims.rows || 0) * Number(dims.cols || 0) > 30000) {
      if (!inferLargeSheetPartialRange(item, sheetName)) return "大きいシート";
    }
    return "";
  }

  var BROWSER_MAX_UNDO_STACK = 15;
  var BROWSER_MAX_BATCH_BYTES = 1800000;
  var turboRunGen = 0;
  var turboActiveWorker = null;
  var turboActiveAbort = null;
  var turboActiveTimer = null;

  function updateTurboUndoUi() {
    var st = (state && Array.isArray(state.directUndoStack)) ? state.directUndoStack : [];
    var n = st.length;
    if (els.turboUndoCount) els.turboUndoCount.textContent = "Undo: " + n + "件";
    if (els.turboUndoSummary) {
      if (!n) {
        els.turboUndoSummary.textContent = "履歴なし";
      } else {
        var last = st[n - 1] || {};
        var cc = Number(last.cellCount || 0);
        els.turboUndoSummary.textContent = "直前: " + String(last.what || "操作") + (cc > 0 ? "（" + cc + "セル）" : "");
      }
    }
  }
  function setTurboProgress(text, active) {
    if (els.turboProgressText && typeof text === "string") els.turboProgressText.textContent = text;
    if (els.turboProgressBar) els.turboProgressBar.style.display = active ? "flex" : "none";
  }
  function cancelActiveTurboRun() {
    turboRunGen++;
    if (turboActiveTimer) { clearTimeout(turboActiveTimer); turboActiveTimer = null; }
    if (turboActiveWorker) { try { turboActiveWorker.terminate(); } catch (eW) {} turboActiveWorker = null; }
    if (turboActiveAbort) { try { turboActiveAbort.abort(); } catch (eA) {} turboActiveAbort = null; }
    setTurboProgress("中断しました", false);
    if (state.busy) setBusy(false);
    appendLog(els.chatLog, "is-info", "⏹ 実行を中断しました", "後続の処理を停止し、操作可能な状態に戻しました。");
    if (els.quickNote) els.quickNote.textContent = "⏹ 実行を中断しました";
  }
  if (els.btnTurboCancel) {
    els.btnTurboCancel.addEventListener("click", cancelActiveTurboRun);
  }
  function pushDirectUndoCapped(item) {
    state.directUndoStack.push(item);
    if (state.directUndoStack.length > BROWSER_MAX_UNDO_STACK) {
      state.directUndoStack.splice(0, state.directUndoStack.length - BROWSER_MAX_UNDO_STACK);
    }
    updateTurboUndoUi();
  }
  function utf8Len(s) {
    if (typeof TextEncoder === "function") return new TextEncoder().encode(s).length;
    return unescape(encodeURIComponent(s)).length;
  }
  function splitUpdateCellsForBrowser(req, maxBytes) {
    if (!req || !req.updateCells || Object.keys(req).length !== 1) return [req];
    var uc = req.updateCells, rows = uc.rows, gr = uc.range;
    if (!Array.isArray(rows) || rows.length <= 1 || !gr || typeof gr.startRowIndex !== "number") return [req];
    var baseR = gr.startRowIndex, fields = uc.fields;
    var overhead = utf8Len(JSON.stringify({ requests: [{ updateCells: { range: gr, rows: [], fields: fields } }] })) + 64;
    var limit = Math.max(256, maxBytes - overhead);
    var out = [], cur = [], curB = 0, segStart = baseR;
    for (var i = 0; i < rows.length; i++) {
      var rb = utf8Len(JSON.stringify(rows[i])) + 2;
      if (cur.length && curB + rb > limit) {
        var g1 = {}; Object.keys(gr).forEach(function (k) { g1[k] = gr[k]; });
        g1.startRowIndex = segStart; g1.endRowIndex = segStart + cur.length;
        out.push({ updateCells: { range: g1, rows: cur, fields: fields } });
        segStart += cur.length; cur = [rows[i]]; curB = rb;
      } else {
        cur.push(rows[i]); curB += rb;
      }
    }
    if (cur.length) {
      var g2 = {}; Object.keys(gr).forEach(function (k) { g2[k] = gr[k]; });
      g2.startRowIndex = segStart; g2.endRowIndex = segStart + cur.length;
      out.push({ updateCells: { range: g2, rows: cur, fields: fields } });
    }
    return out;
  }
  function chunkBrowserBatchRequests(reqs, maxBytes) {
    maxBytes = maxBytes || BROWSER_MAX_BATCH_BYTES;
    if (!Array.isArray(reqs) || !reqs.length) return [];
    var expanded = [];
    for (var i = 0; i < reqs.length; i++) {
      var r = reqs[i];
      if (utf8Len(JSON.stringify(r)) + 64 > maxBytes) {
        expanded = expanded.concat(splitUpdateCellsForBrowser(r, maxBytes));
      } else {
        expanded.push(r);
      }
    }
    var chunks = [], cur = [], curB = 20;
    for (var j = 0; j < expanded.length; j++) {
      var rb = utf8Len(JSON.stringify(expanded[j])) + 2;
      if (cur.length && curB + rb > maxBytes) {
        chunks.push(cur); cur = [expanded[j]]; curB = 20 + rb;
      } else {
        cur.push(expanded[j]); curB += rb;
      }
    }
    if (cur.length) chunks.push(cur);
    return chunks;
  }
  function buildPartialBrowserUndo(origReqs, undoByReq, sentChunks) {
    if (!Array.isArray(origReqs) || !Array.isArray(undoByReq) || origReqs.length !== undoByReq.length || !Array.isArray(sentChunks) || !sentChunks.length) {
      return [];
    }
    var groups = [], cur = 0;
    for (var ci = 0; ci < sentChunks.length; ci++) {
      var ch = sentChunks[ci] || [];
      for (var ri = 0; ri < ch.length; ri++) {
        if (cur >= origReqs.length) break;
        var sReq = ch[ri], oReq = origReqs[cur];
        if (sReq === oReq || JSON.stringify(sReq) === JSON.stringify(oReq)) {
          groups.push((undoByReq[cur] || []).slice());
          cur++;
          continue;
        }
        if (sReq && oReq && sReq.updateCells && oReq.updateCells && sReq.updateCells.range && oReq.updateCells.range) {
          var sGr = sReq.updateCells.range, oGr = oReq.updateCells.range;
          if (sGr.sheetId === oGr.sheetId && sGr.startColumnIndex === oGr.startColumnIndex && sGr.endColumnIndex === oGr.endColumnIndex) {
            var uGrp = undoByReq[cur] || [];
            if (uGrp.length === 1 && uGrp[0] && uGrp[0].repeatCell) {
              var rcCopy = {}; Object.keys(uGrp[0].repeatCell).forEach(function (k) { rcCopy[k] = uGrp[0].repeatCell[k]; });
              rcCopy.range = sGr;
              groups.push([{ repeatCell: rcCopy }]);
            } else if (uGrp.length === 1 && uGrp[0] && uGrp[0].updateCells && Array.isArray(uGrp[0].updateCells.rows)) {
              var off = sGr.startRowIndex - oGr.startRowIndex, cnt = sGr.endRowIndex - sGr.startRowIndex;
              var ucCopy = {}; Object.keys(uGrp[0].updateCells).forEach(function (k) { ucCopy[k] = uGrp[0].updateCells[k]; });
              ucCopy.range = sGr;
              ucCopy.rows = uGrp[0].updateCells.rows.slice(off, off + cnt);
              groups.push([{ updateCells: ucCopy }]);
            } else {
              groups.push(uGrp.slice());
            }
            if (sGr.endRowIndex >= oGr.endRowIndex) cur++;
            continue;
          }
        }
        break;
      }
    }
    var outU = [];
    for (var gi = groups.length - 1; gi >= 0; gi--) {
      for (var ui = 0; ui < groups[gi].length; ui++) outU.push(groups[gi][ui]);
    }
    return outU;
  }
  function postBrowserBatchChunked(url, token, reqs, lastInlineOpts, opts) {
    opts = opts || {};
    var chunks = chunkBrowserBatchRequests(reqs, BROWSER_MAX_BATCH_BYTES);
    if (!chunks.length) return Promise.resolve({});
    var idx = 0, lastJson = {}, total = chunks.length, sentChunks = [];
    var attachSent = function (err) {
      if (err && typeof err === "object") err.sentChunks = sentChunks.slice();
      return err;
    };
    var timeoutMs = Number(opts.timeoutMs || state.turboFetchTimeoutMs || 30000);
    var isStale = typeof opts.isStale === "function" ? opts.isStale : function () { return false; };
    function next() {
      if (isStale()) {
        var ce = new Error("CANCELLED");
        ce.cancelled = true;
        return Promise.reject(attachSent(ce));
      }
      if (idx >= total) return Promise.resolve(lastJson);
      var curNo = idx + 1;
      var isLast = (idx === total - 1);
      var chunk = chunks[idx++];
      if (typeof opts.onProgress === "function") {
        opts.onProgress(total > 1 ? ("送信中（" + curNo + "/" + total + " チャンク）…") : "送信中…");
      }
      var useInline = isLast && lastInlineOpts && total === 1;
      var postUrl = useInline ? lastInlineOpts.url : url;
      var body = useInline
        ? { requests: chunk, includeSpreadsheetInResponse: true, responseRanges: lastInlineOpts.ranges, responseIncludeGridData: true }
        : { requests: chunk };
      var ac = (typeof AbortController === "function") ? new AbortController() : null;
      if (ac) turboActiveAbort = ac;
      var timedOut = false;
      var tId = setTimeout(function () {
        timedOut = true;
        if (ac) { try { ac.abort(); } catch (eT) {} }
      }, timeoutMs);
      return new Promise(function (resolve, reject) {
        // チャンク間で描画と中断クリックを受け付けるため 0ms 譲る
        setTimeout(function () {
          if (isStale()) {
            clearTimeout(tId);
            var ce2 = new Error("CANCELLED"); ce2.cancelled = true; reject(attachSent(ce2)); return;
          }
          var fOpts = {
            method: "POST",
            headers: { "Authorization": "Bearer " + token, "Content-Type": "application/json" },
            body: JSON.stringify(body)
          };
          if (ac) fOpts.signal = ac.signal;
          var pFetch = fetch(postUrl, fOpts);
          // AbortController 非対応やモックが signal を無視しても timeoutMs で必ず抜ける
          var tGuard = setTimeout(function () {
            timedOut = true;
            var te = new Error("TIMEOUT"); te.timedOut = true; reject(attachSent(te));
          }, timeoutMs + 20);
          pFetch.then(function (res) {
            clearTimeout(tId); clearTimeout(tGuard);
            if (!res.ok) {
              res.text().catch(function () { return ""; }).then(function (txt) {
                var err = new Error("HTTP " + res.status);
                err.httpStatus = res.status;
                err.httpBody = String(txt || "").slice(0, 300);
                reject(attachSent(err));
              });
              return;
            }
            sentChunks.push(chunk);
            if (isStale()) { var ce3 = new Error("CANCELLED"); ce3.cancelled = true; reject(attachSent(ce3)); return; }
            res.json().catch(function () { return {}; }).then(function (js) {
              lastJson = js || {};
              resolve();
            });
          }, function (err) {
            clearTimeout(tId); clearTimeout(tGuard);
            if (isStale()) { var ce4 = new Error("CANCELLED"); ce4.cancelled = true; reject(attachSent(ce4)); return; }
            if (timedOut) { var te2 = new Error("TIMEOUT"); te2.timedOut = true; reject(attachSent(te2)); return; }
            reject(attachSent(err || new Error("NETWORK_ERROR")));
          });
        }, curNo > 1 ? 10 : 0);
      }).then(function () {
        return next();
      });
    }
    return next();
  }

  function invalidateSnapshotsAfterMacro(names) {
    names.forEach(function (nm) {
      var snap = state.sheetSnapshot && state.sheetSnapshot[nm];
      if (!snap) return;
      var copy = {};
      Object.keys(snap).forEach(function (k) { copy[k] = snap[k]; });
      copy.cells = null;
      copy.vals = null;
      state.sheetSnapshot[nm] = copy;
    });
  }

  // マイマクロを画面の中で走らせる。true なら引き受けた（走らせた・報告した）、false なら呼び手が GAS の道で走らせる
  function tryRunMyMacroInBrowser(item, sheetName, fallbackFn, opts) {
    var isDry = !!(opts && opts.dryRun);
    var why = myMacroInBrowserBlocker(item, sheetName, isDry);
    if (why) {
      if (isDry) {
        if (els.quickNote) els.quickNote.textContent = "⚠ 試し見できません（" + why + "）";
        appendLog(els.chatLog, "is-info", "試し見できません: " + ((item && item.name) || ""), why);
        return true;
      }
      appendLog(els.traceLog, "is-info", "[GAS の道] " + ((item && item.name) || ""), why);
      return false;
    }
    if (state.busy) {
      appendLog(els.chatLog, "is-err", "⚠ 別の処理を実行中です", "完了までお待ちください。");
      return true;
    }
    var runTargetId = String(state.target.id || "");
    var myGen = ++turboRunGen;
    var isStale = function () { return myGen !== turboRunGen; };
    var w;
    try { w = new Worker(getMacroWorkerUrl()); } catch (eW) {
      if (isDry) {
        appendLog(els.chatLog, "is-err", "⚠ 試し見できません", "Worker を作れません: " + ((eW && eW.message) || eW));
        return true;
      }
      appendLog(els.traceLog, "is-info", "[GAS の道] " + item.name, "Worker を作れません: " + ((eW && eW.message) || eW));
      return false;
    }
    turboActiveWorker = w;
    var dimsNow = state.sheetDimsMap && state.sheetDimsMap[sheetName];
    var isLargeSheet = !!(dimsNow && Number(dimsNow.rows || 0) * Number(dimsNow.cols || 0) > 30000);
    var partialRange = isLargeSheet ? inferLargeSheetPartialRange(item, sheetName) : "";
    var label = (isDry ? "【試し見】マイマクロ " : "マイマクロ ") + item.name;
    var t0 = performance.now();
    var done = false;
    var pre = partialRange ? null : grabMacroPre(sheetName);
    var tSent = 0, tBack = 0, usedPre = false;
    var traceTimes = function (out, tEnd) {
      var ms = function (a, b) { return Math.max(0, Math.round(b - a)) + "ms"; };
      appendLog(els.traceLog, "is-info", (isDry ? "[試し見] " : "[画面の中] ") + item.name,
        "読み: " + (usedPre ? "先読みを使用" : "その場で読む") + (out && out.loads ? "（読み " + out.loads + " 回）" : "") +
        " ／ 待ち " + ms(t0, tSent) + " ／ 走り " + ms(tSent, tBack) + (tEnd ? " ／ 書き " + ms(tBack, tEnd) : ""));
    };
    var toGas = function (reason) {
      if (isStale()) return;
      setTurboProgress("", false);
      setBusy(false);
      if (isDry) {
        var rMsg = "ドライラン非対応のため本番へ書かずに止めました（理由: " + String(reason || "") + "）";
        appendLog(els.chatLog, "is-info", "🧪 " + label, rMsg);
        if (els.quickNote) els.quickNote.textContent = "🧪 " + item.name + ": " + rMsg;
        return;
      }
      appendLog(els.traceLog, "is-info", "[画面の中 → GAS の道] " + item.name, String(reason || ""));
      fallbackFn();
    };
    setBusy(true, item.name + (isDry ? " を試し見中…" : " を実行中…"));
    setTurboProgress(isDry ? "差分計算中…" : "差分計算中…", true);
    var workerTimeoutMs = Number(state.turboWorkerTimeoutMs || 20000);
    var timer = setTimeout(function () {
      if (done || isStale()) return;
      done = true;
      turboRunGen++;
      try { w.terminate(); } catch (e) {}
      if (turboActiveWorker === w) turboActiveWorker = null;
      setTurboProgress("", false);
      setBusy(false);
      recordExecution(false, label, "⏱ 処理がタイムアウトしました（何も書いていません）", performance.now() - t0, 0, false, true);
      if (els.quickNote) els.quickNote.textContent = "⚠ " + item.name + " をタイムアウトで止めました（何も書いていません）";
    }, workerTimeoutMs);
    turboActiveTimer = timer;
    w.onerror = function (ev) {
      if (done || isStale()) return;
      done = true;
      clearTimeout(timer);
      try { w.terminate(); } catch (e) {}
      if (turboActiveWorker === w) turboActiveWorker = null;
      if (ev && ev.preventDefault) ev.preventDefault();
      toGas("Worker のエラー: " + ((ev && ev.message) || ""));
    };
    w.onmessage = function (ev) {
      if (done || isStale()) return;
      done = true;
      clearTimeout(timer);
      try { w.terminate(); } catch (e) {}
      if (turboActiveWorker === w) turboActiveWorker = null;
      tBack = performance.now();
      var out = (ev && ev.data) || {};
      if (out.kind !== "done") { toGas(out.reason); return; }
      var reqs = out.requests || [];
      var names = Object.keys(out.sheets || {});
      var head = "対象: " + (state.target.name || "(名前なし)") + " › " + sheetName;
      var report = function (lines, wallMs) {
        recordExecution(true, label, lines.join("\n"), wallMs, 0, false, true);
        if (els.quickNote) els.quickNote.textContent = "⚡ " + out.text + "（" + (Math.max(0, wallMs / 1000)).toFixed(2) + "s・直結）";
      };
      if (isDry) {
        traceTimes(out, 0);
        setTurboProgress("完了", false);
        setBusy(false);
        var pv = out.preview || {};
        var wallDry = Math.max(0, Math.round(performance.now() - t0));
        var dimC = Number(pv.dimChanges || 0);
        var dLines = [
          "【ドライラン（試し見・本番へは書いていません）】（" + wallDry + "ms）",
          head,
          "変更予定: 計 " + (pv.totalCells || 0) + " セル（値変更 " + (pv.valueCells || 0) +
            "・上書き " + (pv.overwriteCells || 0) + "・消去 " + (pv.clearedCells || 0) + "・書式 " + (pv.formatCells || 0) +
            (dimC ? ("・構造/属性 " + dimC + " 件") : "") + "）"
        ];
        if (out.changed && out.changed.length && (dimC || !pv.totalCells)) {
          dLines.push("変更内容: " + out.changed.slice(0, 6).join(" ／ "));
        }
        if (pv.samples && pv.samples.length) {
          var smps = pv.samples.slice(0, 6).map(function (sp) {
            var loc = (sp.sheet && sp.sheet !== sheetName) ? (sp.sheet + "!" + sp.a1) : sp.a1;
            return loc + ": " + sp.before + " → " + sp.after;
          });
          dLines.push("変更前→後（抜粋）: " + smps.join(" ／ "));
        }
        if (out.retText) dLines.push("返り値: " + out.retText);
        dLines.push("問題なければ「実行」ボタンで本番シートへ反映できます。");
        appendLog(els.chatLog, "is-ok", "🧪 " + label, dLines.join("\n"));
        if (els.quickNote) els.quickNote.textContent = "🧪 試し見完了（" + wallDry + "ms・計 " + (pv.totalCells || 0) + " セル変更予定・本番無傷）";
        return;
      }
      if (!reqs.length) {
        traceTimes(out, 0);
        setTurboProgress("完了", false);
        setBusy(false);
        report([out.text, head, "書いた所はありません（画面の中で実行）"], performance.now() - t0);
        return;
      }
      // ブラウザ側安全ロック: 大量上書き(500セル以上)・大量消去(50セル以上)は実行前に確認ダイアログ
      var pvRun = out.preview || {};
      var owRun = Number(pvRun.overwriteCells || 0), clRun = Number(pvRun.clearedCells || 0);
      if ((owRun >= 500 || clRun >= 50) && typeof window !== "undefined" && typeof window.confirm === "function") {
        var okGo = false;
        try {
          okGo = window.confirm(
            "大量の既存データ変更（上書き " + owRun + " セル・消去 " + clRun + " セル）を実行しますか？\n" +
            "キャンセルを押すとシートへ一切書かずに中止します。"
          );
        } catch (eC) {
          okGo = false;
        }
        if (!okGo) {
          setTurboProgress("", false);
          setBusy(false);
          appendLog(els.chatLog, "is-info", "🛡 安全ロックで中止: " + label, "上書き " + owRun + " セル・消去 " + clRun + " セルのためキャンセルしました（シートは無傷です）。");
          if (els.quickNote) els.quickNote.textContent = "🛡 安全ロックで中止しました（シート無傷）";
          return;
        }
      }
      var undoItem = {
        targetId: runTargetId,
        sheet: sheetName,
        what: "マイマクロ「" + item.name + "」",
        cellCount: Number(pvRun.totalCells || 0),
        requests: out.undo || [],
        restoreSnapshot: function () {
          invalidateSnapshotsAfterMacro(names);
          prefetchSheetSnapshot(state.curSheet || sheetName);
        }
      };
      var canInlinePre = !partialRange && names.length === 1 && names[0] === sheetName && Number(pvRun.totalCells || 0) <= 10000;
      var qShInline = "'" + String(sheetName).replace(/'/g, "''") + "'";
      var fldsInline = macroPreFields || comboMacroRunnerCore().FIELDS;
      var baseBatchUrl = "https://sheets.googleapis.com/v4/spreadsheets/" + encodeURIComponent(runTargetId) + ":batchUpdate";
      var inlineOpts = canInlinePre ? {
        url: baseBatchUrl + "?fields=" + encodeURIComponent("replies,updatedSpreadsheet(" + fldsInline + ")"),
        ranges: [qShInline]
      } : null;
      postBrowserBatchChunked(baseBatchUrl, state.oauthToken, reqs, inlineOpts, {
        isStale: isStale,
        onProgress: function (txt) { setTurboProgress(txt, true); }
      }).then(function (respJson) {
        if (isStale() || !respJson) return;
        turboActiveAbort = null;
        var wallMs = performance.now() - t0;
        traceTimes(out, performance.now());
        dropMacroPre();
        var sameTarget = !!(state.target && state.target.id === runTargetId);
        var updatedSs = (sameTarget && canInlinePre && respJson && respJson.updatedSpreadsheet && Array.isArray(respJson.updatedSpreadsheet.sheets))
          ? respJson.updatedSpreadsheet : null;
        if (updatedSs) {
          var focusedNow = true;
          try { focusedNow = !(typeof document !== "undefined" && document.hidden); } catch (eF2) {}
          macroPre = { key: macroPreKey(sheetName), at: Date.now(), gen: macroPreGen, json: updatedSs, pending: false, waits: [], blind: !focusedNow };
        }
        setTurboProgress("完了", false);
        setBusy(false);
        if (sameTarget) {
          pushDirectUndoCapped(undoItem);
          names.forEach(function (nm) {
            var s = out.sheets[nm];
            if (s && state.sheetDimsMap) {
              var prevDm = state.sheetDimsMap[nm] || {};
              state.sheetDimsMap[nm] = {
                rows: s.lastRow,
                cols: s.lastCol,
                maxRows: Number(s.maxRows || prevDm.maxRows || 0),
                maxCols: Number(s.maxCols || prevDm.maxCols || 0)
              };
            }
          });
        }
        var lines = [out.text, head, "直した所: " + (out.changed || []).slice(0, 3).join(" ／ "), "控えなし・画面の中で実行（直前を取り消すで戻せます）"];
        var prevSnap = state.sheetSnapshot && state.sheetSnapshot[sheetName];
        var prevErrs = (prevSnap && prevSnap.errs) ? prevSnap.errs : null;
        var finish = function (news) {
          if (news && news.length) lines.push("⚠ 新しいエラー: " + news.slice(0, 5).join("・") + (news.length > 5 ? " ほか " + (news.length - 5) + " 件" : "") + "（直前を取り消すで戻せます）");
          report(lines, wallMs);
          prefetchSheetSnapshot(state.curSheet || sheetName);
        };
        invalidateSnapshotsAfterMacro(names);
        if (out.valuesWritten) {
          if (updatedSs && prevErrs && typeof errsOfRowData === "function") {
            var uSh = updatedSs.sheets[0] || {};
            var uRd = (uSh.data && uSh.data[0] && uSh.data[0].rowData) || [];
            var nowErrs = errsOfRowData(uRd, (prevSnap && prevSnap.maxRows) || 30, (prevSnap && prevSnap.maxCols) || 26);
            var inlineNews = [];
            Object.keys(nowErrs).forEach(function (k) { if (!(k in prevErrs)) inlineNews.push(k + " " + nowErrs[k]); });
            finish(inlineNews);
          } else {
            checkNewErrorsAfterDirect(sheetName, [{ shelf: "write" }], finish);
          }
        } else finish([]);
      }, function (err) {
        turboActiveAbort = null;
        var sentChunks = (err && Array.isArray(err.sentChunks)) ? err.sentChunks : [];
        if (sentChunks.length > 0) {
          // 1発目以降が既にシートへ書き込まれているため、本物GASへのフォールバック（二重実行）は絶対に行わない
          dropMacroPre();
          invalidateSnapshotsAfterMacro(names);
          var partialUndo = buildPartialBrowserUndo(reqs, out.undoByReq, sentChunks);
          if (isStale() || (err && err.cancelled)) {
            if (partialUndo.length && state.target && state.target.id === runTargetId) {
              undoItem.requests = partialUndo;
              pushDirectUndoCapped(undoItem);
            }
            return;
          }
          setTurboProgress("ロールバック中…", true);
          var errDesc = (err && err.httpStatus) ? ("HTTP " + err.httpStatus) : ((err && err.timedOut) ? "通信タイムアウト" : "通信エラー");
          if (!partialUndo.length) {
            setTurboProgress("", false);
            setBusy(false);
            recordExecution(false, label, "⚠ 分割送信の途中で失敗しました（" + errDesc + "・二重実行防止のため再実行せず停止しました）", performance.now() - t0, 0, false, true);
            if (els.quickNote) els.quickNote.textContent = "⚠ " + item.name + ": 分割送信の途中で停止しました";
            return;
          }
          postBrowserBatchChunked(baseBatchUrl, state.oauthToken, partialUndo, null).then(function () {
            setTurboProgress("", false);
            setBusy(false);
            var rbOkMsg = "⚠ 分割送信の途中で失敗したため（" + errDesc + "）、書き込み済みの " + sentChunks.length + " チャンクを自動で元に戻しました（二重実行はしていません）。";
            recordExecution(false, label, rbOkMsg, performance.now() - t0, 0, false, true);
            if (els.quickNote) els.quickNote.textContent = "↩ " + item.name + ": 途中失敗分を自動ロールバックしました";
          }, function () {
            setTurboProgress("", false);
            setBusy(false);
            if (state.target && state.target.id === runTargetId) {
              undoItem.requests = partialUndo;
              pushDirectUndoCapped(undoItem);
            }
            var rbNgMsg = "⚠ 分割送信の途中で失敗し（" + errDesc + "）、自動ロールバックも届きませんでした。二重実行はしていません。通信回復後に「直前を取り消す」で戻せます。";
            recordExecution(false, label, rbNgMsg, performance.now() - t0, 0, false, true);
            if (els.quickNote) els.quickNote.textContent = "⚠ " + item.name + ": 途中失敗（「直前を取り消す」で戻せます）";
          });
          return;
        }
        if (isStale() || (err && err.cancelled)) return;
        setTurboProgress("", false);
        if (err && err.timedOut) {
          setBusy(false);
          var tmMsg = "⏱ 通信がタイムアウトしました（応答がありませんでした）。シートの状態を確認してから再度お試しください。";
          recordExecution(false, label, tmMsg, performance.now() - t0, 0, false, true);
          if (els.quickNote) els.quickNote.textContent = "⏱ " + item.name + ": 通信タイムアウト";
          return;
        }
        if (err && err.httpStatus === 403) {
          setBusy(false);
          var rawB = String(err.httpBody || "");
          var isProt = /protect|保護/i.test(rawB);
          var msg403 = isProt
            ? "🔒 保護されたシートまたは保護範囲に当たったため書き込めませんでした。保護設定を確認してください。"
            : "🔒 編集権限がないか、Googleアカウントの複数ログイン（マルチログイン）で別アカウントが選択されています。権限またはログイン状態を確認してください。";
          recordExecution(false, label, msg403, performance.now() - t0, 0, false, true);
          if (els.quickNote) els.quickNote.textContent = "🔒 " + item.name + ": 権限不足／保護範囲／複数ログインを確認してください";
          return;
        }
        if (err && err.httpStatus === 401) {
          appendLog(els.chatLog, "is-info", "🔑 認証・セッション確認", "認証トークンの期限切れまたはGoogleアカウントの複数ログイン不一致を検知しました。安全に再確認します。");
          toGas("認証トークン期限切れ（HTTP 401・Googleアカウントの複数ログインを確認してください）");
          return;
        }
        if (err && err.httpStatus) {
          toGas("書き込みが通りませんでした（HTTP " + err.httpStatus + "・何も書いていません）");
          return;
        }
        setBusy(false);
        pushDirectUndoCapped(undoItem);
        invalidateSnapshotsAfterMacro(names);
        recordExecution(false, label, "通信が切れました。書けたかどうか分かりません。シートを見て、書けていなければもう一度押してください（直前を取り消すで戻せます）", performance.now() - t0, 0, false, true);
        if (els.quickNote) els.quickNote.textContent = "⚠ " + item.name + ": 届いたか分かりません（シートを確かめてください）";
      });
    };
    var job = {
      src: state.quick.codeCache.src,
      name: item.name,
      ssId: state.target.id,
      sheetName: sheetName,
      selection: els.chkSync && els.chkSync.checked ? (state.selection || "") : "",
      partialRange: partialRange,
      dryRun: isDry,
      token: state.oauthToken
    };
    var send = function (preJson) {
      if (done) return;
      usedPre = !!preJson;
      job.pre = preJson || null;
      tSent = performance.now();
      w.postMessage(job);
    };
    if (pre) pre(send); else send(null);
    return true;
  }

