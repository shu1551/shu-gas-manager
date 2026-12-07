  // ---- アクション実行 ----
  function runServerAction(opts) {
    if (state.busy) {
      appendLog(els.chatLog, "is-err", "⚠ 別の処理を実行中です", "完了までお待ちください。");
      return;
    }
    var switchChat = opts.switchToChat !== false;
    setBusy(true, opts.statusText || "実行中…");
    if (switchChat) switchTab("chat");

    var t0 = performance.now();
    callGas(
      opts.fnName,
      opts.payload,
      function(res) {
        var wallMs = performance.now() - t0;
        setBusy(false);

        if (!res || res.ok === false) {
          var errMsg = (res && (res.text || res.error)) || "実行に失敗しました";
          if (res && res.needs_ok && errMsg.indexOf("確認なし") === -1) {
            errMsg += "\n（下の「確認して実行」ボタン、または設定の確認なしONで実行できます）";
          }
          var errEntry = recordExecution(false, opts.label, errMsg, wallMs, res && res.gasMs, opts.onError ? switchChat : true);
          if (res && res.needs_ok && errEntry) {
            var okBtn = document.createElement("button");
            okBtn.type = "button";
            okBtn.className = "confirm-ok-btn";
            okBtn.textContent = "⚠ 確認して実行";
            okBtn.addEventListener("click", function() {
              okBtn.disabled = true;
              runServerAction(Object.assign({}, opts, {
                payload: Object.assign({}, opts.payload || {}, { ok: true })
              }));
            });
            errEntry.appendChild(okBtn);
          }
          if (opts.onError) opts.onError(errMsg);
          return;
        }

        if (opts.onSuccess) opts.onSuccess(res, wallMs);
        applyServerState(res, true, opts.payload && opts.payload.sheet);

        if (!opts.silentSuccess) {
          recordExecution(true, opts.label, res.text || "完了", wallMs, res.gasMs, switchChat);
        }
      },
      function(err) {
        var wallMs = performance.now() - t0;
        setBusy(false);
        recordExecution(false, opts.label, formatError(err), wallMs, undefined, opts.onError ? switchChat : true);
        if (opts.onError) opts.onError(err);
      }
    );
  }

  function quickClientStamp() {
    var cc = state.quick && state.quick.codeCache;
    return (cc && cc.stamp && Object.keys(cc.map || {}).length && cc.src) ? cc.stamp : "";
  }

  function onInit(silent) {
    var runInit = function(extSheet) {
      if (extSheet) applyExtSheet(extSheet);
      var hasQuick = !!(state.quick && Array.isArray(state.quick.items) && state.quick.items.length);
      runServerAction({
        fnName: "comboInit",
        payload: {
          targetId: state.target.id || "",
          sheet: getSelectedSheet() || extSheet || "",
          assumeActive: true,
          includeQuick: !silent || !hasQuick,
          forceQuick: !silent,
          wantCodes: !silent || !hasQuick,
          includeLearned: true,
          clientStamp: quickClientStamp()
        },
        label: "初期化 / 再読込",
        statusText: "読込中…",
        switchToChat: false,
        silentSuccess: !!silent,
        onSuccess: function(res) {
          if (res && res.quick) applyQuickListRes(res.quick);
          else if (!silent || !hasQuick) loadQuickList();
          if (!res || !res.learned) loadLearned();
        }
      });
    };
    if ((!state.target || state.target.kind !== "doc") && typeof requestLiveSelection === "function") {
      requestLiveSelection(function(live) {
        runInit(live && live.sheet ? live.sheet : "");
      });
    } else {
      runInit("");
    }
  }

  function onLook(sheetOverride, opts) {
    var targetSheet = (typeof sheetOverride === "string") ? sheetOverride : (els.sheetSelect.value || state.curSheet || "");
    if (state.busy) {
      if (opts && opts.silentSuccess && targetSheet) {
        state._pendingLookSheet = targetSheet;
      } else {
        appendLog(els.chatLog, "is-err", "⚠ 別の処理を実行中です", "完了までお待ちください。");
      }
      return;
    }
    runServerAction({
      fnName: "comboLook",
      payload: {
        targetId: state.target.id || "",
        sheet: targetSheet,
        assumeActive: true,
        fast: !!(opts && opts.fast)
      },
      label: "読込 (comboLook)",
      statusText: "読込中…",
      switchToChat: false,
      silentSuccess: !!(opts && opts.silentSuccess)
    });
  }

  function hasSelectionPronoun(txt) {
    return /(ここ|このセル|選択範囲|選択セル|この行|この列|この範囲|今のセル)/.test(txt || "");
  }

  function requestLiveSelection(done) {
    if (typeof window === "undefined" || !window.top || window.top === window) {
      done(null);
      return;
    }
    var settled = false;
    var finish = function(res) {
      if (settled) return;
      settled = true;
      window.removeEventListener("message", onMsg);
      clearTimeout(timer);
      done(res);
    };
    var onMsg = function(ev) {
      var d = ev && ev.data;
      if (!d || d.type !== "GAS_COMBO_GET_SEL_DONE") return;
      finish(d.ok && (d.range || d.sheet) ? { range: String(d.range || "").trim(), sheet: String(d.sheet || "").trim() } : null);
    };
    window.addEventListener("message", onMsg);
    var timer = setTimeout(function() { finish(null); }, 800);
    try { window.top.postMessage({ type: "GAS_COMBO_GET_SEL" }, "*"); } catch (e) { finish(null); }
  }

  // 合い言葉つきの頼みは、いちばん外の窓が Google（シート・操作窓）のときだけ、その相手にだけ送る
  function bridgeTopOrigin() {
    try {
      var ao = location.ancestorOrigins;
      var top = ao && ao.length ? String(ao[ao.length - 1]) : "";
      if (top === "https://docs.google.com" || top === "https://script.google.com" ||
          top === "chrome-extension://mbkcmenmaeaiemdppphmbokhbfckpjhm") return top;
    } catch (e) {}
    return "";
  }
  function postToBridge(msg) {
    var to = bridgeTopOrigin();
    if (!to) throw new Error("bridge top is not Google");
    msg.token = (state.config && state.config.bridgeToken) || "";
    window.top.postMessage(msg, to);
  }

  function canUseDirectLocalAi() {
    if (typeof window === "undefined" || !window.top || window.top === window) return false;
    return currentAiMode() === "local";
  }

  // AI の方式：local（PC の Claude Code に直結）／api_gemini／api_claude。古い設定の "postbox" は local と読む
  function currentAiMode() {
    var mode = (els.cfgAiMode && els.cfgAiMode.value) || (state.config && state.config.aiMode) || "local";
    return mode === "postbox" ? "local" : mode;
  }

  function getCurrentAiModel() {
    return (els.cfgAiModel && els.cfgAiModel.value) || (state.config && state.config.aiModel) || "";
  }

  function requestDirectAi(payload, done, onProgress) {
    if (!canUseDirectLocalAi()) {
      done({ reachable: false });
      return;
    }
    var reqId = "dir_" + Date.now() + "_" + Math.floor(Math.random() * 10000);
    var settled = false;
    var ackTimer = null;
    var resTimer = null;
    var finish = function(res) {
      if (settled) return;
      settled = true;
      window.removeEventListener("message", onMsg);
      clearTimeout(ackTimer);
      clearTimeout(resTimer);
      done(res);
    };
    var onMsg = function(ev) {
      var d = ev && ev.data;
      if (!d || d.reqId !== reqId) return;
      if (d.type === "GAS_COMBO_DIRECT_AI_ACK") {
        clearTimeout(ackTimer);
        clearTimeout(resTimer);
        resTimer = setTimeout(function() {
          finish({ reachable: true, ok: false, error: "AI の返事が 70 秒たっても届きませんでした。もう一度実行してください" });
        }, 70000);
        return;
      }
      if (d.type === "GAS_COMBO_DIRECT_AI_PROGRESS") {
        // 途中の知らせが来ている間は待ち続ける（時計を巻き直す）
        clearTimeout(resTimer);
        resTimer = setTimeout(function() {
          finish({ reachable: true, ok: false, error: "AI の返事が 70 秒たっても届きませんでした。もう一度実行してください" });
        }, 70000);
        if (typeof onProgress === "function") {
          try { onProgress(d.event || {}); } catch (_eP) {}
        }
        return;
      }
      // 古い拡張の中継は宛名を「done」で上書きして送ってくる＝それも答えとして受け取る
      if (d.type === "GAS_COMBO_DIRECT_AI_DONE" || (d.type === "done" && d.inExtension)) {
        finish(d);
      }
    };
    window.addEventListener("message", onMsg);
    ackTimer = setTimeout(function() { finish({ reachable: false }); }, 350);
    try {
      postToBridge({ type: "GAS_COMBO_DIRECT_AI", reqId: reqId, payload: payload });
    } catch (e) {
      finish({ reachable: false });
    }
  }

  function requestRecordedMacros(payload, done) {
    if (typeof window === "undefined" || !window.top || window.top === window) {
      done({ reachable: false });
      return;
    }
    var reqId = "rec_" + Date.now() + "_" + Math.floor(Math.random() * 10000);
    var settled = false;
    var ackTimer = null;
    var resTimer = null;
    var finish = function(res) {
      if (settled) return;
      settled = true;
      window.removeEventListener("message", onMsg);
      clearTimeout(ackTimer);
      clearTimeout(resTimer);
      done(res);
    };
    var onMsg = function(ev) {
      var d = ev && ev.data;
      if (!d || d.reqId !== reqId) return;
      if (d.type === "GAS_COMBO_FETCH_RECORDED_ACK") {
        clearTimeout(ackTimer);
        clearTimeout(resTimer);
        resTimer = setTimeout(function() {
          finish({ reachable: true, ok: false, error: "記録マクロの取得が時間切れになりました" });
        }, 25000);
        return;
      }
      if (d.type === "GAS_COMBO_FETCH_RECORDED_DONE") {
        finish(d);
      }
    };
    window.addEventListener("message", onMsg);
    ackTimer = setTimeout(function() { finish({ reachable: false }); }, 350);
    try {
      postToBridge({ type: "GAS_COMBO_FETCH_RECORDED_MACROS", reqId: reqId, payload: payload || {} });
    } catch (e) {
      finish({ reachable: false });
    }
  }

  function onRunAsk(runOpts) {
    state.aiChangedLast = false;
    // forceAi: AI ボタン＝棚に当てず、そのまま AI に頼む
    var forceAi = !!(runOpts && runOpts.forceAi);
    var txt = (els.askInput.value || "").trim();
    if (!txt) {
      if (forceAi) setStatus("AI に頼む文を入力してください", true);
      return;
    }
    if (state.busy) {
      state._queuedRunAsk = txt;
      els.askInput.value = "";
      setStatus("読込完了後に実行します: " + txt, true);
      return;
    }
    var runAskBody = function() {
      pushHistory(txt);

    var activeSheet = syncCurSheetFromUi();
    var liveSelPrompt = !!(els.chkSync.checked && hasSelectionPronoun(txt));
    var planRes = updatePreview();
    var fireOps = (!forceAi && !liveSelPrompt && planRes && planRes.fire && Array.isArray(planRes.ops) && planRes.ops.length) ? planRes.ops : null;
    var planChoices = (!forceAi && !fireOps && !liveSelPrompt && planRes && Array.isArray(planRes.choices) && planRes.choices.length) ? planRes.choices : null;
    var isReadOnly = !!(planRes && planRes.readOnly && !fireOps && !planChoices);
    var aiAuto = forceAi || !!els.chkAiAuto.checked;

    els.askInput.value = "";
    updatePreview();

    if (planChoices) {
      offerChoices(txt, planChoices);
      return;
    }

    // 読むだけの質問: aiAuto=false なら中身を AI へ送らず要約のみ。aiAuto=true なら中身を添えて AI へ渡し ops は必ず捨てる
    if (isReadOnly) {
      if (!aiAuto) {
        switchTab("chat");
        var tbSum = state.table
          ? ("シート「" + activeSheet + "」: 見出し " + state.table.header_row + (state.table.header_rows > 1 ? "-" + (state.table.header_row + state.table.header_rows - 1) : "") + "行目・明細 " + state.table.data + "行目\n列: " + (state.table.columns || []).map(function(c) { return c.col + "=" + c.name; }).join("、"))
          : ("シート「" + activeSheet + "」");
        appendLog(els.chatLog, "is-info", "📖 " + txt + "（読むだけ）", "シートは変更していません。\n" + tbSum + "\n（※「AI自動」をONにするとシートの中身を読んで質問に答えます）");
        return;
      }
    }

    // 近い候補があれば、AI自動でも先に［はい］を出す（［いいえ］なら AI へ回す）
    var suggestOps = (!forceAi && !fireOps && !isReadOnly && !liveSelPrompt && planRes && Array.isArray(planRes.suggest) && planRes.suggest.length) ? planRes.suggest : null;

    var statusText = (!fireOps && aiAuto) ? "AI解釈・実行中…" : "実行中…";
    var payload = {
      ask: txt,
      ops: fireOps,
      ok: !!els.chkOk.checked,
      backup: !!els.chkBackup.checked,
      aiAuto: aiAuto,
      assumeActive: true,
      targetId: state.target.id || "",
      targetName: state.target.name || "",
      sheets: state.sheets || [],
      sheet: liveSelPrompt ? "" : activeSheet,
      table: state.table
    };
    if (!liveSelPrompt) {
      payload.selection = els.chkSync.checked ? (state.selection || "") : "";
    }
    var reportAiSolved = function(askText, solvedOps, noteText, srcName) {
      if (!askText || !Array.isArray(solvedOps) || !solvedOps.length) return;
      if (!canUseDirectLocalAi()) return;
      try {
        requestDirectAi({
          kind: "ai_solved",
          ask: askText,
          ops: solvedOps,
          note: noteText || "",
          source: srcName || "combo_direct"
        }, function() {});
      } catch (_eLog) {}
    };
    var runViaGasAsk = function() {
      state.directUndoStack = [];
      runServerAction({
        fnName: "comboRunAsk",
        payload: payload,
        label: txt,
        statusText: statusText,
        switchToChat: true,
        onSuccess: function(res) {
          if (res && res.ok && res.source === "ai_api" && Array.isArray(res.aiOps) && res.aiOps.length) {
            reportAiSolved(txt, res.aiOps, res.aiNote || "", "combo_api");
          }
        }
      });
    };
    var appendApiRetryLog = function(head, errMsg) {
      var entry = appendLog(els.chatLog, "is-err", head, errMsg);
      if (state.config && (state.config.hasGeminiKey || state.config.hasClaudeKey || state.config.hasApiKey)) {
        var forceMode = state.config.hasGeminiKey ? "api_gemini" : (state.config.hasClaudeKey ? "api_claude" : "");
        if (!forceMode) return;
        var retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "retry-api-btn";
        retryBtn.textContent = "🔑 API 鍵で再試行";
        retryBtn.addEventListener("click", function() {
          retryBtn.disabled = true;
          runServerAction({
            fnName: "comboRunAsk",
            payload: Object.assign({}, payload, { forceAiMode: forceMode }),
            label: txt + "（API鍵フォールバック）",
            statusText: "API 鍵で再実行中…",
            switchToChat: true
          });
        });
        entry.appendChild(retryBtn);
      }
    };
    var runAiAskDirectOrGas = function() {
      if (fireOps || !aiAuto || !canUseDirectLocalAi()) {
        runViaGasAsk();
        return;
      }
      var sendDirectPayload = function(sn) {
        setBusy(true, isReadOnly ? "📖 シートを読んで確認中…" : "✨ AI に確認中…");
        var aiReq = {
          kind: isReadOnly ? "read" : "ops",
          readOnly: isReadOnly,
          stream: true,
          ask: txt,
          ssId: state.target.id || "",
          ssName: state.target.name || "",
          sheet: activeSheet,
          selection: els.chkSync.checked ? (state.selection || "") : "",
          table: state.table,
          sheets: state.sheets || [],
          aiModel: getCurrentAiModel()
        };
        if (sn && sn.text) {
          aiReq.tableSnippet = sn.text || "";
          aiReq.truncated = !!sn.truncated;
          aiReq.totalRows = sn.totalRows || 0;
        }
        if (!isReadOnly && planRes) {
          if (Array.isArray(planRes.ops) && planRes.ops.length) aiReq.partialOps = planRes.ops;
          if (Array.isArray(planRes.reasons) && planRes.reasons.length) aiReq.planReasons = planRes.reasons;
          if (Array.isArray(planRes.missing) && planRes.missing.length) aiReq.planMissing = planRes.missing;
          if (Array.isArray(planRes.cards) && planRes.cards.length) {
            aiReq.planCards = planRes.cards.map(function(c) { return typeof c === "string" ? c : (c && c.name); }).filter(Boolean);
          }
        }
        requestDirectAi(aiReq, function(r) {
          setBusy(false);
          if (r && r.inExtension && !r.reachable) {
            switchTab("chat");
            appendApiRetryLog("⚠ PC 側の AI につながりません: " + txt, "PC 側の AI 窓口（127.0.0.1:18766）につながりません。PC で受け手が動いているか確かめてください");
            return;
          }
          if (!r || !r.reachable) {
            runViaGasAsk();
            return;
          }
          var d = r.data || {};
          // 守り: 読むだけモードでは AI が ops を返してもコード側で必ず捨てて実行しない
          if (isReadOnly) {
            switchTab("chat");
            var roMsg = String(d.message || d.text || d.note || "").trim() || "読むだけの質問のためシートは変更しませんでした。";
            if (sn && sn.truncated && sn.note && roMsg.indexOf("抜粋") < 0) {
              roMsg += "\n" + sn.note;
            }
            var roHead = "📖 " + txt + (typeof d.aiMs === "number" ? ("（読むだけ " + (d.aiMs / 1000).toFixed(1) + "秒）") : "（読むだけ）");
            appendLog(els.chatLog, "is-info", roHead, roMsg);
            return;
          }
          if (d.ok && d.action === "ops" && Array.isArray(d.ops) && d.ops.length) {
            var safeOps = d.ops.map(function(o) {
              if (!o || typeof o !== "object") return o;
              var cp = Object.assign({}, o);
              delete cp.ok;
              return cp;
            });
            if (Planner && typeof Planner.auditAiOps === "function") {
              var uiAud = Planner.auditAiOps(safeOps, txt, state.table);
              if (!uiAud.ok) {
                switchTab("chat");
                appendLog(els.chatLog, "is-err", "⚠ AI の手順を守りで止めました: " + txt, uiAud.issues.join(" ／ "));
                return;
              }
              safeOps = uiAud.ops;
            }
            onRunOps(safeOps, txt, { switchToChat: true, fromAi: true, aiAsk: txt, aiNote: d.note || "" });
            return;
          }
          if (d.ok && d.action === "reply") {
            switchTab("chat");
            var head = "💬 " + txt + (typeof d.aiMs === "number" ? ("（直結 " + (d.aiMs / 1000).toFixed(1) + "秒）") : "");
            var replyTxt = String(d.message || d.text || "");
            // PC の AI がシートを自分で直した（控え #D…）ときは、画面の古い戻しを撃たない（12/4）
            if (/変わった所|控え[:：]\s*#D/.test(replyTxt)) {
              state.aiChangedLast = true;
              state.directUndoStack = [];
            }
            appendLog(els.chatLog, "is-info", head, replyTxt);
            return;
          }
          switchTab("chat");
          appendApiRetryLog("⚠ AI エラー: " + txt, String(d.error || r.error || "AI 処理に失敗しました"));
        }, function(ev) {
          if (ev && ev.message) setBusy(true, "✨ " + String(ev.message));
        });
      };
      // aiAuto=true で AI に渡すときだけ表の中身（最大100行×26列・値と式）を取得して添える
      setBusy(true, isReadOnly ? "📖 表の中身を取得中…" : "✨ 表の中身を確認中…");
      fetchDirectTableSnippet(activeSheet, state.table, function(sn) {
        sendDirectPayload(sn);
      });
    };
    if (suggestOps) {
      offerSuggest(txt, suggestOps, aiAuto ? runAiAskDirectOrGas : null);
      return;
    }
    // 「ここ」「この列」など選択範囲の頼みも、Chrome 拡張から最新選択を即取得できれば直結 API（0.3 秒）で撃つ
    if (liveSelPrompt && !els.chkBackup.checked) {
      requestLiveSelection(function(live) {
        if (live && live.range && (!live.sheet || live.sheet === state.curSheet || typeof state.sheetIdMap[live.sheet] === "number")) {
          if (live.sheet && live.sheet !== state.curSheet) {
            state.curSheet = live.sheet;
            syncSheetSelects();
          }
          state.selection = live.range.toUpperCase();
          state.scope = Planner.parseSelectionScope ? Planner.parseSelectionScope(state.selection) : {};
          updateSelectionLabel();
          var livePlan = Planner.plan ? Planner.plan(txt, {
            table: state.table,
            sheets: state.sheets,
            curSheet: state.curSheet,
            scope: getActiveScope(),
            kind: "sheet",
            learned: state.learned
          }) : null;
          var liveOps = (!forceAi && livePlan && livePlan.fire && Array.isArray(livePlan.ops) && livePlan.ops.length) ? livePlan.ops : null;
          if (liveOps && tryDirectSheetsApi(liveOps, txt, true, runViaGasAsk)) {
            return;
          }
        }
        (!fireOps && aiAuto) ? runAiAskDirectOrGas() : runViaGasAsk();
      });
      return;
    }
    if (fireOps && !liveSelPrompt && !els.chkBackup.checked) {
      var handledDirect = tryDirectSheetsApi(fireOps, txt, true, runViaGasAsk);
      if (handledDirect) return;
    }

    (!fireOps && aiAuto) ? runAiAskDirectOrGas() : runViaGasAsk();
    };
    if ((!state.target || state.target.kind !== "doc") && typeof requestLiveSelection === "function") {
      requestLiveSelection(function(live) {
        if (live && live.sheet) applyExtSheet(live.sheet);
        runAskBody();
      });
    } else {
      runAskBody();
    }
  }

  function onRunOps(ops, customLabel, opts) {
    state.aiChangedLast = false;
    if (!(opts && opts._afterLiveSync) && (!state.target || state.target.kind !== "doc") && typeof requestLiveSelection === "function") {
      requestLiveSelection(function(live) {
        if (live && live.sheet) applyExtSheet(live.sheet);
        onRunOps(ops, customLabel, Object.assign({}, opts || {}, { _afterLiveSync: true }));
      });
      return;
    }
    var activeSheet = syncCurSheetFromUi();
    if (Array.isArray(ops) && ops.length === 1 && ops[0] && ops[0].shelf) {
      quickRecordUsage({ src: "shelf", name: ops[0].shelf });
    }
    var label = customLabel || formatOpsShort(ops) || "ops実行";
    var switchChat = !(opts && opts.switchToChat === false);
    var logSolvedIfAi = function() {
      if (opts && opts.fromAi && Array.isArray(ops) && ops.length && canUseDirectLocalAi()) {
        try {
          requestDirectAi({
            kind: "ai_solved",
            ask: opts.aiAsk || label,
            ops: ops,
            note: opts.aiNote || "",
            source: "combo_direct"
          }, function() {});
        } catch (_eLog2) {}
      }
    };
    var runViaGas = function() {
      state.directUndoStack = [];
      runServerAction({
        fnName: "comboRunOps",
        payload: {
          ops: ops,
          ok: !!els.chkOk.checked,
          backup: !!els.chkBackup.checked,
          assumeActive: true,
          targetId: state.target.id || "",
          targetName: state.target.name || "",
          sheets: state.sheets || [],
          sheet: activeSheet,
          selection: els.chkSync.checked ? (state.selection || "") : "",
          table: state.table
        },
        label: label,
        statusText: "実行中…",
        switchToChat: switchChat,
        onSuccess: function(res) {
          if (res && res.ok) logSolvedIfAi();
        }
      });
    };
    var forceEngineForAiGuard = !!(opts && opts.fromAi && Array.isArray(ops) && ops.some(function(o) {
      var sn = o && o.shelf;
      return sn === "cols.insert" || sn === "rows.insert" || sn === "clear.values" || sn === "write";
    }));
    if (!forceEngineForAiGuard && !els.chkBackup.checked && tryDirectSheetsApi(ops, label, false, runViaGas, { switchToChat: switchChat, onDirectDone: logSolvedIfAi })) {
      return;
    }
    runViaGas();
  }

  function onUndo() {
    if (state.aiChangedLast) {
      switchTab("chat");
      appendLog(els.chatLog, "is-info", "↩ 直前の変更は PC の AI が直しました",
        "画面の取り消しでは戻せません（一つ前の別の変更を戻してしまうため止めました）。入力欄に「直前の変更を戻して」と書いて実行すると、AI が控えから戻します。");
      return;
    }
    var undoViaGas = function() {
      runServerAction({
        fnName: "comboUndo",
        payload: {
          ok: !!els.chkOk.checked,
          targetId: state.target.id || "",
          assumeActive: true
        },
        label: "直前を取り消す",
        statusText: "取り消し中…",
        switchToChat: true
      });
    };
    if (tryDirectUndo(undoViaGas)) {
      return;
    }
    undoViaGas();
  }

  function onAutoWidth() {
    var scope = getActiveScope();
    if (els.chkSync.checked && scope && Array.isArray(scope.cols) && scope.cols.length &&
        (scope.col_select || scope.cols.length > 1)) {
      onRunOps([{ shelf: "width", auto: scope.cols }], "列幅自動");
      return;
    }
    var cols = (state.table && Array.isArray(state.table.columns))
      ? state.table.columns.map(function(c) { return c.col; }).filter(Boolean)
      : [];
    if (cols.length) {
      onRunOps([{ shelf: "width", auto: cols }], "列幅自動");
      return;
    }
    runServerAction({
      fnName: "comboRunAsk",
      payload: {
        ask: "全ての列の幅を中身に合わせて",
        ok: !!els.chkOk.checked,
        backup: !!els.chkBackup.checked,
        aiAuto: !!els.chkAiAuto.checked,
        targetId: state.target.id || "",
        targetName: state.target.name || "",
        sheets: state.sheets || [],
        sheet: syncCurSheetFromUi(),
        selection: els.chkSync.checked ? (state.selection || "") : "",
        table: state.table
      },
      label: "列幅自動",
      statusText: "実行中…",
      switchToChat: true
    });
  }

  function onFreezeHeader() {
    var hr = (state.table && state.table.header_row) ? state.table.header_row : 1;
    onRunOps([{ shelf: "freeze", rows: hr }], "見出し固定");
  }

  function onBorders() {
    var runWithSel = function(selA1) {
      var s = String(selA1 || "").trim().toUpperCase();
      var isMulti = /^[A-Z]{1,3}[0-9]{1,7}:[A-Z]{1,3}[0-9]{1,7}$/.test(s);
      if (isMulti) {
        var pts = s.split(":");
        if (pts[0] !== pts[1]) {
          onRunOps([{ shelf: "format", range: s, borders: true }], "罫線 (" + s + ")");
          return;
        }
      }
      var tblRange = resolveTableRangeStr(true);
      if (tblRange) {
        onRunOps([{ shelf: "format", range: tblRange, borders: true }], "罫線 (表全体)");
        return;
      }
      if (s) {
        onRunOps([{ shelf: "format", range: s, borders: true }], "罫線 (" + s + ")");
        return;
      }
      appendLog(els.chatLog, "is-err", "⚠ 罫線を引く範囲が見つかりません", "範囲を選択するか、表を読み込んでから押してください。");
    };
    requestLiveSelection(function(live) {
      if (live && live.range) {
        if (live.sheet && live.sheet !== state.curSheet && typeof state.sheetIdMap[live.sheet] === "number") {
          state.curSheet = live.sheet;
          syncSheetSelects();
        }
        state.selection = live.range.toUpperCase();
        state.scope = Planner.parseSelectionScope ? Planner.parseSelectionScope(state.selection) : {};
        updateSelectionLabel();
        runWithSel(state.selection);
      } else {
        runWithSel(els.chkSync.checked ? state.selection : "");
      }
    });
  }

  function onFindShelf() {
    var txt = (els.askInput.value || "").trim();
    var kind = (state.target && state.target.kind) || "sheet";
    if (typeof Planner.ask === "function") {
      var t0 = performance.now();
      var resText = String(Planner.ask(txt, kind) || "");
      var elapsed = performance.now() - t0;
      recordExecution(true, "棚検索: " + (txt || "一覧") + " (ローカル0ms)", resText, elapsed, 0, true);
      return;
    }
    runServerAction({
      fnName: "comboFind",
      payload: { ask: txt, kind: kind },
      label: "棚検索: " + (txt || "一覧"),
      statusText: "棚検索中…",
      switchToChat: true
    });
  }

  function onSaveConfig() {
    var mode = els.cfgAiMode.value;
    var model = els.cfgAiModel.value;
    var rawKey = (els.cfgApiKey.value || "").trim();
    var cfgPayload = {
      aiMode: mode,
      aiModel: model,
      backupDefault: !!els.chkBackup.checked
    };
    if (rawKey) {
      cfgPayload.apiKey = rawKey;
      if (mode === "api_gemini") cfgPayload.geminiKey = rawKey;
      if (mode === "api_claude") cfgPayload.claudeKey = rawKey;
    }

    runServerAction({
      fnName: "comboSaveConfig",
      payload: cfgPayload,
      label: "設定を保存",
      statusText: "設定保存中…",
      switchToChat: false,
      onSuccess: function(res) {
        els.cfgApiKey.value = "";
        if (rawKey) {
          state.config.hasApiKey = true;
          if (mode === "api_gemini") state.config.hasGeminiKey = true;
          if (mode === "api_claude") state.config.hasClaudeKey = true;
        }
        applyConfig(res.config || res);
        var modeLabel = (mode === "local" || mode === "postbox") ? "ローカル直結 (Claude Code CLI)" : (mode === "api_gemini" ? "Gemini API" : (mode === "api_claude" ? "Claude API" : mode));
        els.aiStatusLabel.textContent = "設定を保存しました（方式: " + modeLabel + " / モデル: " + model + "）";
      }
    });
  }

  function requestDirectPing(done) {
    if (typeof window === "undefined" || !window.top || window.top === window) {
      done({ reachable: false, inExtension: false });
      return;
    }
    var reqId = "png_" + Date.now() + "_" + Math.floor(Math.random() * 10000);
    var settled = false;
    var ackTimer = null;
    var resTimer = null;
    var finish = function(res) {
      if (settled) return;
      settled = true;
      window.removeEventListener("message", onMsg);
      clearTimeout(ackTimer);
      clearTimeout(resTimer);
      done(res);
    };
    var onMsg = function(ev) {
      var d = ev && ev.data;
      if (!d || d.reqId !== reqId) return;
      if (d.type === "GAS_COMBO_PING_LOCAL_ACK") {
        clearTimeout(ackTimer);
        clearTimeout(resTimer);
        resTimer = setTimeout(function() {
          finish({ reachable: false, inExtension: true, error: "応答が時間切れになりました" });
        }, 12000);
        return;
      }
      if (d.type === "GAS_COMBO_PING_LOCAL_DONE") {
        finish(d);
      }
    };
    window.addEventListener("message", onMsg);
    ackTimer = setTimeout(function() { finish({ reachable: false, inExtension: false }); }, 400);
    try {
      postToBridge({ type: "GAS_COMBO_PING_LOCAL", reqId: reqId });
    } catch (e) {
      finish({ reachable: false, inExtension: false });
    }
  }

  function updateHealthBadge(kind, text, tip) {
    if (!els.healthBadge) return;
    els.healthBadge.className = "health-badge " + (kind === "green" ? "is-green" : (kind === "yellow" ? "is-yellow" : "is-gray"));
    els.healthBadge.textContent = text;
    if (tip !== undefined) els.healthBadge.title = tip;
  }

  function refreshHealthBadge() {
    var mode = currentAiMode();
    if (mode !== "local") {
      updateHealthBadge("gray", "● API鍵", "API鍵モード（" + mode + "）。クリックで再確認");
      return;
    }
    if (typeof window === "undefined" || !window.top || window.top === window) {
      updateHealthBadge("gray", "● 拡張なし", "Chrome 拡張のサイドパネルの外です。PC の AI は拡張のサイドパネルから、この窓では API 鍵で使えます");
      return;
    }
    updateHealthBadge("gray", "● 確認中", "ローカル直結の状態を確認しています…");
    var t0 = performance.now();
    requestDirectPing(function(r) {
      var ms = Math.max(1, Math.round(performance.now() - t0));
      if (r && r.reachable && r.data && r.data.ok) {
        var info = [];
        if (r.data.pid) info.push("PID: " + r.data.pid);
        if (r.data.version) info.push("ver: " + r.data.version);
        if (typeof r.data.uptimeSec === "number") info.push("稼働: " + r.data.uptimeSec + "s");
        if (typeof r.data.lastAiMs === "number") info.push("前回AI: " + r.data.lastAiMs + "ms");
        updateHealthBadge("green", "● 直結 " + ms + "ms", "ローカル直結 稼働中（クリックで再確認）\n" + info.join(" / "));
      } else if (r && r.inExtension) {
        updateHealthBadge("yellow", "● 未接続", "ローカル受け手（127.0.0.1:18766）に接続できません: " + String(r.error || "停止中"));
      } else {
        updateHealthBadge("gray", "● 拡張なし", "Chrome 拡張のサイドパネルの外です。PC の AI は拡張のサイドパネルから、この窓では API 鍵で使えます（クリックで再確認）");
      }
    });
  }

  function onCheckLocal() {
    if (state.polling) return;
    state.polling = true;
    els.aiStatusLabel.textContent = "ローカル直結: 接続確認中…";
    var t0 = performance.now();
    requestDirectPing(function(r) {
      state.polling = false;
      var ms = (performance.now() - t0).toFixed(0);
      if (r && r.reachable && r.data && r.data.ok) {
        var pid = r.data.pid ? ("PID: " + r.data.pid + " / ") : "";
        var ver = r.data.version ? ("v" + r.data.version + " / ") : "";
        els.aiStatusLabel.textContent = r.recovered
          ? ("✅ ローカル直結 OK（自動起動で復旧 / " + ver + pid + ms + "ms）")
          : ("✅ ローカル直結 OK（稼働中 / " + ver + pid + ms + "ms）");
        updateHealthBadge("green", "● 直結 " + ms + "ms", els.aiStatusLabel.textContent);
      } else if (r && r.inExtension) {
        els.aiStatusLabel.textContent = "⚠ ローカル受け手（127.0.0.1:18766）に接続できません: " + String(r.error || "受け手未起動");
        updateHealthBadge("yellow", "● 未接続", els.aiStatusLabel.textContent);
      } else {
        els.aiStatusLabel.textContent = "⚠ Chrome 拡張機能（GASコンボ ブラウザ連動）が未読み込みまたは未更新です";
        updateHealthBadge("gray", "● 拡張なし", els.aiStatusLabel.textContent);
      }
    });
  }

  function copyToClipboard(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).catch(function() {
        return fallbackCopy(text);
      });
    }
    return fallbackCopy(text);
  }

  function fallbackCopy(text) {
    return new Promise(function(resolve, reject) {
      try {
        var ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.left = "-9999px";
        document.body.appendChild(ta);
        ta.select();
        var ok = document.execCommand("copy");
        document.body.removeChild(ta);
        if (ok) resolve();
        else reject(new Error("コピーに失敗しました"));
      } catch (e) {
        reject(e);
      }
    });
  }

  // ---- キーボード操作（Enter実行・Shift+Enter改行・上下履歴） ----
  function getCursorLineInfo(ta) {
    var val = ta.value || "";
    var pos = ta.selectionStart || 0;
    var before = val.slice(0, pos);
    var lineIdx = before.split("\n").length - 1;
    var totalLines = val.split("\n").length;
    return { lineIdx: lineIdx, totalLines: totalLines };
  }

  els.askInput.addEventListener("keydown", function(e) {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (state.activeTab === "list" && quickRunFromInput()) return;
      onRunAsk();
      return;
    }
    if (e.key === "ArrowUp") {
      var infoUp = getCursorLineInfo(els.askInput);
      if (infoUp.lineIdx === 0 && state.history.length > 0) {
        e.preventDefault();
        if (state.histIdx < 0 || state.histIdx > state.history.length) {
          state.histIdx = state.history.length;
        }
        state.histIdx = Math.max(0, state.histIdx - 1);
        els.askInput.value = state.history[state.histIdx] || "";
        updatePreview();
        if (state.activeTab === "list") { state.quick.sel = -1; renderQuickList(); }
      }
      return;
    }
    if (e.key === "ArrowDown") {
      var infoDown = getCursorLineInfo(els.askInput);
      if (infoDown.lineIdx === infoDown.totalLines - 1 && state.history.length > 0) {
        e.preventDefault();
        state.histIdx = Math.min(state.history.length, state.histIdx + 1);
        els.askInput.value = (state.histIdx >= state.history.length) ? "" : (state.history[state.histIdx] || "");
        updatePreview();
        if (state.activeTab === "list") { state.quick.sel = -1; renderQuickList(); }
      }
    }
  });

  function onAskChanged() {
    updatePreview();
    if (state.activeTab === "list") {
      state.quick.sel = -1;
      renderQuickList();
    }
  }
  els.askInput.addEventListener("input", onAskChanged);
  els.askInput.addEventListener("keyup", onAskChanged);

  // ---- ボタン・イベント配線 ----
  function triggerBtnFeedback(btn, ev) {
    if (!btn || btn.disabled) return;
    btn.classList.remove("is-pressed");
    void btn.offsetWidth;
    btn.classList.add("is-pressed");
    setTimeout(function() { btn.classList.remove("is-pressed"); }, 150);
    var rect = btn.getBoundingClientRect();
    var size = Math.max(rect.width, rect.height, 24);
    var rip = document.createElement("span");
    rip.className = "btn-ripple";
    rip.style.width = size + "px";
    rip.style.height = size + "px";
    var x = (ev && typeof ev.clientX === "number" && ev.clientX > 0) ? (ev.clientX - rect.left) : (rect.width / 2);
    var y = (ev && typeof ev.clientY === "number" && ev.clientY > 0) ? (ev.clientY - rect.top) : (rect.height / 2);
    rip.style.left = (x - size / 2) + "px";
    rip.style.top = (y - size / 2) + "px";
    btn.appendChild(rip);
    setTimeout(function() { if (rip.parentNode) rip.parentNode.removeChild(rip); }, 420);
  }
  document.addEventListener("pointerdown", function(e) {
    var btn = e.target && e.target.closest ? e.target.closest(".btn") : null;
    if (btn && !btn.disabled) triggerBtnFeedback(btn, e);
  });
  els.btnRun.addEventListener("click", function(e) {
    if (!e || e.detail === 0) triggerBtnFeedback(els.btnRun, null);
    onRunAsk();
  });
  els.btnClear.addEventListener("click", function() {
    els.askInput.value = "";
    onAskChanged();
    els.askInput.focus();
  });
  if (els.btnCopyAi) {
    // AI ボタン＝入力した頼みを AI に渡してシートを直させる
    els.btnCopyAi.addEventListener("click", function() { onRunAsk({ forceAi: true }); });
  }

  els.chkAiAuto.addEventListener("change", updatePreview);
  els.chkSync.addEventListener("change", function() {
    updateSelectionLabel();
    updatePreview();
  });
  els.chkBackup.addEventListener("change", function() {
    var on = !!els.chkBackup.checked;
    state.config.backupDefault = on;
    onRunOps([{ shelf: "backup", on: on }], "控え切替(" + (on ? "ON" : "OFF") + ")");
  });

  function onSheetPicked(nextSheet) {
    if (typeof nextSheet === "string" && nextSheet) {
      state._userSelectedSheet = nextSheet;
      state.curSheet = nextSheet;
      updatePreview();
    }
    onLook(nextSheet);
  }
  els.sheetSelect.addEventListener("change", function() {
    onSheetPicked(els.sheetSelect.value);
  });
  els.settingsSheetSelect.addEventListener("change", function() {
    onSheetPicked(els.settingsSheetSelect.value);
  });
  if (els.btnLook) els.btnLook.addEventListener("click", function() { onLook(); });
  if (els.btnRefresh) els.btnRefresh.addEventListener("click", function() { onInit(true); });

  // ブラウザから Sheets API で直接シートの表構造（見出し・明細・合計・列）を 0.2 秒で読み取り、GAS の comboLook 往復を省く
  var _FOOTER_RE_JS = /^(合計|総計|小計|税込合計|税抜合計|消費税|外税|内税|税額|値引き?|割引|計|平均|最大値?|最小値?|件数|total|subtotal|tax|sum)/i;
  function detectTableFromRowData(rowData, sheetRows) {
    if (!Array.isArray(rowData) || !rowData.length) return null;
    var disp = function(cell) {
      if (!cell || typeof cell !== "object") return "";
      if (typeof cell.formattedValue === "string") return cell.formattedValue.trim();
      var ev = cell.effectiveValue || cell.userEnteredValue || {};
      if (ev.stringValue !== undefined) return String(ev.stringValue).trim();
      if (ev.numberValue !== undefined) return String(ev.numberValue);
      if (ev.boolValue !== undefined) return String(ev.boolValue);
      return "";
    };
    var isNumCell = function(cell) {
      if (!cell || typeof cell !== "object") return false;
      var ev = cell.effectiveValue || {};
      if (typeof ev.numberValue !== "number") return false;
      var nft = (((cell.effectiveFormat || {}).numberFormat || {}).type) || "";
      return nft !== "DATE" && nft !== "TIME" && nft !== "DATE_TIME";
    };
    var maxScan = Math.min(rowData.length, 15);
    var hRow = -1, c1 = -1, c2 = -1;
    for (var r = 0; r < maxScan; r++) {
      var vs = (rowData[r] && rowData[r].values) || [];
      var strCnt = 0, fc = -1, lc = -1;
      for (var c = 0; c < vs.length; c++) {
        var t = disp(vs[c]);
        if (t !== "") {
          if (fc < 0) fc = c;
          lc = c;
          if (!isNumCell(vs[c])) strCnt++;
        }
      }
      if (fc >= 0 && (lc - fc + 1) >= 2 && strCnt >= 2) {
        hRow = r; c1 = fc; c2 = lc;
        break;
      }
    }
    if (hRow < 0) return null;
    var lastDataR = hRow;
    var totalR = null;
    var ended = false;
    var firsts = [];
    for (var dr = hRow + 1; dr < rowData.length; dr++) {
      var dvs = (rowData[dr] && rowData[dr].values) || [];
      var anyVal = false, firstTxt = "";
      for (var dc = c1; dc <= c2; dc++) {
        var dt = disp(dvs[dc]);
        if (dt !== "") {
          anyVal = true;
          if (!firstTxt) firstTxt = dt;
        }
      }
      if (!anyVal) {
        if (dr > hRow + 1) { ended = true; break; }
        continue;
      }
      firsts[dr] = firstTxt;
      lastDataR = dr;
    }
    // 読んだ 60 行の端まで続く表は、先があるかもしれない＝使わない
    if (!ended && rowData.length >= 60 && !(sheetRows && sheetRows <= rowData.length)) return null;
    // 合計らしい行は下の端からだけ外す（途中の「計測器」「平均台」は明細）
    while (lastDataR > hRow && (firsts[lastDataR] === undefined || _FOOTER_RE_JS.test(firsts[lastDataR]))) {
      if (firsts[lastDataR] !== undefined) totalR = lastDataR + 1;
      lastDataR--;
    }
    var hVals = (rowData[hRow] && rowData[hRow].values) || [];
    var cols = [];
    for (var cc = c1; cc <= c2; cc++) {
      var nm = disp(hVals[cc]) || num0ToCol(cc);
      var nCnt = 0, vCnt = 0;
      for (var rr = hRow + 1; rr <= Math.min(lastDataR, hRow + 20); rr++) {
        var rvs = (rowData[rr] && rowData[rr].values) || [];
        if (disp(rvs[cc]) !== "") {
          vCnt++;
          if (isNumCell(rvs[cc])) nCnt++;
        }
      }
      cols.push({ col: num0ToCol(cc), name: nm, number: vCnt > 0 && nCnt * 2 >= vCnt });
    }
    var titleA1 = "";
    if (hRow > 0) {
      for (var tr = 0; tr < hRow; tr++) {
        var tvs = (rowData[tr] && rowData[tr].values) || [];
        for (var tc = 0; tc < tvs.length; tc++) {
          if (disp(tvs[tc]) !== "") { titleA1 = num0ToCol(tc) + (tr + 1); break; }
        }
        if (titleA1) break;
      }
    }
    var out = {
      header_row: hRow + 1,
      first_col: num0ToCol(c1),
      last_col: num0ToCol(c2),
      data: lastDataR > hRow ? ((hRow + 2) + "-" + (lastDataR + 1)) : "",
      total_row: totalR,
      columns: cols
    };
    if (titleA1) out.title_a1 = titleA1;
    return out;
  }

  function fetchFastSheetTable(ssId, sheetName, onDone) {
    if (!ssId || !sheetName || !state.oauthToken || typeof fetch !== "function") { onDone(null); return; }
    var qName = "'" + String(sheetName).replace(/'/g, "''") + "'!A1:Z60";
    var url = "https://sheets.googleapis.com/v4/spreadsheets/" + encodeURIComponent(ssId) +
      "?ranges=" + encodeURIComponent(qName) +
      "&fields=sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)),data(rowData(values(formattedValue,effectiveValue,userEnteredValue,effectiveFormat(numberFormat(type))))))";
    fetch(url, { method: "GET", cache: "no-store", headers: { "Authorization": "Bearer " + state.oauthToken } })
      .then(function(r) { return r.ok ? r.json() : null; })
      .catch(function() { return null; })
      .then(function(js) {
        var sh = js && js.sheets && js.sheets[0];
        if (!sh) { onDone(null); return; }
        var rd = (sh.data && sh.data[0] && sh.data[0].rowData) || [];
        var gp = (sh.properties && sh.properties.gridProperties) || {};
        var tbl = detectTableFromRowData(rd, Number(gp.rowCount || 0));
        // Z 列まで埋まっていて右にまだ列があるときも、切れているかもしれないので GAS の読みへ回す
        if (tbl && tbl.last_col === "Z" && Number(gp.columnCount || 0) > 26) tbl = null;
        onDone({ table: tbl, props: sh.properties || {} });
      });
  }

  function applyLiveSelectionImmediate(live) {
    if (!live || typeof live !== "object") return;
    if (live.range) {
      state.selection = String(live.range).toUpperCase();
      state.scope = Planner.parseSelectionScope ? Planner.parseSelectionScope(state.selection) : {};
      updateSelectionLabel();
      updatePreview();
    }
    if (live.sheet) {
      applyExtSheet(live.sheet);
    }
  }

  function switchTargetInPlace(info) {
    if (!info || !info.id) return;
    var nextId = String(info.id).trim();
    var nextKind = info.kind === "doc" ? "doc" : "sheet";
    var nextSheet = String(info.sheet || "").trim();
    var nextName = String(info.name || "").trim();
    var nextRange = String(info.range || "").trim();
    if (state.target && state.target.id === nextId && (state.target.kind || "sheet") === nextKind) {
      if (nextName && !state.target.name) {
        state.target.name = nextName;
        els.targetNameLabel.textContent = nextName;
      }
      if (nextRange) applyLiveSelectionImmediate({ range: nextRange });
      if (nextKind === "sheet" && nextSheet && applyExtSheet(nextSheet)) {
        onLook(nextSheet, { silentSuccess: true, fast: true });
      }
      return;
    }
    if (typeof dropMacroPre === "function") dropMacroPre();
    state.sheetSnapshot = {};
    state.sheetIdMap = {};
    state.sheetDimsMap = {};
    state.directUndoStack = [];
    state._userSelectedSheet = "";
    state.lastServerSheet = "";
    state.hasExtSheet = false;
    state._pendingLookSheet = "";
    state.table = null;
    state.sheets = [];
    state.curSheet = "";
    state.selection = nextRange ? nextRange.toUpperCase() : "";
    state.scope = (state.selection && Planner.parseSelectionScope) ? Planner.parseSelectionScope(state.selection) : {};
    var nextUrl = nextKind === "doc"
      ? ("https://docs.google.com/document/d/" + nextId + "/edit")
      : ("https://docs.google.com/spreadsheets/d/" + nextId + "/edit");
    state.target = { id: nextId, name: nextName, kind: nextKind, url: nextUrl, sheet: nextSheet };
    els.targetNameLabel.textContent = nextName || (nextKind === "doc" ? "文書を読込中…" : "シートを読込中…");
    updateAutoPanelMode();
    syncSheetSelects();
    updateSelectionLabel();
    updatePreview();
    if (typeof renderQuickCatBar === "function") renderQuickCatBar();
    if (typeof renderQuickList === "function") renderQuickList();
    if (nextSheet) applyExtSheet(nextSheet);

    if (nextKind === "sheet" && state.oauthToken && typeof fetch === "function") {
      var metaUrl = "https://sheets.googleapis.com/v4/spreadsheets/" + encodeURIComponent(nextId) +
        "?fields=" + encodeURIComponent("properties.title,sheets.properties(sheetId,title,index,hidden,gridProperties(rowCount,columnCount))");
      var fastStarted = false;
      var fastGotTable = false;
      var startFastTable = function(shName) {
        if (!shName || fastStarted) return;
        fastStarted = true;
        fetchFastSheetTable(nextId, shName, function(fastRes) {
          if (!state.target || state.target.id !== nextId) return;
          if (fastRes && fastRes.table) {
            fastGotTable = true;
            applyServerState({
              target: { id: nextId, name: state.target.name || nextName || "", kind: "sheet", url: nextUrl, sheet: shName },
              table: fastRes.table
            }, false, shName);
          } else if (hasGasBridge()) {
            callGas("comboLook", { targetId: nextId, sheet: shName, assumeActive: true, fast: true }, function(res) {
              if (!res || res.ok === false || (state.target && state.target.id !== nextId)) return;
              applyServerState(res, false, shName);
            }, function() {});
          }
        });
      };
      if (nextSheet) startFastTable(nextSheet);
      fetch(metaUrl, { method: "GET", cache: "no-store", headers: { "Authorization": "Bearer " + state.oauthToken } })
        .then(function(r) { return r.ok ? r.json() : null; })
        .catch(function() { return null; })
        .then(function(js) {
          if (!js || !Array.isArray(js.sheets) || !js.sheets.length || (state.target && state.target.id !== nextId)) return;
          var props = js.sheets.map(function(s) { return (s && s.properties) || {}; })
            .sort(function(a, b) { return (a.index || 0) - (b.index || 0); });
          var names = props.map(function(p) { return String(p.title || ""); });
          var first = props.filter(function(p) { return !p.hidden; })[0] || props[0];
          var pick = (nextSheet && names.indexOf(nextSheet) >= 0) ? nextSheet : String(first.title || "");
          var titleStr = String((js.properties && js.properties.title) || nextName || "");
          var sInfos = props.map(function(p) {
            var gp = p.gridProperties || {};
            return { name: String(p.title || ""), sheetId: p.sheetId, rows: 0, cols: 0, maxRows: Number(gp.rowCount || 0), maxCols: Number(gp.columnCount || 0) };
          });
          applyServerState({
            target: { id: nextId, name: titleStr, kind: "sheet", url: nextUrl, sheet: pick },
            sheets: names,
            sheetInfos: sInfos
          }, true, pick);
          if (!fastStarted || (pick && pick !== nextSheet)) {
            fastStarted = false;
            fastGotTable = false;
            startFastTable(pick);
          }
        });
      return;
    }
    if (hasGasBridge()) {
      callGas("comboInit", {
        targetId: nextId,
        kind: nextKind,
        sheet: nextSheet,
        assumeActive: true,
        includeQuick: false,
        wantCodes: false,
        includeLearned: false,
        clientStamp: typeof quickClientStamp === "function" ? quickClientStamp() : ""
      }, function(res) {
        if (!res || res.ok === false || (state.target && state.target.id !== nextId)) return;
        applyServerState(res, true, nextSheet);
      }, function() {});
    }
  }

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("message", function(ev) {
      var d = ev && ev.data;
      if (!d || typeof d !== "object") return;
      if (d.type === "GAS_COMBO_SHEET_PUSH" && d.sheet) {
        if (d.range) applyLiveSelectionImmediate({ range: d.range });
        if (applyExtSheet(d.sheet)) {
          onLook(d.sheet, { silentSuccess: true, fast: true });
        }
        return;
      }
      if (d.type === "GAS_COMBO_SEL_PUSH" && d.range) {
        applyLiveSelectionImmediate({ range: d.range, sheet: d.sheet || "" });
        return;
      }
      if (d.type === "GAS_COMBO_TARGET_PUSH" && d.id) {
        if (d.reqId && ev.source) {
          var tgtOrigin = (ev.origin && ev.origin !== "null") ? ev.origin : "*";
          try { ev.source.postMessage({ type: "GAS_COMBO_TARGET_PUSH_ACK", reqId: d.reqId }, tgtOrigin); } catch (_eAck) {}
        }
        switchTargetInPlace(d);
      }
    });
  }

  if (els.chatSubBar) {
    var cSubBtns = els.chatSubBar.querySelectorAll(".chat-sub-btn");
    for (var cs = 0; cs < cSubBtns.length; cs++) {
      cSubBtns[cs].addEventListener("click", function() {
        setChatSubTab(this.getAttribute("data-csub") || "log");
      });
    }
  }

  var tabBtns = document.querySelectorAll(".tab-btn");
  for (var t = 0; t < tabBtns.length; t++) {
    tabBtns[t].addEventListener("click", function() {
      var tab = this.getAttribute("data-tab");
      state._userSwitchedTab = true;
      switchTab(tab);
      if (tab === "list") {
        state.quick.sel = -1;
        renderQuickCatBar();
        renderQuickList();
        if (hasGasBridge() && !state.quick._fetchedOnce) {
          loadQuickList(false);
        }
      }
    });
  }

  els.btnSeiri.addEventListener("click", function() {
    onRunOps([{ shelf: "seiri" }], "【一発整形】データ整理 ＋ 表を整える");
  });
  els.btnDocStyle.addEventListener("click", function() {
    onRunOps([{ shelf: "doc.style" }], "【一発整形】文書の体裁を整える");
  });

  var quickBtns = document.querySelectorAll("#pane-auto .quick-grid .btn");
  for (var q = 0; q < quickBtns.length; q++) {
    quickBtns[q].addEventListener("click", function() {
      var opRaw = this.getAttribute("data-op");
      var action = this.getAttribute("data-action");
      var btnText = this.textContent.trim();
      if (opRaw) {
        try {
          onRunOps(JSON.parse(opRaw), btnText);
        } catch (e) {
          appendLog(els.chatLog, "is-err", "[✗ 操作解析エラー]", formatError(e));
        }
      } else if (action === "look") {
        onLook();
      } else if (action === "undo") {
        onUndo();
      } else if (action === "autoWidth") {
        onAutoWidth();
      } else if (action === "freezeHeader") {
        onFreezeHeader();
      } else if (action === "borders") {
        onBorders();
      } else if (action === "findShelf") {
        onFindShelf();
      }
    });
  }

  function flashBtn(b, t, label) { b.textContent = t; setTimeout(function() { b.textContent = label; }, 1500); }

  els.btnAgain.addEventListener("click", function() {
    var last = state.history.length ? state.history[state.history.length - 1] : "";
    if (!last) { flashBtn(els.btnAgain, "頼みがありません", "もう一度"); return; }
    els.askInput.value = last;
    onRunAsk();
  });

  // 直した所へ移る: シートの名前ボックスに番地を入れる（Chrome の拡張のサイドパネルで開いているとき）
  els.btnGoChanged.addEventListener("click", function() {
    var a1 = state.lastChanged || "";
    if (!a1) { flashBtn(els.btnGoChanged, "まだありません", "直した所"); return; }
    var bang = a1.lastIndexOf("!");
    if (bang > 0) {
      var sh = a1.slice(0, bang).replace(/^'|'$/g, "");
      a1 = "'" + sh.replace(/'/g, "''") + "'!" + a1.slice(bang + 1);
    }
    state.gotoWait = setTimeout(function() {
      state.gotoWait = null;
      flashBtn(els.btnGoChanged, "移れません", "直した所");
      appendLog(els.traceLog, "is-err", "[直した所] " + a1, "拡張から返事がありません（Chrome 拡張のサイドパネルで開いているときだけ効きます。拡張を chrome://extensions で再読み込み）");
    }, 1500);
    try { window.top.postMessage({ type: "GAS_COMBO_GOTO", range: a1 }, "*"); } catch (e) {}
  });
  window.addEventListener("message", function(ev) {
    var d = ev && ev.data;
    if (!d || d.type !== "GAS_COMBO_GOTO_DONE") return;
    if (state.gotoWait) { clearTimeout(state.gotoWait); state.gotoWait = null; }
    flashBtn(els.btnGoChanged, d.ok ? "移りました" : "移れません", "直した所");
    if (!d.ok) appendLog(els.traceLog, "is-err", "[直した所] 移れません", String(d.why || ""));
  });

  els.btnCopyLog.addEventListener("click", function() {
    var b = els.btnCopyLog, label = "会話をコピー";
    var txt = els.chatLog.querySelector(".log-empty") ? "" : String(els.chatLog.innerText || "").trim();
    function flash(t) { b.textContent = t; setTimeout(function() { b.textContent = label; }, 1500); }
    if (!txt) { flash("会話がありません"); return; }
    copyToClipboard(txt).then(function() { flash("コピーしました"); })
      .catch(function(err) { flash("コピー失敗"); });
  });

  els.btnClearLog.addEventListener("click", function() {
    clearLogBox(els.chatLog, "実行結果がここに表示されます。");
  });

  els.btnUseHist.addEventListener("click", function() {
    if (state.selectedHistIdx >= 0 && state.history[state.selectedHistIdx] !== undefined) {
      els.askInput.value = state.history[state.selectedHistIdx];
      updatePreview();
      els.askInput.focus();
    }
  });
  els.btnRerunHist.addEventListener("click", function() {
    if (state.selectedHistIdx >= 0 && state.history[state.selectedHistIdx] !== undefined) {
      els.askInput.value = state.history[state.selectedHistIdx];
      updatePreview();
      onRunAsk();
    }
  });

  els.cfgAiMode.addEventListener("change", updateApiKeyPlaceholder);
  // 方式・モデルは選んだその場で覚える（保存ボタンを押さなくても次に開いたとき残る）
  function autoSaveAiChoice_() {
    rememberModel_();
    state.config.aiMode = els.cfgAiMode.value;
    state.config.aiModel = els.cfgAiModel.value;
    callGas("comboSaveConfig", { aiMode: els.cfgAiMode.value, aiModel: els.cfgAiModel.value }, function() {}, function() {});
  }
  els.cfgAiMode.addEventListener("change", autoSaveAiChoice_);
  els.cfgAiModel.addEventListener("change", autoSaveAiChoice_);
  els.btnSaveConfig.addEventListener("click", onSaveConfig);
  els.btnCheckLocal.addEventListener("click", onCheckLocal);
  if (els.healthBadge) els.healthBadge.addEventListener("click", refreshHealthBadge);

  els.btnNewTalk.addEventListener("click", function() {
    els.askInput.value = "";
    updatePreview();
    clearLogBox(els.chatLog, "実行結果がここに表示されます。");
    setChatSubTab("log");
    switchTab("auto");
    els.askInput.focus();
  });
  els.btnUndo.addEventListener("click", onUndo);
  if (els.btnReload) els.btnReload.addEventListener("click", function() { onInit(true); });


