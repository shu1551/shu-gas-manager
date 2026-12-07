  // ---- GASターボ・エンジン 純JS正本コア (gas_turbo_core.js) ----
  // 外部依存ゼロ。Node.js（GASマネージャー）とブラウザ（GASコンボ）の双方で同一コードを実行する。
  // マクロの元を SpreadsheetApp の代わりで走らせ、書く所はためて最後に 1 回の batchUpdate で撃つ。
  // 未対応の命令や GAS と答えが食い違うおそれのある所に当たったら、何も書かずに本物の GAS へ回す。
  // comboMacroRunnerCore は外の変数を一つも使わない（toString() して Web Worker の中で動かすため）。
  function comboMacroRunnerCore() {
    var CSS = {
      black: "000000", white: "ffffff", red: "ff0000", lime: "00ff00", blue: "0000ff", yellow: "ffff00",
      cyan: "00ffff", aqua: "00ffff", magenta: "ff00ff", fuchsia: "ff00ff", silver: "c0c0c0", gray: "808080",
      grey: "808080", maroon: "800000", olive: "808000", green: "008000", purple: "800080", teal: "008080",
      navy: "000080", orange: "ffa500", pink: "ffc0cb", lightgreen: "90ee90", lightblue: "add8e6",
      lightgray: "d3d3d3", lightgrey: "d3d3d3", lightyellow: "ffffe0", brown: "a52a2a", gold: "ffd700",
      darkgreen: "006400", darkblue: "00008b", darkred: "8b0000", darkgray: "a9a9a9", darkgrey: "a9a9a9",
      skyblue: "87ceeb", violet: "ee82ee", beige: "f5f5dc", khaki: "f0e68c", salmon: "fa8072", coral: "ff7f50",
      tomato: "ff6347", crimson: "dc143c", indigo: "4b0082", lavender: "e6e6fa", ivory: "fffff0",
      whitesmoke: "f5f5f5", gainsboro: "dcdcdc", lightpink: "ffb6c1", lightcyan: "e0ffff", orangered: "ff4500"
    };
    var GAS_GLOBALS = ["Utilities", "PropertiesService", "CacheService", "LockService", "DriveApp", "DocumentApp",
      "SlidesApp", "FormApp", "GmailApp", "MailApp", "CalendarApp", "ContactsApp", "UrlFetchApp", "ScriptApp",
      "Session", "HtmlService", "ContentService", "Charts", "Maps", "LanguageApp", "XmlService", "Jdbc", "Browser",
      "CardService", "Sheets", "Drive", "Docs", "Slides", "Calendar", "Gmail", "Tasks", "BigQuery"];
    var HOST_GLOBALS = ["self", "globalThis", "window", "document", "postMessage", "onmessage", "XMLHttpRequest",
      "fetch", "importScripts", "close", "location", "navigator", "setTimeout", "setInterval", "clearTimeout",
      "clearInterval", "queueMicrotask", "Worker", "WebSocket", "indexedDB", "caches", "OffscreenCanvas", "Blob",
      "URL", "performance", "crypto",
      "process", "global", "Buffer", "require", "module", "exports", "__dirname", "__filename"];
    var FIELDS = "properties(title,locale,timeZone,defaultFormat),sheets(properties(sheetId,title,index,hidden," +
      "gridProperties(rowCount,columnCount,frozenRowCount,frozenColumnCount)),basicFilter,merges,data(startRow,startColumn," +
      "rowMetadata(pixelSize,hiddenByUser),columnMetadata(pixelSize,hiddenByUser),rowData(values(userEnteredValue," +
      "effectiveValue,formattedValue,userEnteredFormat,effectiveFormat(numberFormat),note,textFormatRuns))))";

    function clone(v) { return v === undefined ? undefined : JSON.parse(JSON.stringify(v)); }
    function getPath(o, path) {
      var ps = path.split(".");
      for (var i = 0; i < ps.length; i++) { if (!o || typeof o !== "object") return undefined; o = o[ps[i]]; }
      return o;
    }
    function setPath(obj, path, val) {
      var ps = path.split("."), stack = [obj], o = obj;
      for (var i = 0; i < ps.length - 1; i++) {
        if (!o[ps[i]] || typeof o[ps[i]] !== "object") { if (val === undefined) return; o[ps[i]] = {}; }
        o = o[ps[i]]; stack.push(o);
      }
      if (val === undefined) delete o[ps[ps.length - 1]]; else o[ps[ps.length - 1]] = val;
      for (var j = ps.length - 2; j >= 0; j--) {
        var par = stack[j], k = ps[j];
        if (par[k] && typeof par[k] === "object" && !Object.keys(par[k]).length) delete par[k]; else break;
      }
    }
    function pick(cell, paths) {
      var out = {};
      paths.forEach(function (p) { var v = getPath(cell, p); if (v !== undefined) setPath(out, p, clone(v)); });
      return out;
    }
    function colName(c0) { var s = "", n = c0 + 1; while (n > 0) { var m = (n - 1) % 26; s = String.fromCharCode(65 + m) + s; n = Math.floor((n - 1) / 26); } return s; }
    function colIndex(s) { var n = 0; for (var i = 0; i < s.length; i++) n = n * 26 + (s.charCodeAt(i) - 64); return n - 1; }
    function hex2(n) { return (n < 16 ? "0" : "") + n.toString(16); }
    function rgbHex(rgb) {
      var f = function (v) { return Math.max(0, Math.min(255, Math.round((Number(v) || 0) * 255))); };
      rgb = rgb || {};
      return "#" + hex2(f(rgb.red)) + hex2(f(rgb.green)) + hex2(f(rgb.blue));
    }
    function hexRgb(h) { return { red: parseInt(h.slice(0, 2), 16) / 255, green: parseInt(h.slice(2, 4), 16) / 255, blue: parseInt(h.slice(4, 6), 16) / 255 }; }
    function isInt(v) { return typeof v === "number" && isFinite(v) && Math.floor(v) === v; }
    function normCell(cell) {
      var uf = cell && cell.userEnteredFormat;
      if (!uf) return;
      if (uf.backgroundColor && !uf.backgroundColorStyle) uf.backgroundColorStyle = { rgbColor: uf.backgroundColor };
      delete uf.backgroundColor;
      var tf = uf.textFormat;
      if (tf) {
        if (tf.foregroundColor && !tf.foregroundColorStyle) tf.foregroundColorStyle = { rgbColor: tf.foregroundColor };
        delete tf.foregroundColor;
      }
    }
    function hasContent(cell) {
      if (!cell) return false;
      if (cell.userEnteredValue && Object.keys(cell.userEnteredValue).length) return true;
      if (cell.effectiveValue && Object.keys(cell.effectiveValue).length) return true;
      return false;
    }
    function isSpillCell(cell) {
      return !!(cell && (!cell.userEnteredValue || !Object.keys(cell.userEnteredValue).length) && cell.effectiveValue && Object.keys(cell.effectiveValue).length);
    }
    function isFormula(cell) { return !!(cell && cell.userEnteredValue && cell.userEnteredValue.formulaValue !== undefined); }
    function looksDateNf(nf) {
      if (!nf) return false;
      if (nf.type === "DATE" || nf.type === "TIME" || nf.type === "DATE_TIME") return true;
      var q = String(nf.pattern || "").replace(/"[^"]*"/g, "").replace(/\\./g, "");
      if (/\[(h+|m+|s+)\]/i.test(q)) return true;
      q = q.replace(/\[[^\]]*\]/g, "");
      return /[ydhs]/i.test(q) || /am\/pm/i.test(q);
    }

    function run(job, io) {
      var test = !!job.test, poisoned = "", poisonedCode = "", poisonedDetail = "";
      function classifyFallback(why) {
        var s = String(why || "");
        if (/^(Date|new Date)/.test(s) || s.indexOf("日付・時刻") >= 0) return { code: "DATE_UNSUPPORTED", detail: s };
        if (s.indexOf("ほかのシート") >= 0) return { code: "OTHER_SHEET", detail: s };
        if (s.indexOf("書いたばかりの式") >= 0 || s.indexOf("書いた後の式のセル") >= 0) return { code: "FORMULA_RECALC", detail: s };
        if (s.indexOf("大きいシート") >= 0) return { code: "LARGE_SHEET_BOUND", detail: s };
        if (s.indexOf("読めません") >= 0 || s.indexOf("読んだ範囲がずれています") >= 0) return { code: "IO_ERROR", detail: s };
        if (s.indexOf("棚を呼ぶマクロ") >= 0) return { code: "SHELF_CALL", detail: s };
        if (s.indexOf("テーマの色") >= 0 || s.indexOf("文字ごとに書式") >= 0 || s.indexOf("既定") >= 0 || s.indexOf("結合のある所") >= 0 || s.indexOf("見え方") >= 0) return { code: "FORMAT_EDGE", detail: s };
        if (/^(eval・async|Promise|関数「|関数の名前の形|シートが分からない)/.test(s)) return { code: "SYNTAX_OR_ENV", detail: s };
        if (/^エラー:/.test(s)) return { code: "RUNTIME_ERROR", detail: s };
        return { code: "UNSUPPORTED_DETAIL", detail: s };
      }
      function fail(why, code, detail) {
        if (!test && !poisoned) {
          poisoned = String(why);
          if (code) {
            poisonedCode = String(code);
            poisonedDetail = String(detail || why);
          } else {
            var cl = classifyFallback(why);
            poisonedCode = cl.code;
            poisonedDetail = cl.detail;
          }
        }
        throw new Error("UNSUPPORTED: " + why);
      }
      var base = "https://sheets.googleapis.com/v4/spreadsheets/" + encodeURIComponent(job.ssId || "");
      var RealDate = Date;
      var TZ_OFFSET_MIN = { "Asia/Tokyo": 540, "Japan": 540, "UTC": 0, "GMT": 0, "Etc/GMT": 0, "Etc/UTC": 0, "Asia/Seoul": 540, "Asia/Singapore": 480, "Asia/Shanghai": 480, "Asia/Taipei": 480 };
      function getTzMin() {
        var tz = props && props.timeZone;
        if (!tz || !Object.prototype.hasOwnProperty.call(TZ_OFFSET_MIN, tz)) return null;
        var sheetOff = TZ_OFFSET_MIN[tz];
        // JS の Date.getHours() 等は実行環境のローカル TZ を使うため、シート TZ と一致（かつ夏時間なし）のときのみ許可
        var janOff = -new RealDate(2026, 0, 1).getTimezoneOffset();
        var julOff = -new RealDate(2026, 6, 1).getTimezoneOffset();
        if (janOff !== julOff || janOff !== sheetOff) return null;
        return sheetOff;
      }
      function serialToDate(serial) {
        var tzMin = getTzMin();
        if (tzMin === null) fail("日付・時刻の値（未対応タイムゾーン）", "DATE_UNSUPPORTED", "timeZone:" + ((props && props.timeZone) || ""));
        return new RealDate(Math.round(RealDate.UTC(1899, 11, 30) + serial * 86400000 - tzMin * 60000));
      }
      function dateToSerial(d) {
        var tzMin = getTzMin();
        if (tzMin === null) fail("日付・時刻の書き込み（未対応タイムゾーン）", "DATE_UNSUPPORTED", "timeZone:" + ((props && props.timeZone) || ""));
        var ms = d.getTime();
        if (!isFinite(ms)) fail("不正な Date", "DATE_UNSUPPORTED", "Invalid Date");
        return (ms + tzMin * 60000 - RealDate.UTC(1899, 11, 30)) / 86400000;
      }
      var props = null, models = {}, reqs = [], undos = [], undoStarts = [], changed = [], touched = {}, toasts = [], logs = [];
      reqs.push = function (r) { undoStarts.push(undos.length); return Array.prototype.push.call(reqs, r); };
      var diffMap = {}, dimChangeCount = 0, structCleared = 0, structOverwrite = 0, structSamples = [];
      var valuesDirty = false, usedDeleteOp = false, loads = 0;
      var activeName = String(job.sheetName || "");
      var preMap = {}, preKnown = {};
      function indexPreJson(js) {
        if (!js || typeof js !== "object") return;
        if (js.properties && !props) props = js.properties;
        if (Array.isArray(js.sheets)) {
          js.sheets.forEach(function (sh) {
            if (sh && sh.properties && sh.properties.title) {
              var nm = sh.properties.title;
              preMap[nm] = { properties: js.properties || props, sheets: [sh] };
              preKnown[nm] = true;
            }
          });
        }
      }
      indexPreJson(job.pre);
      if (job.preSheets && typeof job.preSheets === "object") {
        Object.keys(job.preSheets).forEach(function (k) { indexPreJson(job.preSheets[k]); });
      }
      var allSheetNames = Array.isArray(job.allSheetNames) ? job.allSheetNames.map(String) : null;

      function getJson(url) {
        var r;
        try { r = io.http("GET", url); } catch (e) { fail("読めません（" + ((e && e.message) || e) + "）"); }
        loads++;
        if (!r || r.status !== 200 || !r.json) fail("読めません（HTTP " + (r && r.status) + "）");
        return r.json;
      }
      function model(name) { return models[name] || (models[name] = { name: name, loaded: false, flags: {}, obj: null }); }
      function parsePartialBounds(a1) {
        var m = /^([A-Z]{1,3})(\d+)(?::([A-Z]{1,3})(\d+))?$/.exec(String(a1 || "").trim().toUpperCase());
        if (!m) return null;
        var c1 = colIndex(m[1]), r1 = +m[2] - 1;
        var c2 = m[3] ? colIndex(m[3]) : c1, r2 = m[4] ? +m[4] - 1 : r1;
        return { r1: Math.min(r1, r2), c1: Math.min(c1, c2), r2: Math.max(r1, r2), c2: Math.max(c1, c2) };
      }
      function load(S) {
        if (S.loaded) return S;
        var q = "'" + S.name.replace(/'/g, "''") + "'";
        var pRange = (S.name === activeName && job.partialRange) ? String(job.partialRange) : "";
        var pBounds = pRange ? parsePartialBounds(pRange) : null;
        if (pRange && !pBounds) fail("部分読みの範囲が不正です");
        var js;
        if (Object.prototype.hasOwnProperty.call(preMap, S.name) && preMap[S.name]) {
          js = preMap[S.name];
          preMap[S.name] = null;
        } else {
          var qTarget = pRange ? (q + "!" + pRange) : q;
          js = getJson(base + "?ranges=" + encodeURIComponent(qTarget) + "&fields=" + encodeURIComponent(FIELDS));
        }
        if (js.properties) props = js.properties;
        var sh = js.sheets && js.sheets[0];
        if (!sh || !sh.properties || sh.properties.title !== S.name) fail("シート「" + S.name + "」を読めません");
        var p = sh.properties, gp = p.gridProperties || {};
        S.id = p.sheetId; S.index = p.index || 0;
        S.rowCount = gp.rowCount || 0; S.colCount = gp.columnCount || 0;
        S.frozenRows = gp.frozenRowCount || 0; S.frozenCols = gp.frozenColumnCount || 0;
        S.partial = !!pBounds;
        S.bounds = pBounds;
        var dataArr = sh.data || [{}];
        if (!S.partial) {
          var d = dataArr[0] || {};
          if (d.startRow || d.startColumn) fail("読んだ範囲がずれています");
          S.rows = (d.rowData || []).map(function (row) { return (row && row.values) || []; });
          S.rows.forEach(function (row) { row.forEach(normCell); });
          S.rowPx = (d.rowMetadata || []).map(function (m) { return m && m.pixelSize; });
          S.colPx = (d.columnMetadata || []).map(function (m) { return m && m.pixelSize; });
          S.rowHidden = (d.rowMetadata || []).map(function (m) { return !!(m && m.hiddenByUser); });
          S.colHidden = (d.columnMetadata || []).map(function (m) { return !!(m && m.hiddenByUser); });
        } else {
          S.rows = []; S.rowPx = []; S.colPx = []; S.rowHidden = []; S.colHidden = [];
          dataArr.forEach(function (d) {
            if (!d) return;
            var sr = d.startRow || 0, sc = d.startColumn || 0;
            (d.rowData || []).forEach(function (row, ri) {
              var vals = (row && row.values) || [];
              if (!vals.length) return;
              var dst = S.rows[sr + ri] || (S.rows[sr + ri] = []);
              vals.forEach(function (cell, ci) {
                if (cell) { normCell(cell); dst[sc + ci] = cell; }
              });
            });
            (d.rowMetadata || []).forEach(function (m, ri) {
              if (m && typeof m.pixelSize === "number") S.rowPx[sr + ri] = m.pixelSize;
              if (m) S.rowHidden[sr + ri] = !!m.hiddenByUser;
            });
            (d.columnMetadata || []).forEach(function (m, ci) {
              if (m && typeof m.pixelSize === "number") S.colPx[sc + ci] = m.pixelSize;
              if (m) S.colHidden[sc + ci] = !!m.hiddenByUser;
            });
          });
        }
        S.merges = (sh.merges || []).map(function (m) {
          return { r1: m.startRowIndex || 0, c1: m.startColumnIndex || 0, r2: (m.endRowIndex || 1) - 1, c2: (m.endColumnIndex || 1) - 1 };
        });
        S.basicFilter = sh.basicFilter ? clone(sh.basicFilter) : null;
        S.structShifted = false;
        rebuildMergeAt(S);
        S.loaded = true;
        return S;
      }
      function rebuildMergeAt(S) {
        S.mergeAt = {};
        (S.merges || []).forEach(function (m) {
          for (var r = m.r1; r <= m.r2; r++) for (var c = m.c1; c <= m.c2; c++) S.mergeAt[r + "," + c] = m;
        });
      }
      function cellAt(S, r, c) { var row = S.rows[r]; return (row && row[c]) || null; }
      function ensureCell(S, r, c) {
        var row = S.rows[r] || (S.rows[r] = []);
        return row[c] || (row[c] = {});
      }
      function flagOf(S, r, c) { return S.flags[r + "," + c] || null; }
      function flag(S, r, c) { var k = r + "," + c; return S.flags[k] || (S.flags[k] = {}); }
      function df() { return (props && props.defaultFormat) || {}; }
      function lastOf(S) {
        if (S.partial) fail("大きいシートで全体の最終行・列を見るマクロ");
        var lr = 0, lc = 0;
        S.rows.forEach(function (row, r) { if (!row) return; row.forEach(function (cell, c) { if (hasContent(cell)) { if (r + 1 > lr) lr = r + 1; if (c + 1 > lc) lc = c + 1; } }); });
        return { r: lr, c: lc };
      }
      // 書いた後の式のセルは、値・見える文字・書式の答えが分からない（GAS は計算し直す）
      function guardDerived(S, r, c, cell, what) {
        var f = flagOf(S, r, c);
        if (f && f.wf) fail(what + "（書いたばかりの式）");
        if (isFormula(cell) && (valuesDirty || (f && f.efu))) fail(what + "（書いた後の式のセル）");
      }
      function effNf(cell) {
        return (cell && ((cell.effectiveFormat && cell.effectiveFormat.numberFormat) || (cell.userEnteredFormat && cell.userEnteredFormat.numberFormat))) || null;
      }

      // ---- 第3段階: 軽量純JS数式評価エンジン（定番関数は手元計算・未対応は安全フォールバック） ----
      function mkFmlErr(code) { return { __fmlErr: String(code) }; }
      function isFmlErr(v) { return !!(v && typeof v === "object" && v.__fmlErr); }
      function isFmlRange(v) { return !!(v && typeof v === "object" && v.__fmlRange); }
      function fmlNum(v) {
        if (isFmlErr(v)) return v;
        if (v === "" || v === null || v === undefined) return 0;
        if (typeof v === "number") return v;
        if (typeof v === "boolean") return v ? 1 : 0;
        if (typeof v === "string") {
          var s = v.trim();
          if (s === "") return 0;
          if (/^-?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(s)) return Number(s);
        }
        return mkFmlErr("#VALUE!");
      }
      function fmlStr(v) {
        if (isFmlErr(v)) return v;
        if (v === null || v === undefined) return "";
        if (typeof v === "boolean") return v ? "TRUE" : "FALSE";
        return String(v);
      }
      function fmlBool(v) {
        if (isFmlErr(v)) return v;
        if (v === null || v === undefined) return false;
        if (typeof v === "boolean") return v;
        if (typeof v === "number") return v !== 0;
        if (typeof v === "string") {
          var u = v.trim().toUpperCase();
          if (u === "TRUE") return true;
          if (u === "FALSE") return false;
        }
        return mkFmlErr("#VALUE!");
      }
      function fmlEq(a, b) {
        if (a === null) return b === null || b === 0 || b === "" || b === false;
        if (b === null) return a === 0 || a === "" || a === false;
        if (typeof a === "string" && typeof b === "string") return a.toLowerCase() === b.toLowerCase();
        return a === b;
      }
      function fmlLookupEq(cellV, keyV) {
        if (cellV === null || keyV === null) return false;
        if (typeof cellV === "string" && typeof keyV === "string") return cellV.toLowerCase() === keyV.toLowerCase();
        return cellV === keyV;
      }
      function fmlCmp(a, b) {
        if (a === null) a = (typeof b === "string") ? "" : (typeof b === "boolean" ? false : 0);
        if (b === null) b = (typeof a === "string") ? "" : (typeof a === "boolean" ? false : 0);
        if (typeof a === "number" && typeof b === "number") return a - b;
        if (typeof a === "string" && typeof b === "string") {
          var la = a.toLowerCase(), lb = b.toLowerCase();
          return la < lb ? -1 : (la > lb ? 1 : 0);
        }
        if (typeof a === "boolean" && typeof b === "boolean") return (a ? 1 : 0) - (b ? 1 : 0);
        var rank = function (x) { return typeof x === "number" ? 0 : (typeof x === "string" ? 1 : 2); };
        return rank(a) - rank(b);
      }
      function matchCriteria(val, crit) {
        if (crit === null || crit === undefined || crit === "" || crit === "=") return val === null || val === "";
        if (crit === "<>") return val !== null && val !== "";
        if (typeof crit === "string") {
          var m = /^(<=|>=|<>|<|>|=)(.*)$/.exec(crit);
          if (m) {
            var op = m[1], rhsRaw = m[2], trimmed = rhsRaw.trim();
            var isNum = trimmed !== "" && /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(trimmed);
            var uRhs = trimmed.toUpperCase();
            var isBool = (uRhs === "TRUE" || uRhs === "FALSE");
            var rhs = isNum ? Number(trimmed) : (isBool ? (uRhs === "TRUE") : rhsRaw);
            if (op === "=") {
              if (val === null) return false;
              return (typeof val === "string" && typeof rhs === "string") ? val.toLowerCase() === rhs.toLowerCase() : val === rhs;
            }
            if (op === "<>") {
              if (val === null) return true;
              return !((typeof val === "string" && typeof rhs === "string") ? val.toLowerCase() === rhs.toLowerCase() : val === rhs);
            }
            if (val === null) return false;
            if (typeof rhs === "number") {
              if (typeof val !== "number") return false;
              var dn = val - rhs;
              return op === "<" ? dn < 0 : (op === "<=" ? dn <= 0 : (op === ">" ? dn > 0 : dn >= 0));
            }
            if (typeof rhs === "string") {
              if (typeof val !== "string") return false;
              var ds = fmlCmp(val, rhs);
              return op === "<" ? ds < 0 : (op === "<=" ? ds <= 0 : (op === ">" ? ds > 0 : ds >= 0));
            }
            if (typeof val !== "boolean") return false;
            var db = (val ? 1 : 0) - (rhs ? 1 : 0);
            return op === "<" ? db < 0 : (op === "<=" ? db <= 0 : (op === ">" ? db > 0 : db >= 0));
          }
          if (val === null) return false;
          var trC = crit.trim();
          if (/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(trC)) {
            if (val === Number(trC)) return true;
          }
          return typeof val === "string" && val.toLowerCase() === crit.toLowerCase();
        }
        if (val === null) return false;
        return val === crit;
      }
      function tokenizeFormula(expr) {
        var s = String(expr || "");
        if (s.charAt(0) === "=") s = s.slice(1);
        var toks = [], i = 0, n = s.length;
        while (i < n) {
          var ch = s.charAt(i);
          if (/\s/.test(ch)) { i++; continue; }
          if (ch === '"') {
            var j = i + 1, buf = "";
            while (j < n) {
              if (s.charAt(j) === '"') {
                if (j + 1 < n && s.charAt(j + 1) === '"') { buf += '"'; j += 2; continue; }
                break;
              }
              buf += s.charAt(j++);
            }
            if (j >= n) fail("数式の文字列が閉じていない", "FORMULA_RECALC", "unterminated_string");
            toks.push({ t: "str", v: buf });
            i = j + 1; continue;
          }
          if (ch === "'") {
            var j2 = i + 1, sbuf = "";
            while (j2 < n) {
              if (s.charAt(j2) === "'") {
                if (j2 + 1 < n && s.charAt(j2 + 1) === "'") { sbuf += "'"; j2 += 2; continue; }
                break;
              }
              sbuf += s.charAt(j2++);
            }
            if (j2 >= n || s.charAt(j2 + 1) !== "!") fail("数式のシート参照", "FORMULA_RECALC", "quoted_sheet");
            toks.push({ t: "sheet", v: sbuf });
            i = j2 + 2; continue;
          }
          var two = s.slice(i, i + 2);
          if (two === "<=" || two === ">=" || two === "<>") { toks.push({ t: "op", v: two }); i += 2; continue; }
          if ("+-*/^&=<>(),:".indexOf(ch) >= 0) { toks.push({ t: ch === "(" || ch === ")" || ch === "," || ch === ":" ? ch : "op", v: ch }); i++; continue; }
          if (/[0-9.]/.test(ch)) {
            var mNum = /^(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?/.exec(s.slice(i));
            if (mNum) { toks.push({ t: "num", v: Number(mNum[0]) }); i += mNum[0].length; continue; }
          }
          var mId = /^[\$A-Za-z0-9_\u0080-\uffff]+/.exec(s.slice(i));
          if (mId) {
            var id = mId[0];
            i += id.length;
            if (i < n && s.charAt(i) === "!") {
              toks.push({ t: "sheet", v: id });
              i++; continue;
            }
            toks.push({ t: "id", v: id });
            continue;
          }
          fail("数式の記号: " + ch, "FORMULA_RECALC", "token:" + ch);
        }
        return toks;
      }
      function parseCellRefId(id) {
        var m = /^\$?([A-Za-z]{1,3})\$?(\d+)$/.exec(String(id || ""));
        if (!m) return null;
        return { r: +m[2] - 1, c: colIndex(m[1].toUpperCase()) };
      }
      function evalFormulaCell(S, r, c, visited, depth, asFml) {
        if (S.structShifted) fail("行・列変更後の数式セル", "FORMULA_RECALC", "struct_shifted");
        if (depth > 32) fail("数式の再帰が深すぎる", "FORMULA_RECALC", "depth");
        var key = S.name + "\0" + r + "," + c;
        if (visited[key]) fail("数式の循環参照", "FORMULA_RECALC", "circular:" + colName(c) + (r + 1));
        var cell = cellAt(S, r, c);
        if (!isFormula(cell)) return gValueRaw(S, r, c, visited, depth, asFml);
        if (looksDateNf(effNf(cell))) fail("日付書式の数式セル", "FORMULA_RECALC", "date_formula");
        var fml = cell.userEnteredValue.formulaValue;
        visited[key] = true;
        function exportLoadedSheets() {
          Object.keys(preKnown).forEach(function (kn) {
            var smPre = model(kn);
            if (!smPre.loaded) load(smPre);
          });
          var outM = {}, hasPartial = false;
          Object.keys(models).forEach(function (nm) {
            var sm = models[nm];
            if (!sm || !sm.loaded) return;
            if (sm.partial) { hasPartial = true; return; }
            var grid = [];
            for (var rr = 0; rr < sm.rows.length; rr++) {
              var srcR = sm.rows[rr] || [], dstR = [];
              for (var cc = 0; cc < srcR.length; cc++) {
                var ce = srcR[cc];
                var uv = ce && ce.userEnteredValue;
                if (!uv) dstR.push(null);
                else if (uv.formulaValue !== undefined) dstR.push(uv.formulaValue);
                else if (uv.numberValue !== undefined) dstR.push(uv.numberValue);
                else if (uv.stringValue !== undefined) dstR.push(uv.stringValue);
                else if (uv.boolValue !== undefined) dstR.push(uv.boolValue);
                else dstR.push(null);
              }
              grid.push(dstR);
            }
            outM[nm] = grid;
          });
          return hasPartial ? {} : outM;
        }
        try {
          var toks = tokenizeFormula(fml);
          var pos = 0;
          function peek() { return pos < toks.length ? toks[pos] : null; }
          function next() { return pos < toks.length ? toks[pos++] : null; }
          function cellVal(shM, rr, cc) {
            load(shM);
            if (rr < 0 || cc < 0 || rr >= shM.rowCount || cc >= shM.colCount) return mkFmlErr("#REF!");
            if (shM.partial && shM.bounds && (rr < shM.bounds.r1 || cc < shM.bounds.c1 || rr > shM.bounds.r2 || cc > shM.bounds.c2)) {
              fail("大きいシートの数式参照", "FORMULA_RECALC", "partial_ref");
            }
            return gValueRaw(shM, rr, cc, visited, depth + 1, true);
          }
          function scalar(v) {
            if (isFmlRange(v)) {
              if (v.r1 === v.r2 && v.c1 === v.c2) return cellVal(v.S, v.r1, v.c1);
              fail("配列数式のスカラー評価", "FORMULA_RECALC", "array_scalar");
            }
            return v;
          }
          function collectRange(rg) {
            var out = [];
            for (var rr = rg.r1; rr <= rg.r2; rr++) {
              for (var cc = rg.c1; cc <= rg.c2; cc++) out.push(cellVal(rg.S, rr, cc));
            }
            return out;
          }
          function evalFn(fnName, argNodes) {
            var U = fnName.toUpperCase();
            if (U === "IF") {
              if (argNodes.length < 2 || argNodes.length > 3) fail("IF の引数", "FORMULA_RECALC", "fn:IF");
              var cond = fmlBool(scalar(argNodes[0]()));
              if (isFmlErr(cond)) return cond;
              return cond ? scalar(argNodes[1]()) : (argNodes.length === 3 ? scalar(argNodes[2]()) : false);
            }
            if (U === "IFS") {
              if (argNodes.length < 2 || argNodes.length % 2 !== 0) fail("IFS の引数", "FORMULA_RECALC", "fn:IFS");
              for (var ii = 0; ii < argNodes.length; ii += 2) {
                var ic = fmlBool(scalar(argNodes[ii]()));
                if (isFmlErr(ic)) return ic;
                if (ic) return scalar(argNodes[ii + 1]());
              }
              return mkFmlErr("#N/A");
            }
            if (U === "IFERROR") {
              if (argNodes.length < 1 || argNodes.length > 2) fail("IFERROR の引数", "FORMULA_RECALC", "fn:IFERROR");
              var v0 = scalar(argNodes[0]());
              if (!isFmlErr(v0)) return v0;
              return argNodes.length === 2 ? scalar(argNodes[1]()) : "";
            }
            var args = argNodes.map(function (fn) { return fn(); });
            if (U === "SUM" || U === "AVERAGE" || U === "COUNT" || U === "MIN" || U === "MAX") {
              var nums = [];
              for (var ai = 0; ai < args.length; ai++) {
                var a = args[ai];
                if (isFmlRange(a)) {
                  var arr = collectRange(a);
                  for (var k = 0; k < arr.length; k++) {
                    if (isFmlErr(arr[k])) { if (U === "COUNT") continue; return arr[k]; }
                    if (typeof arr[k] === "number") nums.push(arr[k]);
                  }
                } else {
                  if (isFmlErr(a)) { if (U === "COUNT") continue; return a; }
                  if (a !== "" && a !== null) {
                    var nm = fmlNum(a);
                    if (isFmlErr(nm)) { if (U === "COUNT") continue; return nm; }
                    nums.push(nm);
                  }
                }
              }
              if (U === "COUNT") return nums.length;
              if (U === "SUM") { var sm = 0; for (var j = 0; j < nums.length; j++) sm += nums[j]; return sm; }
              if (U === "AVERAGE") { if (!nums.length) return mkFmlErr("#DIV/0!"); var sm2 = 0; for (var j2 = 0; j2 < nums.length; j2++) sm2 += nums[j2]; return sm2 / nums.length; }
              if (U === "MIN") return nums.length ? Math.min.apply(null, nums) : 0;
              if (U === "MAX") return nums.length ? Math.max.apply(null, nums) : 0;
            }
            if (U === "COUNTA" || U === "COUNTBLANK") {
              var cnt = 0;
              for (var ci = 0; ci < args.length; ci++) {
                var ca = args[ci];
                var items = isFmlRange(ca) ? collectRange(ca) : [ca];
                for (var ck = 0; ck < items.length; ck++) {
                  var isEmpty = items[ck] === "" || items[ck] === null || items[ck] === undefined;
                  if (U === "COUNTA" ? !isEmpty : isEmpty) cnt++;
                }
              }
              return cnt;
            }
            if (U === "SUMIF" || U === "COUNTIF") {
              if (U === "COUNTIF" && args.length !== 2) fail("COUNTIF の引数", "FORMULA_RECALC", "fn:COUNTIF");
              if (U === "SUMIF" && (args.length < 2 || args.length > 3)) fail("SUMIF の引数", "FORMULA_RECALC", "fn:SUMIF");
              var rCrit = args[0], critVal = scalar(args[1]);
              if (isFmlErr(critVal)) return critVal;
              if (typeof critVal === "string" && /[*?~]/.test(critVal)) {
                if (io && typeof io.evalFormula === "function") throw { __extFormula: U + "_wildcard" };
                fail(U + " のワイルドカード条件", "FORMULA_RECALC", "wildcard:" + U);
              }
              if (!isFmlRange(rCrit)) fail(U + " の範囲", "FORMULA_RECALC", "fn:" + U);
              var rSum = (U === "SUMIF" && args.length === 3) ? args[2] : rCrit;
              if (!isFmlRange(rSum)) fail("SUMIF の合計範囲", "FORMULA_RECALC", "fn:SUMIF");
              var acc = 0, hits = 0;
              var nr = rCrit.r2 - rCrit.r1 + 1, nc = rCrit.c2 - rCrit.c1 + 1;
              for (var dr = 0; dr < nr; dr++) {
                for (var dc = 0; dc < nc; dc++) {
                  var cv = cellVal(rCrit.S, rCrit.r1 + dr, rCrit.c1 + dc);
                  if (isFmlErr(cv)) continue;
                  if (matchCriteria(cv, critVal)) {
                    hits++;
                    if (U === "SUMIF") {
                      var sv = cellVal(rSum.S, rSum.r1 + dr, rSum.c1 + dc);
                      if (isFmlErr(sv)) return sv;
                      if (typeof sv === "number") acc += sv;
                    }
                  }
                }
              }
              return U === "COUNTIF" ? hits : acc;
            }
            if (U === "AND" || U === "OR") {
              var resB = (U === "AND");
              for (var bi = 0; bi < args.length; bi++) {
                var itemsB = isFmlRange(args[bi]) ? collectRange(args[bi]) : [args[bi]];
                for (var bk = 0; bk < itemsB.length; bk++) {
                  if (itemsB[bk] === "" || itemsB[bk] === null) continue;
                  var bv = fmlBool(itemsB[bk]);
                  if (isFmlErr(bv)) return bv;
                  if (U === "AND" && !bv) resB = false;
                  if (U === "OR" && bv) resB = true;
                }
              }
              return resB;
            }
            if (U === "NOT") {
              if (args.length !== 1) fail("NOT の引数", "FORMULA_RECALC", "fn:NOT");
              var nb = fmlBool(scalar(args[0]));
              return isFmlErr(nb) ? nb : !nb;
            }
            if (U === "ROUND" || U === "ROUNDUP" || U === "ROUNDDOWN") {
              if (args.length < 1 || args.length > 2) fail(U + " の引数", "FORMULA_RECALC", "fn:" + U);
              var rn = fmlNum(scalar(args[0])), rd = args.length === 2 ? fmlNum(scalar(args[1])) : 0;
              if (isFmlErr(rn)) return rn;
              if (isFmlErr(rd)) return rd;
              var digs = Math.trunc(rd);
              if (Math.abs(digs) > 15) fail(U + " の桁数", "FORMULA_RECALC", "fn:" + U);
              var shDec = function (x, exp) {
                if (x === 0 || !isFinite(x) || exp === 0) return x;
                var ps = String(x).split(/[eE]/);
                return Number(ps[0] + "e" + ((ps[1] ? Number(ps[1]) : 0) + exp));
              };
              var scaled = shDec(rn, digs);
              if (!isFinite(scaled)) fail(U + " の桁あふれ", "FORMULA_RECALC", "fn:" + U);
              var rInt;
              if (U === "ROUND") rInt = scaled >= 0 ? Math.floor(scaled + 0.5) : Math.ceil(scaled - 0.5);
              else if (U === "ROUNDUP") rInt = scaled >= 0 ? Math.ceil(scaled) : Math.floor(scaled);
              else rInt = scaled >= 0 ? Math.floor(scaled) : Math.ceil(scaled);
              return shDec(rInt, -digs);
            }
            if (U === "ABS") {
              if (args.length !== 1) fail("ABS の引数", "FORMULA_RECALC", "fn:ABS");
              var an = fmlNum(scalar(args[0]));
              return isFmlErr(an) ? an : Math.abs(an);
            }
            if (U === "MOD") {
              if (args.length !== 2) fail("MOD の引数", "FORMULA_RECALC", "fn:MOD");
              var ma = fmlNum(scalar(args[0])), mb = fmlNum(scalar(args[1]));
              if (isFmlErr(ma)) return ma;
              if (isFmlErr(mb)) return mb;
              if (mb === 0) return mkFmlErr("#DIV/0!");
              var q = ma / mb, qRnd = Math.round(q);
              if (Math.abs(q - qRnd) <= 1e-12 * Math.max(1, Math.abs(qRnd))) q = qRnd;
              var rem = ma - mb * Math.floor(q);
              return Math.abs(rem) <= 1e-12 * Math.max(1, Math.abs(ma), Math.abs(mb)) ? 0 : Number(rem.toPrecision(12));
            }
            if (U === "VLOOKUP") {
              if (args.length < 3 || args.length > 4) fail("VLOOKUP の引数", "FORMULA_RECALC", "fn:VLOOKUP");
              var isSorted = args.length === 4 ? fmlBool(scalar(args[3])) : true;
              if (isFmlErr(isSorted)) return isSorted;
              if (isSorted) fail("VLOOKUP の近似一致", "FORMULA_RECALC", "fn:VLOOKUP_approx");
              var keyV = scalar(args[0]), tbl = args[1], colIdxV = fmlNum(scalar(args[2]));
              if (isFmlErr(keyV)) return keyV;
              if (isFmlErr(colIdxV)) return colIdxV;
              if (typeof keyV === "string" && /[*?~]/.test(keyV)) {
                if (io && typeof io.evalFormula === "function") throw { __extFormula: "VLOOKUP_wildcard" };
                fail("VLOOKUP のワイルドカード検索", "FORMULA_RECALC", "wildcard:VLOOKUP");
              }
              if (!isFmlRange(tbl)) fail("VLOOKUP の範囲", "FORMULA_RECALC", "fn:VLOOKUP");
              var ci0 = Math.trunc(colIdxV) - 1;
              if (ci0 < 0 || tbl.c1 + ci0 > tbl.c2) return mkFmlErr("#REF!");
              for (var vr = tbl.r1; vr <= tbl.r2; vr++) {
                var kv = cellVal(tbl.S, vr, tbl.c1);
                if (!isFmlErr(kv) && fmlLookupEq(kv, keyV)) return cellVal(tbl.S, vr, tbl.c1 + ci0);
              }
              return mkFmlErr("#N/A");
            }
            if (U === "MATCH") {
              if (args.length < 2 || args.length > 3) fail("MATCH の引数", "FORMULA_RECALC", "fn:MATCH");
              var mType = args.length === 3 ? fmlNum(scalar(args[2])) : 1;
              if (isFmlErr(mType)) return mType;
              if (mType !== 0) fail("MATCH の近似一致", "FORMULA_RECALC", "fn:MATCH_approx");
              var mk = scalar(args[0]), mRg = args[1];
              if (isFmlErr(mk)) return mk;
              if (typeof mk === "string" && /[*?~]/.test(mk)) {
                if (io && typeof io.evalFormula === "function") throw { __extFormula: "MATCH_wildcard" };
                fail("MATCH のワイルドカード検索", "FORMULA_RECALC", "wildcard:MATCH");
              }
              if (!isFmlRange(mRg) || (mRg.r1 !== mRg.r2 && mRg.c1 !== mRg.c2)) fail("MATCH の範囲", "FORMULA_RECALC", "fn:MATCH");
              var listM = collectRange(mRg);
              for (var mi = 0; mi < listM.length; mi++) {
                if (!isFmlErr(listM[mi]) && fmlLookupEq(listM[mi], mk)) return mi + 1;
              }
              return mkFmlErr("#N/A");
            }
            if (U === "INDEX") {
              if (args.length < 2 || args.length > 3) fail("INDEX の引数", "FORMULA_RECALC", "fn:INDEX");
              var idxRg = args[0], rOff = fmlNum(scalar(args[1])), cOff = args.length === 3 ? fmlNum(scalar(args[2])) : null;
              if (isFmlErr(rOff)) return rOff;
              if (cOff !== null && isFmlErr(cOff)) return cOff;
              if (!isFmlRange(idxRg)) fail("INDEX の範囲", "FORMULA_RECALC", "fn:INDEX");
              var ri = Math.trunc(rOff), ci;
              if (cOff === null) {
                if (idxRg.r1 === idxRg.r2 && idxRg.c1 < idxRg.c2) { ci = ri; ri = 1; }
                else { ci = 1; }
              } else {
                ci = Math.trunc(cOff);
              }
              if (ri === 0 || ci === 0) fail("INDEX の0指定（行・列全体参照）", "FORMULA_RECALC", "fn:INDEX_zero");
              var tr = idxRg.r1 + ri - 1, tc = idxRg.c1 + ci - 1;
              if (tr < idxRg.r1 || tr > idxRg.r2 || tc < idxRg.c1 || tc > idxRg.c2) return mkFmlErr("#REF!");
              return cellVal(idxRg.S, tr, tc);
            }
            if (U === "LEN") { var ls = fmlStr(scalar(args[0])); return isFmlErr(ls) ? ls : ls.length; }
            if (U === "TRIM") { var ts = fmlStr(scalar(args[0])); return isFmlErr(ts) ? ts : ts.trim().replace(/ +/g, " "); }
            if (U === "UPPER") { var us = fmlStr(scalar(args[0])); return isFmlErr(us) ? us : us.toUpperCase(); }
            if (U === "LOWER") { var lws = fmlStr(scalar(args[0])); return isFmlErr(lws) ? lws : lws.toLowerCase(); }
            if (U === "LEFT" || U === "RIGHT") {
              var s0 = fmlStr(scalar(args[0])), n0 = args.length >= 2 ? fmlNum(scalar(args[1])) : 1;
              if (isFmlErr(s0)) return s0;
              if (isFmlErr(n0)) return n0;
              var nn = Math.max(0, Math.trunc(n0));
              return U === "LEFT" ? s0.slice(0, nn) : (nn === 0 ? "" : s0.slice(-nn));
            }
            if (U === "MID") {
              var ms0 = fmlStr(scalar(args[0])), st0 = fmlNum(scalar(args[1])), ln0 = fmlNum(scalar(args[2]));
              if (isFmlErr(ms0)) return ms0;
              if (isFmlErr(st0)) return st0;
              if (isFmlErr(ln0)) return ln0;
              return ms0.slice(Math.max(0, Math.trunc(st0) - 1), Math.max(0, Math.trunc(st0) - 1) + Math.max(0, Math.trunc(ln0)));
            }
            if (U === "CONCATENATE") {
              var outS = "";
              for (var si = 0; si < args.length; si++) {
                var itemsS = isFmlRange(args[si]) ? collectRange(args[si]) : [args[si]];
                for (var sk = 0; sk < itemsS.length; sk++) {
                  var ss0 = fmlStr(itemsS[sk]);
                  if (isFmlErr(ss0)) return ss0;
                  outS += ss0;
                }
              }
              return outS;
            }
            if (io && typeof io.evalFormula === "function") {
              throw { __extFormula: U };
            }
            fail("未対応の数式関数: " + U, "FORMULA_RECALC", "fn:" + U);
          }
          function parseExpr() { return parseCmp(); }
          function parseCmp() {
            var left = parseConcat();
            while (peek() && peek().t === "op" && ["=", "<>", "<", "<=", ">", ">="].indexOf(peek().v) >= 0) {
              var op = next().v, right = parseConcat();
              var a = scalar(left), b = scalar(right);
              if (isFmlErr(a)) { left = a; continue; }
              if (isFmlErr(b)) { left = b; continue; }
              if (op === "=") left = fmlEq(a, b);
              else if (op === "<>") left = !fmlEq(a, b);
              else {
                var d = fmlCmp(a, b);
                if (op === "<") left = d < 0;
                else if (op === "<=") left = d <= 0;
                else if (op === ">") left = d > 0;
                else left = d >= 0;
              }
            }
            return left;
          }
          function parseConcat() {
            var left = parseAdd();
            while (peek() && peek().t === "op" && peek().v === "&") {
              next();
              var a = fmlStr(scalar(left)), b = fmlStr(scalar(parseAdd()));
              left = isFmlErr(a) ? a : (isFmlErr(b) ? b : (a + b));
            }
            return left;
          }
          function parseAdd() {
            var left = parseMul();
            while (peek() && peek().t === "op" && (peek().v === "+" || peek().v === "-")) {
              var op = next().v, a = fmlNum(scalar(left)), b = fmlNum(scalar(parseMul()));
              left = isFmlErr(a) ? a : (isFmlErr(b) ? b : (op === "+" ? a + b : a - b));
            }
            return left;
          }
          function parseMul() {
            var left = parsePow();
            while (peek() && peek().t === "op" && (peek().v === "*" || peek().v === "/")) {
              var op = next().v, a = fmlNum(scalar(left)), b = fmlNum(scalar(parsePow()));
              if (isFmlErr(a)) { left = a; continue; }
              if (isFmlErr(b)) { left = b; continue; }
              if (op === "/") left = (b === 0) ? mkFmlErr("#DIV/0!") : (a / b);
              else left = a * b;
            }
            return left;
          }
          function parsePow() {
            var left = parseUnary();
            while (peek() && peek().t === "op" && peek().v === "^") {
              next();
              var a = fmlNum(scalar(left)), b = fmlNum(scalar(parseUnary()));
              if (isFmlErr(a)) { left = a; continue; }
              if (isFmlErr(b)) { left = b; continue; }
              if (a === 0 && b < 0) { left = mkFmlErr("#DIV/0!"); continue; }
              var pw = Math.pow(a, b);
              left = isFinite(pw) ? pw : mkFmlErr("#NUM!");
            }
            return left;
          }
          function parseUnary() {
            if (peek() && peek().t === "op" && (peek().v === "+" || peek().v === "-")) {
              var op = next().v, v = fmlNum(scalar(parseUnary()));
              return isFmlErr(v) ? v : (op === "-" ? -v : v);
            }
            return parsePrimary();
          }
          function parsePrimary() {
            var tk = peek();
            if (!tk) fail("数式の末尾が不正", "FORMULA_RECALC", "eof");
            if (tk.t === "num") { next(); return tk.v; }
            if (tk.t === "str") { next(); return tk.v; }
            if (tk.t === "(") {
              next();
              var inner = parseExpr();
              if (!peek() || peek().t !== ")") fail("数式の括弧が閉じていない", "FORMULA_RECALC", "paren");
              next();
              return inner;
            }
            var targetS = S;
            if (tk.t === "sheet") {
              next();
              var shName = tk.v;
              if (shName === active.name) targetS = active;
              else if (preKnown[shName]) targetS = model(shName);
              else fail("ほかのシートの数式参照: " + shName, "OTHER_SHEET", shName);
              tk = peek();
            }
            if (tk && tk.t === "id") {
              next();
              var upper = tk.v.toUpperCase();
              if (targetS === S && peek() && peek().t === "(") {
                next();
                var argNodes = [];
                if (peek() && peek().t !== ")") {
                  while (true) {
                    var startPos = pos;
                    // 引数を遅延評価するため、トークン範囲を先にスキップしてスライスを保持
                    var depthP = 0;
                    while (pos < toks.length) {
                      var tCur = toks[pos];
                      if (tCur.t === "(") depthP++;
                      else if (tCur.t === ")") { if (depthP === 0) break; depthP--; }
                      else if (tCur.t === "," && depthP === 0) break;
                      pos++;
                    }
                    var endPos = pos;
                    argNodes.push((function (sp, ep) {
                      return function () {
                        var savedPos = pos;
                        var savedToks = toks;
                        toks = savedToks.slice(sp, ep);
                        pos = 0;
                        try {
                          if (!toks.length) return null;
                          return parseExpr();
                        } finally {
                          toks = savedToks;
                          pos = savedPos;
                        }
                      };
                    })(startPos, endPos));
                    if (peek() && peek().t === ",") { next(); continue; }
                    break;
                  }
                }
                if (!peek() || peek().t !== ")") fail("関数の括弧が閉じていない", "FORMULA_RECALC", "fn_paren");
                next();
                return evalFn(upper, argNodes);
              }
              if (targetS === S && upper === "TRUE") return true;
              if (targetS === S && upper === "FALSE") return false;
              var ref1 = parseCellRefId(tk.v);
              if (!ref1) fail("数式の識別子: " + tk.v, "FORMULA_RECALC", "id:" + tk.v);
              if (peek() && peek().t === ":") {
                next();
                var tk2 = next();
                if (!tk2 || tk2.t !== "id") fail("数式の範囲参照", "FORMULA_RECALC", "range_ref");
                var ref2 = parseCellRefId(tk2.v);
                if (!ref2) fail("数式の範囲参照: " + tk2.v, "FORMULA_RECALC", "range_ref");
                return {
                  __fmlRange: true, S: targetS,
                  r1: Math.min(ref1.r, ref2.r), c1: Math.min(ref1.c, ref2.c),
                  r2: Math.max(ref1.r, ref2.r), c2: Math.max(ref1.c, ref2.c)
                };
              }
              return { __fmlRange: true, S: targetS, r1: ref1.r, c1: ref1.c, r2: ref1.r, c2: ref1.c };
            }
            fail("数式の構文エラー", "FORMULA_RECALC", "syntax");
          }
          var result = scalar(parseExpr());
          if (pos < toks.length) fail("数式の余分なトークン", "FORMULA_RECALC", "trailing");
          if (isFmlErr(result)) return asFml ? result : result.__fmlErr;
          if (result === null) return asFml ? null : "";
          return result;
        } catch (exF) {
          if (exF && exF.__extFormula) {
            var extRes = null;
            try {
              extRes = io.evalFormula({ formula: fml, sheet: S.name, row: r, col: c, sheets: exportLoadedSheets() });
            } catch (eExt) {
              extRes = null;
            }
            if (extRes && extRes.ok) {
              if (asFml && typeof extRes.value === "string" && /^#(DIV\/0!|VALUE!|REF!|NAME\?|NUM!|N\/A|ERROR!)$/.test(extRes.value)) {
                return mkFmlErr(extRes.value);
              }
              return extRes.value;
            }
            fail("未対応の数式関数: " + exF.__extFormula, "FORMULA_RECALC", "fn:" + exF.__extFormula);
          }
          throw exF;
        } finally {
          delete visited[key];
        }
      }
      var ERROR_CODE_MAP = { DIVIDE_BY_ZERO: "#DIV/0!", VALUE: "#VALUE!", REF: "#REF!", NAME: "#NAME?", NUM: "#NUM!", N_A: "#N/A", ERROR: "#ERROR!", LOADING: "#LOADING!" };
      function gValueRaw(S, r, c, visited, depth, asFml) {
        var cell = cellAt(S, r, c);
        var f = flagOf(S, r, c);
        if (isFormula(cell) && (valuesDirty || (f && (f.wf || f.efu)))) {
          return evalFormulaCell(S, r, c, visited, depth, asFml);
        }
        var ev = cell && cell.effectiveValue;
        if (!ev) return asFml ? null : "";
        if (ev.numberValue !== undefined) { if (!asFml && looksDateNf(effNf(cell))) return serialToDate(ev.numberValue); return ev.numberValue; }
        if (ev.stringValue !== undefined) return ev.stringValue;
        if (ev.boolValue !== undefined) return ev.boolValue;
        if (ev.errorValue) {
          var errStr = (typeof cell.formattedValue === "string" && cell.formattedValue)
            ? cell.formattedValue
            : (ERROR_CODE_MAP[ev.errorValue.type] || "#ERROR!");
          if (asFml || typeof cell.formattedValue === "string") return asFml ? mkFmlErr(errStr) : errStr;
        }
        fail("読めない値");
      }

      // ---- 1 つのセルの答え（GAS で確かめた返し方に合わせる） ----
      function gValue(S, r, c) {
        return gValueRaw(S, r, c, {}, 0);
      }
      function gDisplay(S, r, c) {
        var cell = cellAt(S, r, c), f = flagOf(S, r, c);
        guardDerived(S, r, c, cell, "見える文字");
        if (f && (f.wv || f.wn)) {
          var ev = cell && cell.effectiveValue;
          if (!ev) return "";
          if (ev.stringValue !== undefined) {
            var pat = String((effNf(cell) || {}).pattern || "");
            if (pat.indexOf(";") >= 0 || (pat.indexOf("@") >= 0 && pat !== "@")) fail("書式つきの文字の見え方");
            return ev.stringValue;
          }
          if (ev.boolValue !== undefined) return ev.boolValue ? "TRUE" : "FALSE";
          fail("書いた数の見え方");
        }
        return (cell && typeof cell.formattedValue === "string") ? cell.formattedValue : "";
      }
      function gFormula(S, r, c) {
        var cell = cellAt(S, r, c), f = flagOf(S, r, c);
        if (f && f.wf) fail("書いたばかりの式");
        if (S.structShifted && isFormula(cell)) fail("行・列変更後の数式セル", "FORMULA_RECALC", "struct_shifted");
        return isFormula(cell) ? cell.userEnteredValue.formulaValue : "";
      }
      function gNote(S, r, c) { var cell = cellAt(S, r, c); return (cell && cell.note) || ""; }
      function ufOf(cell) { return (cell && cell.userEnteredFormat) || {}; }
      function tfOf(cell) { return ufOf(cell).textFormat || {}; }
      function defBg() {
        var d = df(), st = d.backgroundColorStyle && d.backgroundColorStyle.rgbColor;
        if (st && rgbHex(st) !== "#ffffff") fail("既定の背景が白でない");
        return "#ffffff";
      }
      function defFc() {
        var tf = df().textFormat || {}, st = tf.foregroundColorStyle && tf.foregroundColorStyle.rgbColor;
        if (st && rgbHex(st) !== "#000000") fail("既定の文字色が黒でない");
        return "#000000";
      }
      function styleHex(st, dflt) {
        if (!st || (!st.rgbColor && !st.themeColor)) return dflt();
        if (!st.rgbColor) fail("テーマの色");
        return rgbHex(st.rgbColor);
      }
      function gBg(S, r, c) { return styleHex(ufOf(cellAt(S, r, c)).backgroundColorStyle, defBg); }
      function gFc(S, r, c) { return styleHex(tfOf(cellAt(S, r, c)).foregroundColorStyle, defFc); }
      function colorObj(st, dflt) {
        // 色を付けていないセルは GAS が "#ffffffff"（白）・"#ff000000"（黒）と頭に ff を付けて返す
        var hex = styleHex(st, dflt), shown = st ? hex : "#ff" + hex.slice(1);
        var rgb = wrap("RgbColor", {
          toString: function () { return "RgbColor"; },
          asHexString: function () { return shown; },
          getRed: function () { return parseInt(hex.slice(1, 3), 16); },
          getGreen: function () { return parseInt(hex.slice(3, 5), 16); },
          getBlue: function () { return parseInt(hex.slice(5, 7), 16); },
          getColorType: function () { return ENUM.ColorType.RGB; }
        });
        return wrap("Color", {
          toString: function () { return "Color"; },
          getColorType: function () { return ENUM.ColorType.RGB; },
          asRgbColor: function () { return rgb; }
        });
      }
      function gBgObj(S, r, c) { return colorObj(ufOf(cellAt(S, r, c)).backgroundColorStyle, defBg); }
      function gFcObj(S, r, c) { return colorObj(tfOf(cellAt(S, r, c)).foregroundColorStyle, defFc); }
      function gFamily(S, r, c) {
        var cell = cellAt(S, r, c), tf = tfOf(cell), dfam = (df().textFormat || {}).fontFamily;
        if (tf.fontFamily) return tf.fontFamily;
        if (hasContent(cell) || Object.keys(ufOf(cell)).length) {
          if (dfam !== "arial,sans,sans-serif") fail("既定でない字体");
          return "Arial";
        }
        if (!dfam) fail("既定の字体が分からない");
        return dfam;
      }
      function gSize(S, r, c) {
        var tf = tfOf(cellAt(S, r, c));
        if (tf.fontSize !== undefined) return tf.fontSize;
        var d = (df().textFormat || {}).fontSize;
        if (typeof d !== "number") fail("既定の字の大きさが分からない");
        return d;
      }
      function gWeight(S, r, c) { return tfOf(cellAt(S, r, c)).bold ? "bold" : "normal"; }
      function gStyle(S, r, c) { return tfOf(cellAt(S, r, c)).italic ? "italic" : "normal"; }
      function gLine(S, r, c) {
        var tf = tfOf(cellAt(S, r, c));
        if (tf.underline && tf.strikethrough) fail("下線と取り消し線の両方");
        return tf.strikethrough ? "line-through" : (tf.underline ? "underline" : "none");
      }
      function gHAlign(S, r, c) {
        var cell = cellAt(S, r, c), h = ufOf(cell).horizontalAlignment;
        if (h === "LEFT" || h === "CENTER" || h === "RIGHT") return h.toLowerCase();
        if (h || df().horizontalAlignment) fail("横の配置 " + (h || "既定"));
        guardDerived(S, r, c, cell, "横の配置");
        var ev = cell && cell.effectiveValue;
        if (!ev) return "general";
        if (ev.stringValue !== undefined) return "general-left";
        if (ev.numberValue !== undefined) return "general-right";
        return "general-center";
      }
      function gVAlign(S, r, c) {
        var v = ufOf(cellAt(S, r, c)).verticalAlignment || df().verticalAlignment || "BOTTOM";
        return String(v).toLowerCase();
      }
      function wrapRaw(S, r, c) {
        var w = ufOf(cellAt(S, r, c)).wrapStrategy;
        if (w) return w;
        if ((df().wrapStrategy || "OVERFLOW_CELL") !== "OVERFLOW_CELL") fail("既定の折り返しが分からない");
        return "";
      }
      function gWrapStrategy(S, r, c) {
        var w = wrapRaw(S, r, c);
        if (w === "" || w === "OVERFLOW_CELL") return ENUM.WrapStrategy.OVERFLOW;
        if (w === "WRAP") return ENUM.WrapStrategy.WRAP;
        if (w === "CLIP") return ENUM.WrapStrategy.CLIP;
        fail("折り返し " + w);
      }
      function gWrap(S, r, c) {
        var w = wrapRaw(S, r, c);
        if (w === "" || w === "WRAP") return true;   // GAS は何も付けていないセルも true を返す
        if (w === "OVERFLOW_CELL" || w === "CLIP") return false;
        fail("折り返し " + w);
      }
      function gNumberFormat(S, r, c) {
        var cell = cellAt(S, r, c);
        if (isFormula(cell)) guardDerived(S, r, c, cell, "表示形式");
        var nf = effNf(cell);
        if (!nf) return "0.###############";
        if (nf.pattern === undefined || nf.pattern === "") return "";
        if (/^general$/i.test(nf.pattern)) return "0.###############";
        return nf.pattern;
      }

      // ---- 書く ----
      function color(v, isFont) {
        if (v === null || v === undefined || v === "") return null;
        if (typeof v !== "string") fail("色の指定が文字でない");
        var s = v.trim().toLowerCase(), m;
        if (s === "transparent" && !isFont) return null;
        if ((m = /^#([0-9a-f]{6})$/.exec(s))) return hexRgb(m[1]);
        if ((m = /^#([0-9a-f])([0-9a-f])([0-9a-f])$/.exec(s))) return hexRgb(m[1] + m[1] + m[2] + m[2] + m[3] + m[3]);
        if ((m = /^rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)$/.exec(s))) {
          var a = [+m[1], +m[2], +m[3]];
          if (a.some(function (x) { return x > 255; })) fail("色「" + v + "」");
          return { red: a[0] / 255, green: a[1] / 255, blue: a[2] / 255 };
        }
        if (Object.prototype.hasOwnProperty.call(CSS, s)) return hexRgb(CSS[s]);
        fail("色「" + v + "」");
      }
      var SPEC = {
        bg: { path: "userEnteredFormat.backgroundColorStyle", conv: function (v) {
          if (typeof v === "string" && v.trim().toLowerCase() === "transparent") return {};
          var c = color(v, false);
          return c ? { rgbColor: c } : undefined;
        } },
        fc: { path: "userEnteredFormat.textFormat.foregroundColorStyle", text: true, conv: function (v) { var c = color(v, true); return c ? { rgbColor: c } : undefined; } },
        bold: { path: "userEnteredFormat.textFormat.bold", text: true, conv: function (v) {
          if (v === null) return undefined;
          if (typeof v !== "string") fail("太さの指定");
          return v.toLowerCase() === "bold";
        } },
        italic: { path: "userEnteredFormat.textFormat.italic", text: true, conv: function (v) {
          if (v === null) return undefined;
          var s = String(v).toLowerCase();
          if (typeof v !== "string" || (s !== "italic" && s !== "normal")) fail("斜体の指定");
          return s === "italic";
        } },
        size: { path: "userEnteredFormat.textFormat.fontSize", text: true, conv: function (v) {
          if (!isInt(v) || v < 1 || v > 400) fail("字の大きさ " + v);
          return v;
        } },
        family: { path: "userEnteredFormat.textFormat.fontFamily", text: true, conv: function (v) {
          if (v === null) return undefined;
          if (typeof v !== "string" || !v) fail("字体の指定");
          return v;
        } },
        halign: { path: "userEnteredFormat.horizontalAlignment", conv: function (v) {
          if (v === null) return undefined;
          var s = String(v).toLowerCase();
          if (s === "left" || s === "center" || s === "right") return s.toUpperCase();
          if (s === "normal" || s === "general") return undefined;
          fail("横の配置 " + v);
        } },
        valign: { path: "userEnteredFormat.verticalAlignment", conv: function (v) {
          if (v === null) return undefined;
          var s = String(v).toLowerCase();
          if (s === "top" || s === "middle" || s === "bottom") return s.toUpperCase();
          fail("縦の配置 " + v);
        } },
        wrap: { path: "userEnteredFormat.wrapStrategy", conv: function (v) {
          if (v === true) return "WRAP";
          if (v === false) return "OVERFLOW_CELL";
          fail("折り返しの指定");
        } },
        wrapS: { path: "userEnteredFormat.wrapStrategy", conv: function (v) {
          if (v === ENUM.WrapStrategy.WRAP) return "WRAP";
          if (v === ENUM.WrapStrategy.OVERFLOW) return "OVERFLOW_CELL";
          if (v === ENUM.WrapStrategy.CLIP) return "CLIP";
          fail("折り返しの指定");
        } },
        note: { path: "note", conv: function (v) {
          if (v === null || v === "") return undefined;
          if (typeof v !== "string") fail("メモが文字でない");
          return v;
        } },
        nf: { path: "userEnteredFormat.numberFormat", conv: function (v) {
          if (typeof v !== "string" || !v || /^general$/i.test(v)) fail("表示形式 " + v);
          return { type: nfType(v), pattern: v };
        } }
      };
      function nfType(p) {
        var q = String(p).replace(/"[^"]*"/g, "").replace(/\\./g, "");
        var elapsed = /\[(h+|m+|s+)\]/i.test(q);
        q = q.replace(/\[[^\]]*\]/g, "");
        if (/@/.test(q)) return "TEXT";
        if (/%/.test(q)) return "PERCENT";
        if (/E[+-]/i.test(q)) return "SCIENTIFIC";
        var d = /[yd]/i.test(q), t = elapsed || /[hs]/i.test(q) || /am\/pm/i.test(q);
        if (d && t) return "DATE_TIME";
        if (d) return "DATE";
        if (t) return "TIME";
        if (/m/i.test(q)) fail("m だけの表示形式");
        return "NUMBER";
      }
      // GAS の setValue は文字を打ち込んだときと同じに読む。確かめた形だけ自分で読み、ほかは GAS に任せる
      var MONTH_OR_DAY_RE = /^(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs(?:day)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?|am|pm)$/i;
      function isPlainText(v) {
        if (/^[+\-@]/.test(v) && v !== "-") return false;
        if (/^[０-９]+$/.test(v)) return true;
        if (!/[0-9０-９]/.test(v)) return true;
        // 英字先頭の業務コード（例: P01, A100, SKU_001, ORD-2026-01）。月名・曜日・AM/PM 先頭は日付誤認防止のため除外
        var mId = /^([A-Za-z]+)[0-9][A-Za-z0-9_]*$/.exec(v);
        if (mId && !MONTH_OR_DAY_RE.test(mId[1])) return true;
        var mCode = /^([A-Za-z]{2,})[_-][A-Za-z0-9_-]+$/.exec(v);
        if (mCode && !MONTH_OR_DAY_RE.test(mCode[1])) return true;
        var rest = v.replace(/[年月日時分秒午前後令和平成昭大正明治元円〇一二三四五六七八九十百千万億兆]/g, "");
        return /[぀-ヿ㐀-䶿一-鿿豈-﫿]/.test(rest);
      }
      function toCellValue(v, cell) {
        var nf = cell && cell.userEnteredFormat && cell.userEnteredFormat.numberFormat;
        var t = nf ? ((nf.type === "TEXT" || /@/.test(String(nf.pattern || ""))) ? "TEXT" : String(nf.type || "")) : "";
        if (v === null || v === undefined || v === "") return { kind: "empty" };
        if (typeof v === "number") {
          if (!isFinite(v)) fail("NaN・無限の数");
          if (t === "TEXT") fail("文字の書式のセルへ数");
          return { kind: "num", uv: { numberValue: v === 0 ? 0 : v } };
        }
        if (typeof v === "boolean") {
          if (t === "TEXT") fail("文字の書式のセルへ真偽");
          return { kind: "bool", uv: { boolValue: v } };
        }
        if (v instanceof RealDate) {
          if (t === "TEXT") fail("文字の書式のセルへ日付");
          return { kind: "num", uv: { numberValue: dateToSerial(v) }, isDate: true };
        }
        if (typeof v !== "string") fail("文字・数・真偽でない値");
        var c0 = v.charAt(0), m;
        if (c0 === "=") { if (v.length < 2) fail("「=」だけ"); return { kind: "formula", uv: { formulaValue: v } }; }
        if (c0 === "'") { if (v.length < 2) fail("「'」だけ"); return { kind: "str", uv: { stringValue: v.slice(1) } }; }
        var s = v.replace(/^ +| +$/g, ""), num = null;
        if (/^(?:-?\d+(?:\.\d*)?|\.\d+)$/.test(s)) num = Number(s);
        else if ((m = /^\((\d+(?:\.\d*)?)\)$/.exec(s))) num = -Number(m[1]);
        if (num !== null) {
          if (s.replace(/[^0-9]/g, "").replace(/^0+/, "").length > 15) fail("桁の多い数");
          if (t === "TEXT" || t === "PERCENT") fail("書式つきのセルへ数の文字");
          return { kind: "num", uv: { numberValue: num === 0 ? 0 : num } };
        }
        if (/^(true|false)$/i.test(s)) {
          if (t === "TEXT") fail("文字の書式のセルへ TRUE/FALSE");
          return { kind: "bool", uv: { boolValue: s.toLowerCase() === "true" } };
        }
        if (!isPlainText(v)) fail("数や日付に読まれるかもしれない文字「" + v.slice(0, 20) + "」");
        return { kind: "str", uv: { stringValue: v } };
      }
      function rectA1(rc) {
        var a = colName(rc.c1) + (rc.r1 + 1);
        return (rc.r1 === rc.r2 && rc.c1 === rc.c2) ? a : a + ":" + colName(rc.c2) + (rc.r2 + 1);
      }
      function cellValLabel(cell) {
        var uv = cell && cell.userEnteredValue;
        if (!uv) return "";
        if (uv.formulaValue !== undefined) return String(uv.formulaValue);
        if (uv.numberValue !== undefined) return String(uv.numberValue);
        if (uv.stringValue !== undefined) return String(uv.stringValue);
        if (uv.boolValue !== undefined) return uv.boolValue ? "TRUE" : "FALSE";
        return "";
      }
      function buildPreview() {
        var totalCells = 0, valueCells = 0, overwriteCells = 0, clearedCells = 0, formatCells = 0;
        var samples = [];
        Object.keys(diffMap).forEach(function (k) {
          var d = diffMap[k];
          totalCells++;
          if (d.fmt) formatCells++;
          if (d.val && d.before !== d.after) {
            valueCells++;
            var kind = "write";
            if (d.before !== "") {
              overwriteCells++;
              if (d.after === "") { clearedCells++; kind = "clear"; }
              else kind = "overwrite";
            }
            if (samples.length < 20) {
              samples.push({
                sheet: d.sheet,
                a1: colName(d.c) + (d.r + 1),
                before: d.before === "" ? "(空)" : d.before.slice(0, 60),
                after: d.after === "" ? "(空)" : d.after.slice(0, 60),
                kind: kind
              });
            }
          }
        });
        structSamples.forEach(function (sp) {
          if (samples.length < 20) samples.push(sp);
        });
        return {
          totalCells: totalCells + structCleared,
          valueCells: valueCells + structCleared,
          overwriteCells: overwriteCells + structOverwrite,
          clearedCells: clearedCells + structCleared,
          formatCells: formatCells,
          dimChanges: dimChangeCount,
          sheets: Object.keys(touched),
          samples: samples,
          requestCount: reqs.length
        };
      }
      // 1 回の書き込み: 先の要求・戻しの要求（書く前の中身）・手元の写しの書き換え
      function record(S, rc, paths, uniform, perCell, after) {
        var gr = { sheetId: S.id, startRowIndex: rc.r1, endRowIndex: rc.r2 + 1, startColumnIndex: rc.c1, endColumnIndex: rc.c2 + 1 };
        var fields = paths.join(","), priors = [], same = true, first;
        var hasValPath = paths.indexOf("userEnteredValue") >= 0;
        var hasFmtPath = paths.some(function (p) { return p !== "userEnteredValue"; });
        for (var r = rc.r1; r <= rc.r2; r++) {
          var row = [];
          for (var c = rc.c1; c <= rc.c2; c++) {
            var oldCell = cellAt(S, r, c);
            var pk = pick(oldCell, paths), js = JSON.stringify(pk);
            if (first === undefined) first = js; else if (js !== first) same = false;
            row.push(pk);
            var dk = S.name + "\0" + r + "," + c;
            var de = diffMap[dk];
            if (!de) {
              var bl = hasValPath ? cellValLabel(oldCell) : "";
              de = diffMap[dk] = { sheet: S.name, r: r, c: c, val: false, fmt: false, before: bl, after: bl, hasBefore: hasValPath };
            } else if (hasValPath && !de.hasBefore) {
              de.before = cellValLabel(oldCell);
              de.after = de.before;
              de.hasBefore = true;
            }
            if (hasFmtPath) de.fmt = true;
          }
          priors.push({ values: row });
        }
        reqs.push(uniform
          ? { repeatCell: { range: gr, cell: uniform, fields: fields } }
          : { updateCells: { range: gr, rows: perCell.map(function (rw) { return { values: rw }; }), fields: fields } });
        undos.push(same
          ? { repeatCell: { range: gr, cell: priors[0].values[0], fields: fields } }
          : { updateCells: { range: gr, rows: priors, fields: fields } });
        for (var r2 = rc.r1; r2 <= rc.r2; r2++) {
          for (var c2 = rc.c1; c2 <= rc.c2; c2++) {
            var cell = ensureCell(S, r2, c2), srcPatch = uniform || perCell[r2 - rc.r1][c2 - rc.c1];
            paths.forEach(function (p) { setPath(cell, p, clone(getPath(srcPatch, p))); });
            if (after) after(cell, r2, c2);
            if (hasValPath) {
              var de2 = diffMap[S.name + "\0" + r2 + "," + c2];
              if (de2) { de2.val = true; de2.after = cellValLabel(cell); }
            }
          }
        }
        var a1 = (S.name === activeName ? "" : S.name + "!") + rectA1(rc);
        if (changed[changed.length - 1] !== a1) changed.push(a1);
        touched[S.name] = true;
      }
      function noRuns(S, rc) {
        for (var r = rc.r1; r <= rc.r2; r++) for (var c = rc.c1; c <= rc.c2; c++) {
          var cell = cellAt(S, r, c);
          if (cell && cell.textFormatRuns) fail("文字ごとに書式のあるセル");
        }
      }
      function afterNf(S) {
        return function (cell, r, c) {
          flag(S, r, c).wn = true;
          delete cell.formattedValue;
          if (isFormula(cell)) { flag(S, r, c).efu = true; return; }
          var nf = cell.userEnteredFormat && cell.userEnteredFormat.numberFormat;
          setPath(cell, "effectiveFormat.numberFormat", clone(nf));
        };
      }
      function coerceToTextValue(cell) {
        if (!cell || isFormula(cell)) return null;
        var uv = cell.userEnteredValue;
        if (!uv) return null;
        if (uv.numberValue !== undefined) {
          if (cell.formattedValue !== undefined) return { stringValue: String(cell.formattedValue) };
          var curNf = effNf(cell);
          if (curNf && curNf.pattern && !/^general$/i.test(curNf.pattern) && curNf.pattern !== "0.###############") {
            fail("書式変更後のテキスト変換");
          }
          return { stringValue: String(uv.numberValue) };
        }
        if (uv.boolValue !== undefined) return { stringValue: uv.boolValue ? "TRUE" : "FALSE" };
        return null;
      }
      function writeFmt(S, rc, key, v) {
        var sp = SPEC[key], val = sp.conv(v), patch = {};
        if (val !== undefined) setPath(patch, sp.path, val);
        if (sp.text) noRuns(S, rc);
        if (key === "nf" && val && val.type === "TEXT") {
          var needTextVal = false;
          for (var rr = rc.r1; rr <= rc.r2 && !needTextVal; rr++) {
            for (var cc = rc.c1; cc <= rc.c2; cc++) {
              if (coerceToTextValue(cellAt(S, rr, cc))) { needTextVal = true; break; }
            }
          }
          if (needTextVal) {
            var perNf = [];
            for (var r3 = rc.r1; r3 <= rc.r2; r3++) {
              var rw = [];
              for (var c3 = rc.c1; c3 <= rc.c2; c3++) {
                var curC = cellAt(S, r3, c3), coerced = coerceToTextValue(curC);
                var p3 = { userEnteredFormat: { numberFormat: clone(val) } };
                if (coerced) p3.userEnteredValue = coerced;
                else if (curC && curC.userEnteredValue) p3.userEnteredValue = clone(curC.userEnteredValue);
                rw.push(p3);
              }
              perNf.push(rw);
            }
            var cbNf = afterNf(S);
            record(S, rc, [sp.path, "userEnteredValue"], null, perNf, function (cell, r, c) {
              cbNf(cell, r, c);
              if (cell.userEnteredValue && cell.userEnteredValue.stringValue !== undefined) {
                cell.effectiveValue = clone(cell.userEnteredValue);
                cell.formattedValue = cell.userEnteredValue.stringValue;
              }
            });
            valuesDirty = true;
            return;
          }
        }
        record(S, rc, [sp.path], patch, null, key === "nf" ? afterNf(S) : null);
      }
      function writeFmtGrid(S, rc, key, grid) {
        checkGrid(rc, grid);
        var sp = SPEC[key];
        if (sp.text) noRuns(S, rc);
        var needTextVal = false;
        var vals = grid.map(function (row, ri) {
          return row.map(function (v, ci) {
            var val = sp.conv(v);
            if (key === "nf" && val && val.type === "TEXT" && coerceToTextValue(cellAt(S, rc.r1 + ri, rc.c1 + ci))) {
              needTextVal = true;
            }
            return val;
          });
        });
        if (needTextVal) {
          var per2 = vals.map(function (row, ri) {
            return row.map(function (val, ci) {
              var curC = cellAt(S, rc.r1 + ri, rc.c1 + ci), p = {};
              if (val !== undefined) setPath(p, sp.path, val);
              var coerced = (val && val.type === "TEXT") ? coerceToTextValue(curC) : null;
              if (coerced) p.userEnteredValue = coerced;
              else if (curC && curC.userEnteredValue) p.userEnteredValue = clone(curC.userEnteredValue);
              return p;
            });
          });
          var cbNf2 = afterNf(S);
          record(S, rc, [sp.path, "userEnteredValue"], null, per2, function (cell, r, c) {
            cbNf2(cell, r, c);
            if (cell.userEnteredValue && cell.userEnteredValue.stringValue !== undefined) {
              cell.effectiveValue = clone(cell.userEnteredValue);
              cell.formattedValue = cell.userEnteredValue.stringValue;
            }
          });
          valuesDirty = true;
          return;
        }
        var per = vals.map(function (row) { return row.map(function (val) { var p = {}; if (val !== undefined) setPath(p, sp.path, val); return p; }); });
        record(S, rc, [sp.path], null, per, key === "nf" ? afterNf(S) : null);
      }
      function checkGrid(rc, grid) {
        var nr = rc.r2 - rc.r1 + 1, nc = rc.c2 - rc.c1 + 1;
        if (!Array.isArray(grid) || grid.length !== nr || grid.some(function (row) { return !Array.isArray(row) || row.length !== nc; })) {
          fail("データの行数・列数が範囲と合わない");
        }
      }
      function writeValues(S, rc, grid) {
        checkGrid(rc, grid);
        noRuns(S, rc);
        for (var si = rc.r1; si <= rc.r2; si++) {
          for (var sj = rc.c1; sj <= rc.c2; sj++) {
            if (isSpillCell(cellAt(S, si, sj))) fail("配列数式の展開先セルへの書き込み", "FORMULA_RECALC", "spill_cell");
          }
        }
        var cvs = grid.map(function (row, i) { return row.map(function (v, j) { return toCellValue(v, cellAt(S, rc.r1 + i, rc.c1 + j)); }); });
        for (var mi = 0; mi < cvs.length; mi++) {
          for (var mj = 0; mj < cvs[mi].length; mj++) {
            var mr = rc.r1 + mi, mc = rc.c1 + mj;
            var mHit = S.mergeAt[mr + "," + mc];
            if (mHit && (mr !== mHit.r1 || mc !== mHit.c1) && cvs[mi][mj].kind !== "empty") {
              fail("結合の非左上セルへの値書き込み");
            }
          }
        }
        var needDateNf = false;
        for (var di = 0; di < cvs.length; di++) {
          for (var dj = 0; dj < cvs[di].length; dj++) {
            var dcv = cvs[di][dj];
            if (dcv.isDate) {
              var exCell = cellAt(S, rc.r1 + di, rc.c1 + dj);
              if (!looksDateNf(effNf(exCell))) {
                var isWholeDay = Math.abs(dcv.uv.numberValue - Math.round(dcv.uv.numberValue)) < 1e-9;
                if (!isWholeDay) {
                  fail("書式なしセルへの時刻つき日付書き込み", "DATE_UNSUPPORTED", "date_write_unformatted");
                }
                needDateNf = true;
              }
            }
          }
        }
        var paths = needDateNf ? ["userEnteredValue", "userEnteredFormat.numberFormat"] : ["userEnteredValue"];
        var per = cvs.map(function (row, i) {
          return row.map(function (cv, j) {
            var patch = cv.uv ? { userEnteredValue: cv.uv } : {};
            if (needDateNf) {
              var curCell = cellAt(S, rc.r1 + i, rc.c1 + j);
              var curNf = curCell && curCell.userEnteredFormat && curCell.userEnteredFormat.numberFormat;
              if (cv.isDate && !looksDateNf(effNf(curCell))) {
                patch.userEnteredFormat = { numberFormat: { type: "DATE" } };
              } else if (curNf) {
                patch.userEnteredFormat = { numberFormat: clone(curNf) };
              }
            }
            return patch;
          });
        });
        record(S, rc, paths, null, per, function (cell, r, c) {
          var cv = cvs[r - rc.r1][c - rc.c1], f = flag(S, r, c);
          delete cell.formattedValue;
          if (cv.kind === "formula") { delete cell.effectiveValue; f.wf = true; f.wv = false; f.efu = true; return; }
          if (cv.uv) cell.effectiveValue = clone(cv.uv); else delete cell.effectiveValue;
          f.wf = false; f.wv = true; f.efu = false;
          setPath(cell, "effectiveFormat.numberFormat", clone(cell.userEnteredFormat && cell.userEnteredFormat.numberFormat));
        });
        valuesDirty = true;
      }
      function mergeHits(S, rc) {
        return S.merges.filter(function (m) { return m.r1 <= rc.r2 && m.r2 >= rc.r1 && m.c1 <= rc.c2 && m.c2 >= rc.c1; });
      }
      function writeMerge(S, rc, mergeType) {
        if (rc.r1 === rc.r2 && rc.c1 === rc.c2) return;
        if (mergeType === "MERGE_ROWS" && rc.c1 === rc.c2) return;
        if (mergeType === "MERGE_COLUMNS" && rc.r1 === rc.r2) return;
        if (mergeHits(S, rc).length) fail("結合の重なる範囲の結合");
        var clearedForUndo = [];
        for (var r = rc.r1; r <= rc.r2; r++) {
          for (var c = rc.c1; c <= rc.c2; c++) {
            var isTopLeft = (mergeType === "MERGE_ALL") ? (r === rc.r1 && c === rc.c1)
              : (mergeType === "MERGE_ROWS") ? (c === rc.c1)
              : (r === rc.r1);
            if (!isTopLeft) {
              var ceM = cellAt(S, r, c);
              if (hasContent(ceM)) {
                var tlR = (mergeType === "MERGE_ROWS") ? r : rc.r1;
                var tlC = (mergeType === "MERGE_COLUMNS") ? c : rc.c1;
                var tlCell = cellAt(S, tlR, tlC);
                // 左上と同じ値（2段見出し等）の結合はデータ消失がないため許可し、Undo 用に元セルを控える
                if (isFormula(ceM) || (ceM && ceM.textFormatRuns) || cellValLabel(ceM) !== cellValLabel(tlCell)) {
                  fail("値のあるセルの結合");
                }
                clearedForUndo.push({ r: r, c: c, pk: pick(ceM, ["userEnteredValue", "userEnteredFormat", "note"]) });
              }
            }
          }
        }
        var gr = { sheetId: S.id, startRowIndex: rc.r1, endRowIndex: rc.r2 + 1, startColumnIndex: rc.c1, endColumnIndex: rc.c2 + 1 };
        clearedForUndo.forEach(function (cu) {
          var cGr = { sheetId: S.id, startRowIndex: cu.r, endRowIndex: cu.r + 1, startColumnIndex: cu.c, endColumnIndex: cu.c + 1 };
          reqs.push({ updateCells: { range: cGr, rows: [{ values: [{}] }], fields: "userEnteredValue" } });
          undos.push({ updateCells: { range: cGr, rows: [{ values: [cu.pk] }], fields: "userEnteredValue,userEnteredFormat,note" } });
          var rowM = S.rows[cu.r];
          if (rowM && rowM[cu.c]) {
            delete rowM[cu.c].userEnteredValue;
            delete rowM[cu.c].effectiveValue;
            delete rowM[cu.c].formattedValue;
          }
        });
        reqs.push({ mergeCells: { range: gr, mergeType: mergeType } });
        undos.push({ unmergeCells: { range: gr } });
        if (mergeType === "MERGE_ALL") S.merges.push({ r1: rc.r1, c1: rc.c1, r2: rc.r2, c2: rc.c2 });
        else if (mergeType === "MERGE_ROWS") {
          for (var rr = rc.r1; rr <= rc.r2; rr++) S.merges.push({ r1: rr, c1: rc.c1, r2: rr, c2: rc.c2 });
        } else {
          for (var cc = rc.c1; cc <= rc.c2; cc++) S.merges.push({ r1: rc.r1, c1: cc, r2: rc.r2, c2: cc });
        }
        rebuildMergeAt(S);
        for (var r3 = rc.r1; r3 <= rc.r2; r3++) for (var c3 = rc.c1; c3 <= rc.c2; c3++) {
          var dk = S.name + "\0" + r3 + "," + c3;
          if (!diffMap[dk]) diffMap[dk] = { sheet: S.name, r: r3, c: c3, val: false, fmt: true, before: "", after: "", hasBefore: false };
          else diffMap[dk].fmt = true;
        }
        var a1 = (S.name === activeName ? "" : S.name + "!") + rectA1(rc);
        if (changed[changed.length - 1] !== a1) changed.push(a1);
        touched[S.name] = true;
      }
      function writeUnmerge(S, rc) {
        var hits = mergeHits(S, rc);
        if (!hits.length) return;
        var gr = { sheetId: S.id, startRowIndex: rc.r1, endRowIndex: rc.r2 + 1, startColumnIndex: rc.c1, endColumnIndex: rc.c2 + 1 };
        reqs.push({ unmergeCells: { range: gr } });
        hits.forEach(function (m) {
          undos.push({
            mergeCells: {
              range: { sheetId: S.id, startRowIndex: m.r1, endRowIndex: m.r2 + 1, startColumnIndex: m.c1, endColumnIndex: m.c2 + 1 },
              mergeType: "MERGE_ALL"
            }
          });
        });
        S.merges = S.merges.filter(function (m) { return hits.indexOf(m) < 0; });
        rebuildMergeAt(S);
        var a1 = (S.name === activeName ? "" : S.name + "!") + rectA1(rc);
        if (changed[changed.length - 1] !== a1) changed.push(a1);
        touched[S.name] = true;
      }
      var BORDER_STYLE_MAP = {
        DOTTED: "DOTTED", DASHED: "DASHED", SOLID: "SOLID",
        SOLID_MEDIUM: "SOLID_MEDIUM", SOLID_THICK: "SOLID_THICK", DOUBLE: "DOUBLE"
      };
      function writeBorders(S, rc, top, left, bottom, right, vertical, horizontal, col, style) {
        var stName = "SOLID";
        if (style !== undefined && style !== null) {
          var sn = (typeof style === "object" && typeof style.name === "function") ? style.name() : String(style);
          if (!BORDER_STYLE_MAP[sn]) fail("罫線の種類 " + sn);
          stName = BORDER_STYLE_MAP[sn];
        }
        var rgb = (col === undefined || col === null || col === "") ? { red: 0, green: 0, blue: 0 } : color(col, false);
        if (!rgb) rgb = { red: 0, green: 0, blue: 0 };
        var onObj = { style: stName, colorStyle: { rgbColor: rgb } };
        var offObj = { style: "NONE" };
        var sideVal = function (flag) {
          if (flag === true) return onObj;
          if (flag === false) return offObj;
          if (flag === null || flag === undefined) return undefined;
          fail("罫線の指定");
        };
        var bTop = sideVal(top), bLeft = sideVal(left), bBottom = sideVal(bottom), bRight = sideVal(right);
        var bVert = sideVal(vertical), bHoriz = sideVal(horizontal);
        if (!bTop && !bLeft && !bBottom && !bRight && !bVert && !bHoriz) return;
        var gr = { sheetId: S.id, startRowIndex: rc.r1, endRowIndex: rc.r2 + 1, startColumnIndex: rc.c1, endColumnIndex: rc.c2 + 1 };
        // 変更前の罫線状態を控えて Undo を生成
        var priors = [], same = true, first;
        for (var r = rc.r1; r <= rc.r2; r++) {
          var row = [];
          for (var c = rc.c1; c <= rc.c2; c++) {
            var pk = pick(cellAt(S, r, c), ["userEnteredFormat.borders"]), js = JSON.stringify(pk);
            if (first === undefined) first = js; else if (js !== first) same = false;
            row.push(pk);
          }
          priors.push({ values: row });
        }
        var ub = { range: gr };
        if (bTop) ub.top = clone(bTop);
        if (bBottom) ub.bottom = clone(bBottom);
        if (bLeft) ub.left = clone(bLeft);
        if (bRight) ub.right = clone(bRight);
        if (bHoriz) ub.innerHorizontal = clone(bHoriz);
        if (bVert) ub.innerVertical = clone(bVert);
        reqs.push({ updateBorders: ub });
        undos.push(same
          ? { repeatCell: { range: gr, cell: priors[0].values[0], fields: "userEnteredFormat.borders" } }
          : { updateCells: { range: gr, rows: priors, fields: "userEnteredFormat.borders" } });
        // 手元メモリ上のセル罫線も同期更新
        var applySide = function (cell, side, spec) {
          if (!spec) return;
          if (spec.style === "NONE") setPath(cell, "userEnteredFormat.borders." + side, undefined);
          else setPath(cell, "userEnteredFormat.borders." + side, clone(spec));
        };
        for (var r2 = rc.r1; r2 <= rc.r2; r2++) {
          for (var c2 = rc.c1; c2 <= rc.c2; c2++) {
            var cell = ensureCell(S, r2, c2);
            if (r2 === rc.r1 && bTop) applySide(cell, "top", bTop);
            if (r2 === rc.r2 && bBottom) applySide(cell, "bottom", bBottom);
            if (c2 === rc.c1 && bLeft) applySide(cell, "left", bLeft);
            if (c2 === rc.c2 && bRight) applySide(cell, "right", bRight);
            if (r2 > rc.r1 && bHoriz) applySide(cell, "top", bHoriz);
            if (r2 < rc.r2 && bHoriz) applySide(cell, "bottom", bHoriz);
            if (c2 > rc.c1 && bVert) applySide(cell, "left", bVert);
            if (c2 < rc.c2 && bVert) applySide(cell, "right", bVert);
            var dk2 = S.name + "\0" + r2 + "," + c2;
            if (!diffMap[dk2]) diffMap[dk2] = { sheet: S.name, r: r2, c: c2, val: false, fmt: true, before: "", after: "", hasBefore: false };
            else diffMap[dk2].fmt = true;
          }
        }
        var a1 = (S.name === activeName ? "" : S.name + "!") + rectA1(rc);
        if (changed[changed.length - 1] !== a1) changed.push(a1);
        touched[S.name] = true;
      }
      function clearCells(S, rc, values, formats) {
        if (values) {
          usedDeleteOp = true;
          if (job.guardDelete) fail("承認なしの消去", "GUARD_DELETE", formats ? "clear" : "clearContent");
          for (var sr = rc.r1; sr <= rc.r2; sr++) {
            for (var sc = rc.c1; sc <= rc.c2; sc++) {
              if (isSpillCell(cellAt(S, sr, sc))) fail("配列数式の展開先セルの消去", "FORMULA_RECALC", "spill_cell");
            }
          }
        }
        if (values && mergeHits(S, rc).length) {
          var mHits = mergeHits(S, rc);
          for (var mh = 0; mh < mHits.length; mh++) {
            var mg = mHits[mh];
            if (rc.r1 > mg.r1 || rc.c1 > mg.c1) fail("結合セルの一部の消去");
          }
        }
        if (formats && mergeHits(S, rc).length) fail("結合のある所の書式を消す");
        noRuns(S, rc);
        var paths = [];
        if (values) paths.push("userEnteredValue");
        if (formats) paths.push("userEnteredFormat");
        // 本物 GAS の clearFormat() は numberFormat を保持する（clear() は全消去）
        var keepNf = formats && !values;
        var hasAnyNf = false;
        if (keepNf) {
          for (var rr = rc.r1; rr <= rc.r2 && !hasAnyNf; rr++) {
            for (var cc = rc.c1; cc <= rc.c2; cc++) {
              var c0 = cellAt(S, rr, cc);
              if (c0 && c0.userEnteredFormat && c0.userEnteredFormat.numberFormat) { hasAnyNf = true; break; }
            }
          }
        }
        var per = null;
        if (keepNf && hasAnyNf) {
          per = [];
          for (var r3 = rc.r1; r3 <= rc.r2; r3++) {
            var rw = [];
            for (var c3 = rc.c1; c3 <= rc.c2; c3++) {
              var curC = cellAt(S, r3, c3);
              var curNf = curC && curC.userEnteredFormat && curC.userEnteredFormat.numberFormat;
              rw.push(curNf ? { userEnteredFormat: { numberFormat: clone(curNf) } } : {});
            }
            per.push(rw);
          }
        }
        record(S, rc, paths, per ? null : {}, per, function (cell, r, c) {
          var f = flag(S, r, c);
          if (values) { delete cell.formattedValue; delete cell.effectiveValue; f.wf = false; f.wv = true; f.efu = false; }
          if (formats && !keepNf) {
            f.wn = true;
            if (isFormula(cell)) f.efu = true; else if (cell.effectiveFormat) delete cell.effectiveFormat.numberFormat;
          }
          if (values && !isFormula(cell)) setPath(cell, "effectiveFormat.numberFormat", clone(cell.userEnteredFormat && cell.userEnteredFormat.numberFormat));
        });
        if (values) valuesDirty = true;
      }

      // ---- 表の塊（Ctrl+A）・Ctrl+矢印（GAS で確かめた広がり方） ----
      function inMerge(S, r, c) { return !!S.mergeAt[r + "," + c]; }
      function growMerges(S, b) {
        var grown = true;
        while (grown) {
          grown = false;
          S.merges.forEach(function (m) {
            if (m.r1 <= b.r2 && m.r2 >= b.r1 && m.c1 <= b.c2 && m.c2 >= b.c1) {
              if (m.r1 < b.r1) { b.r1 = m.r1; grown = true; }
              if (m.r2 > b.r2) { b.r2 = m.r2; grown = true; }
              if (m.c1 < b.c1) { b.c1 = m.c1; grown = true; }
              if (m.c2 > b.c2) { b.c2 = m.c2; grown = true; }
            }
          });
        }
      }
      function region(S, rc) {
        if (S.partial) fail("大きいシートで塊を辿るマクロ");
        var b = { r1: rc.r1, c1: rc.c1, r2: rc.r2, c2: rc.c2 };
        var data = function (r, c) { return hasContent(cellAt(S, r, c)) || inMerge(S, r, c); };
        var rowHas = function (r) { for (var c = b.c1; c <= b.c2; c++) if (data(r, c)) return true; return false; };
        var colHas = function (c) { for (var r = b.r1; r <= b.r2; r++) if (data(r, c)) return true; return false; };
        growMerges(S, b);
        var changedBox = true;
        while (changedBox) {
          changedBox = false;
          if (b.r1 > 0 && rowHas(b.r1 - 1)) { b.r1--; changedBox = true; }
          if (b.r2 < S.rowCount - 1 && rowHas(b.r2 + 1)) { b.r2++; changedBox = true; }
          if (b.c1 > 0 && colHas(b.c1 - 1)) { b.c1--; changedBox = true; }
          if (b.c2 < S.colCount - 1 && colHas(b.c2 + 1)) { b.c2++; changedBox = true; }
          if (changedBox) growMerges(S, b);
        }
        return b;
      }
      function nextData(S, r, c, dir) {
        if (S.partial) fail("大きいシートで端を辿るマクロ");
        var dr = 0, dc = 0;
        if (dir === ENUM.Direction.UP) dr = -1; else if (dir === ENUM.Direction.DOWN) dr = 1;
        else if (dir === ENUM.Direction.PREVIOUS) dc = -1; else if (dir === ENUM.Direction.NEXT) dc = 1;
        else fail("向きの指定");
        var inGrid = function (rr, cc) { return rr >= 0 && cc >= 0 && rr < S.rowCount && cc < S.colCount; };
        var has = function (rr, cc) { return hasContent(cellAt(S, rr, cc)); };
        var nr = r + dr, nc = c + dc;
        if (!inGrid(nr, nc)) return [r, c];
        if (has(r, c) && has(nr, nc)) {
          while (inGrid(nr, nc) && has(nr, nc)) { r = nr; c = nc; nr += dr; nc += dc; }
          return [r, c];
        }
        while (inGrid(nr, nc) && !has(nr, nc)) { r = nr; c = nc; nr += dr; nc += dc; }
        return inGrid(nr, nc) ? [nr, nc] : [r, c];
      }

      // ---- 包み: 代わりに無い命令に触れたら GAS の道へ ----
      function wrap(kind, o) {
        return new Proxy(o, {
          get: function (t, p) {
            if (typeof p === "symbol" || p in t) return t[p];
            if (p === "then" || p === "toJSON") return undefined;
            fail(kind + "." + String(p), "UNSUPPORTED_METHOD", kind + "." + String(p));
          }
        });
      }
      function mkEnum(typeName, names, str) {
        var e = {};
        names.forEach(function (n, i) {
          e[n] = Object.freeze({ toString: function () { return n; }, name: function () { return n; }, ordinal: function () { return i; }, toJSON: function () { return n; } });
        });
        e.toString = function () { return str || typeName; };
        return wrap(typeName, e);
      }
      var ENUM = {
        ColorType: mkEnum("ColorType", ["UNSUPPORTED", "RGB", "THEME"], "UNSUPPORTED"),
        WrapStrategy: mkEnum("WrapStrategy", ["WRAP", "OVERFLOW", "CLIP"]),
        Direction: mkEnum("Direction", ["UP", "DOWN", "PREVIOUS", "NEXT"]),
        Dimension: mkEnum("Dimension", ["COLUMNS", "ROWS"]),
        BorderStyle: mkEnum("BorderStyle", ["DOTTED", "DASHED", "SOLID", "SOLID_MEDIUM", "SOLID_THICK", "DOUBLE"]),
        CopyPasteType: mkEnum("CopyPasteType", ["PASTE_NORMAL", "PASTE_NO_BORDERS", "PASTE_FORMAT", "PASTE_FORMULA", "PASTE_DATA_VALIDATION", "PASTE_VALUES", "PASTE_CONDITIONAL_FORMATTING", "PASTE_COLUMN_WIDTHS"])
      };
      var rangeMeta = new WeakMap();

      // ---- 範囲 ----
      function parseA1(S, s) {
        load(S);
        var t = String(s).trim().toUpperCase(), m;
        var mk = function (r1, c1, r2, c2, form) { return { r1: Math.min(r1, r2), c1: Math.min(c1, c2), r2: Math.max(r1, r2), c2: Math.max(c1, c2), form: form }; };
        if ((m = /^([A-Z]{1,3})(\d+)$/.exec(t))) return mk(+m[2] - 1, colIndex(m[1]), +m[2] - 1, colIndex(m[1]), "cells");
        if ((m = /^([A-Z]{1,3})(\d+):([A-Z]{1,3})(\d+)$/.exec(t))) return mk(+m[2] - 1, colIndex(m[1]), +m[4] - 1, colIndex(m[3]), "cells");
        if ((m = /^([A-Z]{1,3}):([A-Z]{1,3})$/.exec(t))) return mk(0, colIndex(m[1]), S.rowCount - 1, colIndex(m[2]), "cols");
        if ((m = /^(\d+):(\d+)$/.exec(t))) return mk(+m[1] - 1, 0, +m[2] - 1, S.colCount - 1, "rows");
        if ((m = /^([A-Z]{1,3})(\d+):([A-Z]{1,3})$/.exec(t))) { var o = mk(+m[2] - 1, colIndex(m[1]), S.rowCount - 1, colIndex(m[3]), "colsFrom"); o.r1 = +m[2] - 1; return o; }
        return null;
      }
      function inGridRc(S, rc) { return rc.r1 >= 0 && rc.c1 >= 0 && rc.r2 < S.rowCount && rc.c2 < S.colCount && rc.r1 <= rc.r2 && rc.c1 <= rc.c2; }
      function ensureGridBounds(S, rc) {
        if (rc.r1 < 0 || rc.c1 < 0 || rc.r1 > rc.r2 || rc.c1 > rc.c2) fail("シートの外の範囲");
        if (S.partial) {
          if (rc.r2 >= S.rowCount || rc.c2 >= S.colCount) fail("シートの外の範囲");
          return;
        }
        if (rc.r2 >= S.rowCount) {
          var addR = rc.r2 - S.rowCount + 1;
          if (addR > 10000) fail("シートの外の範囲");
          var oldRC = S.rowCount;
          reqs.push({ appendDimension: { sheetId: S.id, dimension: "ROWS", length: addR } });
          undos.push({ deleteDimension: { range: { sheetId: S.id, dimension: "ROWS", startIndex: oldRC, endIndex: oldRC + addR } } });
          for (var ar = 0; ar < addR; ar++) { S.rowPx.push(21); S.rowHidden.push(false); }
          S.rowCount += addR;
          dimChangeCount += addR;
        }
        if (rc.c2 >= S.colCount) {
          var addC = rc.c2 - S.colCount + 1;
          if (addC > 100) fail("シートの外の範囲");
          var oldCC = S.colCount;
          reqs.push({ appendDimension: { sheetId: S.id, dimension: "COLUMNS", length: addC } });
          undos.push({ deleteDimension: { range: { sheetId: S.id, dimension: "COLUMNS", startIndex: oldCC, endIndex: oldCC + addC } } });
          for (var ac = 0; ac < addC; ac++) { S.colPx.push(100); S.colHidden.push(false); }
          S.colCount += addC;
          dimChangeCount += addC;
        }
      }
      function range(S, r1, c1, r2, c2, form) {
        load(S);
        var rc = { r1: r1, c1: c1, r2: r2, c2: c2 };
        if (!inGridRc(S, rc)) ensureGridBounds(S, rc);
        if (S.partial && S.bounds && (r1 < S.bounds.r1 || c1 < S.bounds.c1 || r2 > S.bounds.r2 || c2 > S.bounds.c2)) {
          fail("大きいシートで読んだ範囲の外に触るマクロ");
        }
        form = form || "cells";
        var R;
        var each = function (fn) {
          var out = [];
          for (var r = r1; r <= r2; r++) { var row = []; for (var c = c1; c <= c2; c++) row.push(fn(S, r, c)); out.push(row); }
          return out;
        };
        var one = function (fn) { return function () { return fn(S, r1, c1); }; };
        var all = function (fn) { return function () { return each(fn); }; };
        var setOne = function (key) { return function (v) { writeFmt(S, rc, key, v); return R; }; };
        var setAll = function (key) { return function (g) { writeFmtGrid(S, rc, key, g); return R; }; };
        var a1 = function () {
          if (form === "cols") return colName(c1) + ":" + colName(c2);
          if (form === "rows") return (r1 + 1) + ":" + (r2 + 1);
          if (form === "colsFrom") return colName(c1) + (r1 + 1) + ":" + colName(c2);
          return rectA1(rc);
        };
        R = wrap("Range", {
          toString: function () { return "Range"; },
          getA1Notation: a1,
          getRow: function () { return r1 + 1; },
          getRowIndex: function () { return r1 + 1; },
          getColumn: function () { return c1 + 1; },
          getLastRow: function () { return r2 + 1; },
          getLastColumn: function () { return c2 + 1; },
          getNumRows: function () { return r2 - r1 + 1; },
          getNumColumns: function () { return c2 - c1 + 1; },
          getHeight: function () { return r2 - r1 + 1; },
          getWidth: function () { return c2 - c1 + 1; },
          getSheet: function () { return sheetObj(S); },
          getGridId: function () { return S.id; },
          getCell: function (row, col) {
            if (!isInt(row) || !isInt(col) || row < 1 || col < 1 || r1 + row - 1 > r2 || c1 + col - 1 > c2) fail("getCell の外");
            return range(S, r1 + row - 1, c1 + col - 1, r1 + row - 1, c1 + col - 1);
          },
          offset: function (ro, co, nr, nc) {
            if (!isInt(ro) || !isInt(co)) fail("offset の指定");
            var h = nr === undefined ? r2 - r1 + 1 : nr, w = nc === undefined ? c2 - c1 + 1 : nc;
            if (!isInt(h) || !isInt(w) || h < 1 || w < 1) fail("offset の大きさ");
            return range(S, r1 + ro, c1 + co, r1 + ro + h - 1, c1 + co + w - 1);
          },
          getDataRegion: function () {
            if (arguments.length) fail("getDataRegion の向き");
            var b = region(S, rc);
            return range(S, b.r1, b.c1, b.r2, b.c2);
          },
          getNextDataCell: function (dir) { var p = nextData(S, r1, c1, dir); return range(S, p[0], p[1], p[0], p[1]); },
          isBlank: function () { return each(function (s, r, c) { return !hasContent(cellAt(s, r, c)); }).every(function (row) { return row.every(Boolean); }); },
          isPartOfMerge: function () { return mergeHits(S, rc).length > 0; },
          getMergedRanges: function () { return mergeHits(S, rc).map(function (m) { return range(S, m.r1, m.c1, m.r2, m.c2); }); },
          getValue: one(gValue), getValues: all(gValue),
          getDisplayValue: one(gDisplay), getDisplayValues: all(gDisplay),
          getFormula: one(gFormula), getFormulas: all(gFormula),
          getNote: one(gNote), getNotes: all(gNote),
          getBackground: one(gBg), getBackgrounds: all(gBg),
          getBackgroundObject: one(gBgObj), getBackgroundObjects: all(gBgObj),
          getFontColor: one(gFc), getFontColors: all(gFc),
          getFontColorObject: one(gFcObj), getFontColorObjects: all(gFcObj),
          getFontFamily: one(gFamily), getFontFamilies: all(gFamily),
          getFontSize: one(gSize), getFontSizes: all(gSize),
          getFontWeight: one(gWeight), getFontWeights: all(gWeight),
          getFontStyle: one(gStyle), getFontStyles: all(gStyle),
          getFontLine: one(gLine), getFontLines: all(gLine),
          getHorizontalAlignment: one(gHAlign), getHorizontalAlignments: all(gHAlign),
          getVerticalAlignment: one(gVAlign), getVerticalAlignments: all(gVAlign),
          getWrap: one(gWrap), getWraps: all(gWrap),
          getWrapStrategy: one(gWrapStrategy), getWrapStrategies: all(gWrapStrategy),
          getNumberFormat: one(gNumberFormat), getNumberFormats: all(gNumberFormat),
          setBackground: setOne("bg"), setBackgrounds: setAll("bg"),
          setBackgroundRGB: function (r, g, b) {
            if (![r, g, b].every(function (x) { return isInt(x) && x >= 0 && x <= 255; })) fail("setBackgroundRGB の指定");
            writeFmt(S, rc, "bg", "#" + hex2(r) + hex2(g) + hex2(b));
            return R;
          },
          setFontColor: setOne("fc"), setFontColors: setAll("fc"),
          setFontWeight: setOne("bold"), setFontWeights: setAll("bold"),
          setFontStyle: setOne("italic"), setFontStyles: setAll("italic"),
          setFontSize: setOne("size"), setFontSizes: setAll("size"),
          setFontFamily: setOne("family"), setFontFamilies: setAll("family"),
          setHorizontalAlignment: setOne("halign"), setHorizontalAlignments: setAll("halign"),
          setVerticalAlignment: setOne("valign"), setVerticalAlignments: setAll("valign"),
          setWrap: setOne("wrap"), setWraps: setAll("wrap"),
          setWrapStrategy: setOne("wrapS"), setWrapStrategies: setAll("wrapS"),
          setNumberFormat: setOne("nf"), setNumberFormats: setAll("nf"),
          setNote: setOne("note"), setNotes: setAll("note"),
          clearNote: function () { record(S, rc, ["note"], {}, null, null); return R; },
          setFontLine: function (v) {
            var s = v === null ? null : String(v).toLowerCase(), p = {};
            if (s === "underline") p = { userEnteredFormat: { textFormat: { underline: true, strikethrough: false } } };
            else if (s === "line-through") p = { userEnteredFormat: { textFormat: { underline: false, strikethrough: true } } };
            else if (s === "none") p = { userEnteredFormat: { textFormat: { underline: false, strikethrough: false } } };
            else if (s !== null) fail("線の指定 " + v);
            noRuns(S, rc);
            record(S, rc, ["userEnteredFormat.textFormat.underline", "userEnteredFormat.textFormat.strikethrough"], p, null, null);
            return R;
          },
          setValue: function (v) {
            var mHits = mergeHits(S, rc);
            if (mHits.length) {
              if (mHits.length === 1 && mHits[0].r1 === r1 && mHits[0].r2 === r2 && mHits[0].c1 === c1 && mHits[0].c2 === c2) {
                writeValues(S, { r1: r1, c1: c1, r2: r1, c2: c1 }, [[v]]);
                return R;
              }
              fail("結合を含む範囲への setValue");
            }
            if (typeof v === "string" && v.charAt(0) === "=" && (r1 !== r2 || c1 !== c2)) fail("いくつものセルへ同じ式");
            writeValues(S, rc, each(function () { return v; }));
            return R;
          },
          setValues: function (g) { writeValues(S, rc, g); return R; },
          setFormula: function (f) {
            if (typeof f !== "string" || !f) fail("式の指定");
            var mHitsF = mergeHits(S, rc);
            if (mHitsF.length === 1 && mHitsF[0].r1 === r1 && mHitsF[0].r2 === r2 && mHitsF[0].c1 === c1 && mHitsF[0].c2 === c2) {
              writeValues(S, { r1: r1, c1: c1, r2: r1, c2: c1 }, [[f.charAt(0) === "=" ? f : "=" + f]]);
              return R;
            }
            if (r1 !== r2 || c1 !== c2) fail("いくつものセルへ同じ式");
            writeValues(S, rc, [[f.charAt(0) === "=" ? f : "=" + f]]);
            return R;
          },
          setFormulas: function (g) {
            checkGrid(rc, g);
            writeValues(S, rc, g.map(function (row) { return row.map(function (f) {
              if (typeof f !== "string") fail("式の指定");
              return f === "" ? "" : (f.charAt(0) === "=" ? f : "=" + f);
            }); }));
            return R;
          },
          clear: function () { if (arguments.length) fail("clear の指定"); clearCells(S, rc, true, true); return R; },
          clearContent: function () { clearCells(S, rc, true, false); return R; },
          clearFormat: function () { clearCells(S, rc, false, true); return R; },
          setBorder: function (top, left, bottom, right, vertical, horizontal, col, style) {
            writeBorders(S, rc, top, left, bottom, right, vertical, horizontal, col, style);
            return R;
          },
          merge: function () { writeMerge(S, rc, "MERGE_ALL"); return R; },
          mergeAcross: function () { writeMerge(S, rc, "MERGE_ROWS"); return R; },
          mergeVertically: function () { writeMerge(S, rc, "MERGE_COLUMNS"); return R; },
          breakApart: function () { writeUnmerge(S, rc); return R; },
          sort: function (spec) { writeSort(S, rc, spec); return R; },
          createFilter: function () { return writeCreateFilter(S, rc); },
          createTextFinder: function (findText) { return makeTextFinder([S], rc, findText); },
          copyTo: function (dest, opt1, opt2) { writeCopyTo(S, rc, dest, opt1, opt2); }
        });
        rangeMeta.set(R, { S: S, rc: rc });
        return R;
      }
      function rangeList(ranges) {
        var L;
        var each = function (name) { return function () { var a = arguments; ranges.forEach(function (rg) { rg[name].apply(rg, a); }); return L; }; };
        var o = { toString: function () { return "RangeList"; }, getRanges: function () { return ranges.slice(); } };
        ["setBackground", "setFontColor", "setFontWeight", "setFontStyle", "setFontSize", "setFontFamily", "setFontLine",
          "setHorizontalAlignment", "setVerticalAlignment", "setWrap", "setWrapStrategy", "setNumberFormat", "setNote",
          "setValue", "setFormula", "setBorder", "clear", "clearContent", "clearFormat", "clearNote", "breakApart"].forEach(function (n) { o[n] = each(n); });
        L = wrap("RangeList", o);
        return L;
      }

      // ---- 選んでいる所（GAS の道の quickMakeSsProxy_ と同じ読み方） ----
      var selRaw = String(job.selection || "").trim().toUpperCase();
      var bang = selRaw.indexOf("!");
      if (bang >= 0) selRaw = selRaw.slice(bang + 1).trim();
      var selParts = (selRaw || "A1").split(/\s*,\s*/).map(function (s) { return s.trim(); }).filter(Boolean);
      if (!selParts.length) selParts = ["A1"];
      function selRange(S, part) {
        var p = parseA1(S, part);
        if (!p) fail("選んだ所の形 " + part);
        if (!inGridRc(S, p)) return range(S, 0, 0, 0, 0);
        return range(S, p.r1, p.c1, p.r2, p.c2, p.form);
      }
      function firstCell(part) { return String(part).split(":")[0] || "A1"; }
      function selList(S) { return rangeList(selParts.map(function (p) { return selRange(S, p); })); }
      function selectionObj(S) {
        return wrap("Selection", {
          toString: function () { return "Selection"; },
          getActiveRange: function () { return selRange(S, selParts[0]); },
          getActiveRangeList: function () { return selList(S); },
          getCurrentCell: function () { return selRange(S, firstCell(selParts[0])); },
          getActiveSheet: function () { return sheetObj(S); }
        });
      }

      // ---- シート・ブック ----
      function sheetObj(S) {
        if (S.obj) return S.obj;
        var me;
        var dimPx = function (arr, n, max, what) {
          load(S);
          if (!isInt(n) || n < 1 || n > max) fail(what + " の番号");
          var px = arr[n - 1];
          if (typeof px !== "number") fail(what + " が分からない");
          return px;
        };
        me = wrap("Sheet", {
          toString: function () { return "Sheet"; },
          getName: function () { return S.name; },
          getSheetName: function () { return S.name; },
          getSheetId: function () { load(S); return S.id; },
          getIndex: function () { load(S); return S.index + 1; },
          getParent: function () { return ss; },
          activate: function () { return me; },
          getMaxRows: function () { load(S); return S.rowCount; },
          getMaxColumns: function () { load(S); return S.colCount; },
          getFrozenRows: function () { load(S); return S.frozenRows; },
          getFrozenColumns: function () { load(S); return S.frozenCols; },
          setFrozenRows: function (n) { writeFrozen(S, "ROWS", n); },
          setFrozenColumns: function (n) { writeFrozen(S, "COLUMNS", n); },
          isRowHiddenByUser: function (r) {
            load(S);
            if (!isInt(r) || r < 1 || r > S.rowCount) fail("行の番号");
            return !!S.rowHidden[r - 1];
          },
          isColumnHiddenByUser: function (c) {
            load(S);
            if (!isInt(c) || c < 1 || c > S.colCount) fail("列の番号");
            return !!S.colHidden[c - 1];
          },
          hideRows: function (r, n) { writeHidden(S, "ROWS", r, n === undefined ? 1 : n, true); },
          showRows: function (r, n) { writeHidden(S, "ROWS", r, n === undefined ? 1 : n, false); },
          hideColumns: function (c, n) { writeHidden(S, "COLUMNS", c, n === undefined ? 1 : n, true); },
          showColumns: function (c, n) { writeHidden(S, "COLUMNS", c, n === undefined ? 1 : n, false); },
          getLastRow: function () { load(S); return lastOf(S).r; },
          getLastColumn: function () { load(S); return lastOf(S).c; },
          getDataRange: function () { load(S); var l = lastOf(S); return l.r ? range(S, 0, 0, l.r - 1, l.c - 1) : range(S, 0, 0, 0, 0); },
          getColumnWidth: function (c) { return dimPx(S.colPx, c, S.colCount, "列の幅"); },
          getRowHeight: function (r) { return dimPx(S.rowPx, r, S.rowCount, "行の高さ"); },
          getRange: function (a, b, c, d) {
            if (typeof a === "string" && arguments.length === 1) {
              var spSh = splitSheetA1(a);
              if (spSh.sheet) {
                var tgtS = resolveSheet(spSh.sheet);
                if (!tgtS) fail("シート「" + spSh.sheet + "」が見つからない");
                return tgtS.getRange(spSh.a1);
              }
              var p = parseA1(S, spSh.a1);
              if (!p) fail("番地の形 " + a);
              return range(S, p.r1, p.c1, p.r2, p.c2, p.form);
            }
            var h = c === undefined ? 1 : c, w = d === undefined ? 1 : d;
            if (arguments.length < 2 || !isInt(a) || !isInt(b) || !isInt(h) || !isInt(w) || a < 1 || b < 1 || h < 1 || w < 1) fail("getRange の指定");
            return range(S, a - 1, b - 1, a + h - 2, b + w - 2);
          },
          getRangeList: function (a1s) {
            if (!Array.isArray(a1s) || !a1s.length) fail("getRangeList の指定");
            return rangeList(a1s.map(function (s) {
              if (typeof s !== "string") fail("getRangeList の指定");
              var p = parseA1(S, s);
              if (!p) fail("番地の形 " + s);
              return range(S, p.r1, p.c1, p.r2, p.c2, p.form);
            }));
          },
          getActiveRange: function () { return selRange(S, selParts[0]); },
          getActiveCell: function () { return selRange(S, firstCell(selParts[0])); },
          getActiveRangeList: function () { return selList(S); },
          getSelection: function () { return selectionObj(S); },
          appendRow: function (arr) {
            load(S);
            if (!Array.isArray(arr) || !arr.length) fail("appendRow の指定");
            if (S.partial) fail("大きいシートでの appendRow", "LARGE_SHEET_BOUND", "appendRow");
            var r0 = lastOf(S).r;
            if (r0 >= S.rowCount) {
              var addR = r0 - S.rowCount + 1;
              var oldRC = S.rowCount;
              reqs.push({ appendDimension: { sheetId: S.id, dimension: "ROWS", length: addR } });
              undos.push({ deleteDimension: { range: { sheetId: S.id, dimension: "ROWS", startIndex: oldRC, endIndex: oldRC + addR } } });
              for (var ar = 0; ar < addR; ar++) { S.rowPx.push(21); S.rowHidden.push(false); }
              S.rowCount += addR;
              dimChangeCount += addR;
            }
            if (arr.length > S.colCount) {
              var addC = arr.length - S.colCount;
              var oldCC = S.colCount;
              reqs.push({ appendDimension: { sheetId: S.id, dimension: "COLUMNS", length: addC } });
              undos.push({ deleteDimension: { range: { sheetId: S.id, dimension: "COLUMNS", startIndex: oldCC, endIndex: oldCC + addC } } });
              for (var ac = 0; ac < addC; ac++) { S.colPx.push(100); S.colHidden.push(false); }
              S.colCount += addC;
              dimChangeCount += addC;
            }
            writeValues(S, { r1: r0, c1: 0, r2: r0, c2: arr.length - 1 }, [arr]);
            return me;
          },
          setColumnWidth: function (c, w) { writeDim(S, "COLUMNS", c, 1, w); return me; },
          setColumnWidths: function (c, n, w) { writeDim(S, "COLUMNS", c, n, w); return me; },
          setRowHeight: function (r, h) { writeDim(S, "ROWS", r, 1, h); return me; },
          insertRowBefore: function (pos) { writeInsertDim(S, "ROWS", pos - 1, 1, false); return me; },
          insertRowsBefore: function (pos, n) { writeInsertDim(S, "ROWS", pos - 1, n, false); return me; },
          insertRowAfter: function (pos) { writeInsertDim(S, "ROWS", pos, 1, true); return me; },
          insertRowsAfter: function (pos, n) { writeInsertDim(S, "ROWS", pos, n, true); return me; },
          insertRows: function (pos, n) { writeInsertDim(S, "ROWS", pos - 1, n === undefined ? 1 : n, false); return me; },
          insertColumnBefore: function (pos) { writeInsertDim(S, "COLUMNS", pos - 1, 1, false); return me; },
          insertColumnsBefore: function (pos, n) { writeInsertDim(S, "COLUMNS", pos - 1, n, false); return me; },
          insertColumnAfter: function (pos) { writeInsertDim(S, "COLUMNS", pos, 1, true); return me; },
          insertColumnsAfter: function (pos, n) { writeInsertDim(S, "COLUMNS", pos, n, true); return me; },
          insertColumns: function (pos, n) { writeInsertDim(S, "COLUMNS", pos - 1, n === undefined ? 1 : n, false); return me; },
          deleteRow: function (pos) { writeDeleteDim(S, "ROWS", pos - 1, 1); },
          deleteRows: function (pos, n) { writeDeleteDim(S, "ROWS", pos - 1, n); },
          deleteColumn: function (pos) { writeDeleteDim(S, "COLUMNS", pos - 1, 1); },
          deleteColumns: function (pos, n) { writeDeleteDim(S, "COLUMNS", pos - 1, n); },
          getFilter: function () { load(S); return S.basicFilter ? filterObj(S) : null; },
          createTextFinder: function (findText) { return makeTextFinder([S], null, findText); }
        });
        S.obj = me;
        return me;
      }
      function writeDim(S, dim, start, count, px) {
        load(S);
        var arr = dim === "COLUMNS" ? S.colPx : S.rowPx, max = dim === "COLUMNS" ? S.colCount : S.rowCount;
        if (!isInt(start) || !isInt(count) || !isInt(px) || start < 1 || count < 1 || px < 1 || start + count - 1 > max) fail("幅・高さの指定");
        var s0 = start - 1;
        reqs.push({ updateDimensionProperties: { range: { sheetId: S.id, dimension: dim, startIndex: s0, endIndex: s0 + count }, properties: { pixelSize: px }, fields: "pixelSize" } });
        var i = s0;
        while (i < s0 + count) {
          var pv = arr[i];
          if (typeof pv !== "number") fail("元の幅・高さが分からない");
          var j = i;
          while (j + 1 < s0 + count && arr[j + 1] === pv) j++;
          undos.push({ updateDimensionProperties: { range: { sheetId: S.id, dimension: dim, startIndex: i, endIndex: j + 1 }, properties: { pixelSize: pv }, fields: "pixelSize" } });
          i = j + 1;
        }
        for (var k = s0; k < s0 + count; k++) arr[k] = px;
        dimChangeCount += count;
        changed.push((S.name === activeName ? "" : S.name + "!") + (dim === "COLUMNS" ? colName(s0) + "列の幅" : (s0 + 1) + "行の高さ"));
        touched[S.name] = true;
      }
      function writeFrozen(S, dim, n) {
        load(S);
        var max = dim === "ROWS" ? S.rowCount : S.colCount;
        if (!isInt(n) || n < 0 || n >= max) fail("固定の指定");
        if (n > 0 && S.merges && S.merges.length) {
          var cross = S.merges.some(function (m) {
            return dim === "ROWS" ? (m.r1 < n && m.r2 >= n) : (m.c1 < n && m.c2 >= n);
          });
          if (cross) fail(dim === "ROWS" ? "結合を跨ぐ行の固定" : "結合を跨ぐ列の固定");
        }
        var key = dim === "ROWS" ? "frozenRowCount" : "frozenColumnCount";
        var prev = dim === "ROWS" ? S.frozenRows : S.frozenCols;
        var gpNew = {}, gpOld = {};
        gpNew[key] = n;
        gpOld[key] = prev;
        reqs.push({ updateSheetProperties: { properties: { sheetId: S.id, gridProperties: gpNew }, fields: "gridProperties." + key } });
        undos.push({ updateSheetProperties: { properties: { sheetId: S.id, gridProperties: gpOld }, fields: "gridProperties." + key } });
        if (dim === "ROWS") S.frozenRows = n; else S.frozenCols = n;
        dimChangeCount++;
        changed.push((S.name === activeName ? "" : S.name + "!") + (dim === "ROWS" ? "行固定=" + n : "列固定=" + n));
        touched[S.name] = true;
      }
      function writeHidden(S, dim, start, count, hide) {
        load(S);
        var arr = dim === "COLUMNS" ? S.colHidden : S.rowHidden, max = dim === "COLUMNS" ? S.colCount : S.rowCount;
        if (!isInt(start) || !isInt(count) || start < 1 || count < 1 || start + count - 1 > max) fail("表示切替の指定");
        var s0 = start - 1;
        reqs.push({ updateDimensionProperties: { range: { sheetId: S.id, dimension: dim, startIndex: s0, endIndex: s0 + count }, properties: { hiddenByUser: !!hide }, fields: "hiddenByUser" } });
        var i = s0;
        while (i < s0 + count) {
          var pv = !!arr[i];
          var j = i;
          while (j + 1 < s0 + count && !!arr[j + 1] === pv) j++;
          undos.push({ updateDimensionProperties: { range: { sheetId: S.id, dimension: dim, startIndex: i, endIndex: j + 1 }, properties: { hiddenByUser: pv }, fields: "hiddenByUser" } });
          i = j + 1;
        }
        for (var k = s0; k < s0 + count; k++) arr[k] = !!hide;
        dimChangeCount += count;
        changed.push((S.name === activeName ? "" : S.name + "!") + (dim === "COLUMNS" ? colName(s0) + "列" : (s0 + 1) + "行") + (hide ? "を非表示" : "を表示"));
        touched[S.name] = true;
      }
      function shiftFormulaRefs(fml, dim, start0, delta, selfSheetName) {
        if (/\b(?:INDIRECT|OFFSET|ROW|COLUMN)\s*\(/i.test(fml)) return { ok: false };
        var out = "", i = 0, n = fml.length, changedF = false, failed = false;
        while (i < n) {
          var ch = fml.charAt(i);
          if (ch === '"') {
            var j = i + 1;
            while (j < n) {
              if (fml.charAt(j) === '"') { if (j + 1 < n && fml.charAt(j + 1) === '"') { j += 2; continue; } j++; break; }
              j++;
            }
            out += fml.slice(i, j); i = j; continue;
          }
          if (ch === "'") {
            var j2 = i + 1;
            while (j2 < n) {
              if (fml.charAt(j2) === "'") { if (j2 + 1 < n && fml.charAt(j2 + 1) === "'") { j2 += 2; continue; } j2++; break; }
              j2++;
            }
            var qSheet = fml.slice(i + 1, Math.max(i + 1, j2 - 1)).replace(/''/g, "'");
            if (j2 < n && fml.charAt(j2) === "!") {
              if (selfSheetName && qSheet === selfSheetName) { failed = true; break; }
              j2++;
              while (j2 < n && /[A-Za-z0-9_$:]/.test(fml.charAt(j2))) j2++;
            }
            out += fml.slice(i, j2); i = j2; continue;
          }
          var mOther = /^([A-Za-z0-9_\u3000-\u9FFF]+)!([A-Za-z0-9_$:]+)/.exec(fml.slice(i));
          if (mOther) {
            if (selfSheetName && mOther[1] === selfSheetName) { failed = true; break; }
            out += mOther[0]; i += mOther[0].length; continue;
          }
          var prevCh = i > 0 ? fml.charAt(i - 1) : "";
          if (!/[A-Za-z0-9_!]/.test(prevCh)) {
            var mRef = /^(\$?)([A-Za-z]{1,3})(\$?)(\d+)(?![A-Za-z0-9_(])/.exec(fml.slice(i));
            if (mRef) {
              var cAbs = mRef[1], cLet = mRef[2].toUpperCase(), rAbs = mRef[3], rNum = parseInt(mRef[4], 10);
              var c0 = colIndex(cLet), r0 = rNum - 1;
              if (dim === "ROWS") {
                if (delta < 0 && r0 >= start0 && r0 < start0 - delta) { failed = true; break; }
                if (r0 >= start0) { r0 += delta; changedF = true; }
              } else {
                if (delta < 0 && c0 >= start0 && c0 < start0 - delta) { failed = true; break; }
                if (c0 >= start0) { c0 += delta; changedF = true; }
              }
              out += cAbs + colName(c0) + rAbs + (r0 + 1);
              i += mRef[0].length;
              continue;
            }
          }
          out += ch; i++;
        }
        return failed ? { ok: false } : { ok: true, fml: out, changed: changedF };
      }
      function shiftFormulasOnStruct(S, dim, start0, delta) {
        // 他シートに自シート参照数式があれば安全側で structShifted=true に倒す
        var hasCrossRef = Object.keys(models).some(function (nm) {
          if (nm === S.name || !models[nm] || !models[nm].loaded) return false;
          var rs = models[nm].rows || [];
          for (var rr = 0; rr < rs.length; rr++) {
            var rw = rs[rr] || [];
            for (var cc = 0; cc < rw.length; cc++) {
              if (isFormula(rw[cc]) && String(rw[cc].userEnteredValue.formulaValue).indexOf(S.name + "!") >= 0) return true;
            }
          }
          return false;
        });
        if (hasCrossRef) return false;
        var updates = [];
        for (var r = 0; r < S.rows.length; r++) {
          var row = S.rows[r] || [];
          for (var c = 0; c < row.length; c++) {
            var ce = row[c];
            if (!isFormula(ce)) continue;
            var res = shiftFormulaRefs(ce.userEnteredValue.formulaValue, dim, start0, delta, S.name);
            if (!res.ok) return false;
            if (res.changed) updates.push({ r: r, c: c, ce: ce, fml: res.fml });
          }
        }
        updates.forEach(function (u) {
          u.ce.userEnteredValue.formulaValue = u.fml;
          delete u.ce.effectiveValue;
          delete u.ce.formattedValue;
          var fl = flag(S, u.r, u.c);
          fl.wv = false; fl.efu = true;
        });
        return true;
      }
      function shiftFlags(S, dim, start0, delta) {
        var nextF = {};
        Object.keys(S.flags || {}).forEach(function (k) {
          var ps = k.split(","), rr = +ps[0], cc = +ps[1];
          if (dim === "ROWS") {
            if (delta < 0 && rr >= start0 && rr < start0 - delta) return;
            if (rr >= start0) rr += delta;
          } else {
            if (delta < 0 && cc >= start0 && cc < start0 - delta) return;
            if (cc >= start0) cc += delta;
          }
          nextF[rr + "," + cc] = S.flags[k];
        });
        S.flags = nextF;
      }
      function shiftMerges(S, dim, start0, delta) {
        if (!S.merges || !S.merges.length) return;
        S.merges.forEach(function (m) {
          if (dim === "ROWS") {
            if (m.r1 >= start0) { m.r1 += delta; m.r2 += delta; }
          } else {
            if (m.c1 >= start0) { m.c1 += delta; m.c2 += delta; }
          }
        });
        rebuildMergeAt(S);
      }
      function guardStructOp(S, what, dim, start0, count, isDelete, inheritFromBefore) {
        load(S);
        if (S.partial) fail("大きいシートでの" + what, "LARGE_SHEET_BOUND", what);
        if (S.merges && S.merges.length) {
          var hitMerge = S.merges.some(function (m) {
            var a1 = dim === "ROWS" ? m.r1 : m.c1;
            var a2 = dim === "ROWS" ? m.r2 : m.c2;
            if (isDelete) return a1 <= start0 + count - 1 && a2 >= start0;
            // 挿入位置が結合セルの内部を分断、または inheritFromBefore で複数行/列結合の直後に干渉する場合は安全側でフォールバック
            if (a1 < start0 && start0 <= a2) return true;
            if (inheritFromBefore && a2 === start0 - 1 && a2 > a1) return true;
            return false;
          });
          if (hitMerge) fail("結合のあるシートでの" + what);
        }
        if (S.basicFilter) {
          var fr = S.basicFilter.range;
          var outside = false;
          if (fr) {
            var endIdx = dim === "ROWS" ? fr.endRowIndex : fr.endColumnIndex;
            if (typeof endIdx === "number" && start0 >= endIdx) outside = true;
          }
          if (!outside) fail("フィルタのあるシートでの" + what);
        }
      }
      function cloneFormatOnlyCell(srcCell) {
        if (!srcCell) return {};
        var out = {};
        if (srcCell.userEnteredFormat) out.userEnteredFormat = clone(srcCell.userEnteredFormat);
        if (srcCell.effectiveFormat) out.effectiveFormat = clone(srcCell.effectiveFormat);
        return out;
      }
      function writeInsertDim(S, dim, start0, count, inheritFromBefore) {
        var inherit = !!inheritFromBefore && start0 > 0;
        guardStructOp(S, dim === "ROWS" ? "行挿入" : "列挿入", dim, start0, count, false, inherit);
        var max = dim === "ROWS" ? S.rowCount : S.colCount;
        if (!isInt(start0) || !isInt(count) || start0 < 0 || count < 1 || start0 > max) fail("挿入の指定");
        var rg = { sheetId: S.id, dimension: dim, startIndex: start0, endIndex: start0 + count };
        reqs.push({ insertDimension: { range: rg, inheritFromBefore: inherit } });
        undos.push({ deleteDimension: { range: clone(rg) } });
        if (dim === "ROWS") {
          var srcRowIdx = inherit ? (start0 - 1) : start0;
          var srcRow = (srcRowIdx >= 0 && srcRowIdx < S.rows.length) ? (S.rows[srcRowIdx] || []) : [];
          while (S.rows.length < start0) S.rows.push([]);
          var insR = [];
          for (var i = 0; i < count; i++) insR.push(srcRow.map(cloneFormatOnlyCell));
          Array.prototype.splice.apply(S.rows, [start0, 0].concat(insR));
          var defPx = (srcRowIdx >= 0 && typeof S.rowPx[srcRowIdx] === "number") ? S.rowPx[srcRowIdx] : 21;
          var insPx = [], insH = [];
          for (var i2 = 0; i2 < count; i2++) { insPx.push(defPx); insH.push(false); }
          Array.prototype.splice.apply(S.rowPx, [start0, 0].concat(insPx));
          Array.prototype.splice.apply(S.rowHidden, [start0, 0].concat(insH));
          S.rowCount += count;
          if (start0 < S.frozenRows) S.frozenRows += count;
        } else {
          var srcColIdx = inherit ? (start0 - 1) : start0;
          S.rows.forEach(function (row) {
            if (!row) return;
            var srcCell = (srcColIdx >= 0 && srcColIdx < row.length) ? row[srcColIdx] : null;
            if (row.length <= start0 && !srcCell) return;
            while (row.length < start0) row.push(undefined);
            var pad = [];
            for (var j = 0; j < count; j++) pad.push(srcCell ? cloneFormatOnlyCell(srcCell) : undefined);
            Array.prototype.splice.apply(row, [start0, 0].concat(pad));
          });
          var defC = (srcColIdx >= 0 && typeof S.colPx[srcColIdx] === "number") ? S.colPx[srcColIdx] : 100;
          var insC = [], insCH = [];
          for (var j2 = 0; j2 < count; j2++) { insC.push(defC); insCH.push(false); }
          Array.prototype.splice.apply(S.colPx, [start0, 0].concat(insC));
          Array.prototype.splice.apply(S.colHidden, [start0, 0].concat(insCH));
          S.colCount += count;
          if (start0 < S.frozenCols) S.frozenCols += count;
        }
        shiftFlags(S, dim, start0, count);
        shiftMerges(S, dim, start0, count);
        if (!shiftFormulasOnStruct(S, dim, start0, count)) S.structShifted = true;
        valuesDirty = true;
        dimChangeCount += count;
        changed.push((S.name === activeName ? "" : S.name + "!") + (dim === "ROWS" ? (start0 + 1) + "行目に" + count + "行挿入" : colName(start0) + "列目に" + count + "列挿入"));
        touched[S.name] = true;
      }
      function writeDeleteDim(S, dim, start0, count) {
        usedDeleteOp = true;
        if (job.guardDelete) fail("承認なしの行列削除", "GUARD_DELETE", dim === "ROWS" ? "deleteRow" : "deleteColumn");
        guardStructOp(S, dim === "ROWS" ? "行削除" : "列削除", dim, start0, count, true, false);
        var max = dim === "ROWS" ? S.rowCount : S.colCount;
        if (!isInt(start0) || !isInt(count) || start0 < 0 || count < 1 || start0 + count > max) fail("削除の指定");
        if (count >= max) fail("全行・全列の削除");
        var rg = { sheetId: S.id, dimension: dim, startIndex: start0, endIndex: start0 + count };
        // 削除前のセル内容と幅・非表示を控え、Undo 実行時に「insertDimension → 幅・非表示復元 → セル復元」の順で戻るよう逆順積み
        var maxR = Math.min(S.rowCount, Math.max(S.rows.length, dim === "ROWS" ? start0 + count : 0));
        var maxC = 0;
        S.rows.forEach(function (rw) { if (rw && rw.length > maxC) maxC = rw.length; });
        var restoreReqs = [];
        if (dim === "ROWS") {
          var colLim = Math.max(1, maxC);
          var hasAny = false, rRows = [];
          for (var rr = start0; rr < start0 + count; rr++) {
            var vals = [];
            for (var cc = 0; cc < colLim; cc++) {
              var ce = cellAt(S, rr, cc);
              if (ce && ce.textFormatRuns) fail("文字ごとに書式のあるセル");
              var pk = pick(ce, ["userEnteredValue", "userEnteredFormat", "note"]);
              if (Object.keys(pk).length) hasAny = true;
              if (hasContent(ce)) {
                structCleared++; structOverwrite++;
                if (structSamples.length < 20) structSamples.push({ sheet: S.name, a1: colName(cc) + (rr + 1), before: cellValLabel(ce).slice(0, 60), after: "(行削除)", kind: "clear" });
              }
              vals.push(pk);
            }
            rRows.push({ values: vals });
          }
          if (hasAny) {
            restoreReqs.push({
              updateCells: {
                range: { sheetId: S.id, startRowIndex: start0, endRowIndex: start0 + count, startColumnIndex: 0, endColumnIndex: colLim },
                rows: rRows,
                fields: "userEnteredValue,userEnteredFormat,note"
              }
            });
          }
          for (var ri = start0; ri < start0 + count; ri++) {
            var rProps = { hiddenByUser: !!S.rowHidden[ri] }, rFlds = ["hiddenByUser"];
            if (typeof S.rowPx[ri] === "number") { rProps.pixelSize = S.rowPx[ri]; rFlds.push("pixelSize"); }
            restoreReqs.push({ updateDimensionProperties: { range: { sheetId: S.id, dimension: "ROWS", startIndex: ri, endIndex: ri + 1 }, properties: rProps, fields: rFlds.join(",") } });
          }
        } else {
          var rowLim = Math.max(1, maxR);
          var hasAnyC = false, cRows = [];
          for (var r2 = 0; r2 < rowLim; r2++) {
            var valsC = [];
            for (var c2 = start0; c2 < start0 + count; c2++) {
              var ceC = cellAt(S, r2, c2);
              if (ceC && ceC.textFormatRuns) fail("文字ごとに書式のあるセル");
              var pkC = pick(ceC, ["userEnteredValue", "userEnteredFormat", "note"]);
              if (Object.keys(pkC).length) hasAnyC = true;
              if (hasContent(ceC)) {
                structCleared++; structOverwrite++;
                if (structSamples.length < 20) structSamples.push({ sheet: S.name, a1: colName(c2) + (r2 + 1), before: cellValLabel(ceC).slice(0, 60), after: "(列削除)", kind: "clear" });
              }
              valsC.push(pkC);
            }
            cRows.push({ values: valsC });
          }
          if (hasAnyC) {
            restoreReqs.push({
              updateCells: {
                range: { sheetId: S.id, startRowIndex: 0, endRowIndex: rowLim, startColumnIndex: start0, endColumnIndex: start0 + count },
                rows: cRows,
                fields: "userEnteredValue,userEnteredFormat,note"
              }
            });
          }
          for (var ci = start0; ci < start0 + count; ci++) {
            var cProps = { hiddenByUser: !!S.colHidden[ci] }, cFlds = ["hiddenByUser"];
            if (typeof S.colPx[ci] === "number") { cProps.pixelSize = S.colPx[ci]; cFlds.push("pixelSize"); }
            restoreReqs.push({ updateDimensionProperties: { range: { sheetId: S.id, dimension: "COLUMNS", startIndex: ci, endIndex: ci + 1 }, properties: cProps, fields: cFlds.join(",") } });
          }
        }
        reqs.push({ deleteDimension: { range: rg } });
        // undos は最後に reverse() されるため、セル復元 → 属性復元 → insertDimension の順に積む
        restoreReqs.forEach(function (rq) { undos.push(rq); });
        undos.push({ insertDimension: { range: clone(rg), inheritFromBefore: false } });
        if (dim === "ROWS") {
          S.rows.splice(start0, count);
          S.rowPx.splice(start0, count);
          S.rowHidden.splice(start0, count);
          S.rowCount -= count;
          if (start0 < S.frozenRows) S.frozenRows = Math.max(start0, S.frozenRows - count);
        } else {
          S.rows.forEach(function (row) { if (row && row.length > start0) row.splice(start0, count); });
          S.colPx.splice(start0, count);
          S.colHidden.splice(start0, count);
          S.colCount -= count;
          if (start0 < S.frozenCols) S.frozenCols = Math.max(start0, S.frozenCols - count);
        }
        shiftFlags(S, dim, start0, -count);
        shiftMerges(S, dim, start0, -count);
        if (!shiftFormulasOnStruct(S, dim, start0, -count)) S.structShifted = true;
        valuesDirty = true;
        dimChangeCount += count;
        changed.push((S.name === activeName ? "" : S.name + "!") + (dim === "ROWS" ? (start0 + 1) + "行目から" + count + "行削除" : colName(start0) + "列目から" + count + "列削除"));
        touched[S.name] = true;
      }
      function writeCopyTo(srcS, srcRc, destRange, opt1, opt2) {
        var meta = destRange && rangeMeta.get(destRange);
        if (!meta) fail("copyTo のコピー先");
        var dstS = meta.S, dstRc0 = meta.rc;
        load(srcS); load(dstS);
        var mode = "NORMAL";
        if (opt2 === true) fail("転置つき copyTo");
        if (opt1 !== undefined && opt1 !== null) {
          if (typeof opt1 === "object" && !opt1.name) {
            var co = !!opt1.contentsOnly, fo = !!opt1.formatOnly;
            if (co && fo) fail("copyTo のオプション指定");
            mode = co ? "VALUES" : (fo ? "FORMAT" : "NORMAL");
          } else {
            var pn = typeof opt1 === "string" ? opt1 : (opt1 && typeof opt1.name === "function" ? opt1.name() : String(opt1));
            if (pn === "PASTE_VALUES") mode = "VALUES";
            else if (pn === "PASTE_FORMAT") mode = "FORMAT";
            else if (pn === "PASTE_NORMAL") mode = "NORMAL";
            else fail("未対応の copyTo: " + pn);
          }
        }
        var nr = srcRc.r2 - srcRc.r1 + 1, nc = srcRc.c2 - srcRc.c1 + 1;
        var dnr = dstRc0.r2 - dstRc0.r1 + 1, dnc = dstRc0.c2 - dstRc0.c1 + 1;
        var dstRc;
        if (dnr === 1 && dnc === 1) {
          dstRc = { r1: dstRc0.r1, c1: dstRc0.c1, r2: dstRc0.r1 + nr - 1, c2: dstRc0.c1 + nc - 1 };
        } else if (dnr === nr && dnc === nc) {
          dstRc = { r1: dstRc0.r1, c1: dstRc0.c1, r2: dstRc0.r2, c2: dstRc0.c2 };
        } else {
          fail("copyTo の範囲サイズ不一致");
        }
        if (!inGridRc(dstS, dstRc)) fail("copyTo 先がシートの範囲外");
        if (dstS.partial && dstS.bounds && (dstRc.r1 < dstS.bounds.r1 || dstRc.c1 < dstS.bounds.c1 || dstRc.r2 > dstS.bounds.r2 || dstRc.c2 > dstS.bounds.c2)) {
          fail("大きいシートで読んだ範囲の外に触るマクロ");
        }
        if (mergeHits(srcS, srcRc).length || mergeHits(dstS, dstRc).length) fail("結合を含む範囲の copyTo");
        if (mode === "NORMAL") {
          for (var fr = srcRc.r1; fr <= srcRc.r2; fr++) {
            for (var fc = srcRc.c1; fc <= srcRc.c2; fc++) {
              if (isFormula(cellAt(srcS, fr, fc))) fail("数式を含む範囲の copyTo");
            }
          }
        }
        var copyVals = null, copyFmts = null;
        if (mode === "VALUES" || mode === "NORMAL") {
          copyVals = [];
          for (var vr = srcRc.r1; vr <= srcRc.r2; vr++) {
            var vrow = [];
            for (var vc = srcRc.c1; vc <= srcRc.c2; vc++) vrow.push(gValue(srcS, vr, vc));
            copyVals.push(vrow);
          }
        }
        if (mode === "FORMAT" || mode === "NORMAL") {
          noRuns(srcS, srcRc);
          noRuns(dstS, dstRc);
          copyFmts = [];
          for (var mr = srcRc.r1; mr <= srcRc.r2; mr++) {
            var mrow = [];
            for (var mc = srcRc.c1; mc <= srcRc.c2; mc++) {
              var sc = cellAt(srcS, mr, mc);
              mrow.push(sc && sc.userEnteredFormat ? { userEnteredFormat: clone(sc.userEnteredFormat) } : {});
            }
            copyFmts.push(mrow);
          }
        }
        if (copyVals) writeValues(dstS, dstRc, copyVals);
        if (copyFmts) {
          record(dstS, dstRc, ["userEnteredFormat"], null, copyFmts, function (cell, r, c) {
            var p = copyFmts[r - dstRc.r1][c - dstRc.c1];
            if (p && p.userEnteredFormat && p.userEnteredFormat.numberFormat) {
              setPath(cell, "effectiveFormat.numberFormat", clone(p.userEnteredFormat.numberFormat));
            }
          });
        }
      }
      function makeTextFinder(scopeSheets, scopeRc, findText) {
        var needle = findText === undefined || findText === null ? "" : String(findText);
        if (!needle) fail("空文字の TextFinder");
        var opt = { matchCase: false, matchEntireCell: false, useRegex: false, matchFormula: false, ignoreDiacritics: false, start: null };
        var curMatch = null;
        var escRe = function (s) { return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); };
        var buildRegex = function () {
          if (opt.ignoreDiacritics) fail("ignoreDiacritics 付き TextFinder");
          var pat = opt.useRegex ? needle : escRe(needle);
          if (opt.matchEntireCell) pat = "^(?:" + pat + ")$";
          var flags = (opt.matchCase ? "" : "i") + (opt.matchEntireCell ? "" : "g");
          try { return new RegExp(pat, flags); } catch (e) { fail("TextFinder の正規表現"); }
        };
        var readCellStr = function (S, r, c) {
          if (opt.matchFormula) {
            var fm = gFormula(S, r, c);
            if (fm) return fm;
          }
          return gDisplay(S, r, c);
        };
        var scan = function () {
          var re = buildRegex();
          var hits = [];
          for (var si = 0; si < scopeSheets.length; si++) {
            var S = scopeSheets[si];
            load(S);
            var r1, c1, r2, c2;
            if (scopeRc) {
              r1 = scopeRc.r1; c1 = scopeRc.c1; r2 = scopeRc.r2; c2 = scopeRc.c2;
            } else {
              var l = lastOf(S);
              if (!l.r || !l.c) continue;
              r1 = 0; c1 = 0; r2 = l.r - 1; c2 = l.c - 1;
            }
            for (var r = r1; r <= r2; r++) {
              for (var c = c1; c <= c2; c++) {
                var ce = cellAt(S, r, c);
                if (!hasContent(ce)) continue;
                var txt = readCellStr(S, r, c);
                re.lastIndex = 0;
                if (re.test(txt)) hits.push({ S: S, r: r, c: c, si: si });
              }
            }
          }
          return hits;
        };
        var cmpPos = function (a, b) {
          if (a.si !== b.si) return a.si - b.si;
          if (a.r !== b.r) return a.r - b.r;
          return a.c - b.c;
        };
        var replaceOne = function (hit, rep) {
          var ce = cellAt(hit.S, hit.r, hit.c);
          if (!opt.matchFormula && isFormula(ce)) fail("数式セルへの TextFinder 置換");
          var txt = readCellStr(hit.S, hit.r, hit.c);
          var re = buildRegex();
          var next = txt.replace(re, String(rep === undefined || rep === null ? "" : rep));
          if (next === txt) return 0;
          writeValues(hit.S, { r1: hit.r, c1: hit.c, r2: hit.r, c2: hit.c }, [[next]]);
          return 1;
        };
        var tf;
        tf = wrap("TextFinder", {
          toString: function () { return "TextFinder"; },
          matchCase: function (b) { opt.matchCase = !!b; return tf; },
          matchEntireCell: function (b) { opt.matchEntireCell = !!b; return tf; },
          useRegularExpression: function (b) { opt.useRegex = !!b; return tf; },
          matchFormulaText: function (b) { opt.matchFormula = !!b; return tf; },
          ignoreDiacritics: function (b) { opt.ignoreDiacritics = !!b; return tf; },
          startFrom: function (rg) {
            var m = rg && rangeMeta.get(rg);
            if (!m) fail("startFrom の範囲");
            var idx = scopeSheets.indexOf(m.S);
            if (idx < 0) fail("startFrom のシート");
            opt.start = { si: idx, r: m.rc.r1, c: m.rc.c1 };
            curMatch = null;
            return tf;
          },
          findAll: function () {
            return scan().map(function (h) { return range(h.S, h.r, h.c, h.r, h.c); });
          },
          findNext: function () {
            var hits = scan();
            if (!hits.length) { curMatch = null; return null; }
            var anchor = curMatch || opt.start;
            var picked = null;
            if (!anchor) {
              picked = hits[0];
            } else {
              for (var i = 0; i < hits.length; i++) {
                if (cmpPos(hits[i], anchor) > 0) { picked = hits[i]; break; }
              }
              if (!picked) picked = hits[0];
            }
            curMatch = picked;
            return range(picked.S, picked.r, picked.c, picked.r, picked.c);
          },
          findPrevious: function () {
            var hits = scan();
            if (!hits.length) { curMatch = null; return null; }
            var anchor = curMatch || opt.start;
            var picked = null;
            if (!anchor) {
              picked = hits[hits.length - 1];
            } else {
              for (var i = hits.length - 1; i >= 0; i--) {
                if (cmpPos(hits[i], anchor) < 0) { picked = hits[i]; break; }
              }
              if (!picked) picked = hits[hits.length - 1];
            }
            curMatch = picked;
            return range(picked.S, picked.r, picked.c, picked.r, picked.c);
          },
          getCurrentMatch: function () {
            return curMatch ? range(curMatch.S, curMatch.r, curMatch.c, curMatch.r, curMatch.c) : null;
          },
          replaceAllWith: function (rep) {
            var hits = scan(), cnt = 0;
            for (var i = 0; i < hits.length; i++) cnt += replaceOne(hits[i], rep);
            return cnt;
          },
          replaceWith: function (rep) {
            if (!curMatch) {
              var nxt = tf.findNext();
              if (!nxt) return 0;
            }
            return replaceOne(curMatch, rep);
          }
        });
        return tf;
      }
      function parseSortSpecs(rc, specObj) {
        var list = Array.isArray(specObj) ? specObj : [specObj];
        if (!list.length) fail("sort の指定");
        return list.map(function (sp) {
          if (isInt(sp)) {
            if (sp < rc.c1 + 1 || sp > rc.c2 + 1) fail("sort の列が範囲外");
            return { col0: sp - 1, asc: true };
          }
          if (sp && typeof sp === "object" && isInt(sp.column)) {
            var c = sp.column;
            if (c < rc.c1 + 1 || c > rc.c2 + 1) fail("sort の列が範囲外");
            return { col0: c - 1, asc: sp.ascending !== false };
          }
          fail("sort の指定");
        });
      }
      function sortKeyOfCell(cell) {
        var ev = cell && cell.effectiveValue;
        if (!ev) return { empty: true, rank: 9, v: "" };
        if (ev.numberValue !== undefined) return { empty: false, rank: 0, v: ev.numberValue };
        if (ev.stringValue !== undefined) return { empty: false, rank: 1, v: ev.stringValue.toLowerCase(), raw: ev.stringValue };
        if (ev.boolValue !== undefined) return { empty: false, rank: 2, v: ev.boolValue ? 1 : 0 };
        return { empty: false, rank: 3, v: String(cell.formattedValue || "") };
      }
      function remapRowLocalFormula(fml, fromRow0, toRow0) {
        if (/\b(?:INDIRECT|OFFSET|ROW|COLUMN)\s*\(/i.test(fml)) return null;
        var out = "", i = 0, n = fml.length;
        while (i < n) {
          var ch = fml.charAt(i);
          if (ch === '"') {
            var j = i + 1;
            while (j < n) {
              if (fml.charAt(j) === '"') { if (j + 1 < n && fml.charAt(j + 1) === '"') { j += 2; continue; } j++; break; }
              j++;
            }
            out += fml.slice(i, j); i = j; continue;
          }
          if (ch === "'") {
            var j2 = i + 1;
            while (j2 < n) {
              if (fml.charAt(j2) === "'") { if (j2 + 1 < n && fml.charAt(j2 + 1) === "'") { j2 += 2; continue; } j2++; break; }
              j2++;
            }
            if (j2 < n && fml.charAt(j2) === "!") {
              j2++;
              while (j2 < n && /[A-Za-z0-9_$:]/.test(fml.charAt(j2))) j2++;
            }
            out += fml.slice(i, j2); i = j2; continue;
          }
          var mOther = /^([A-Za-z0-9_\u3000-\u9FFF]+)!([A-Za-z0-9_$:]+)/.exec(fml.slice(i));
          if (mOther) { out += mOther[0]; i += mOther[0].length; continue; }
          var prevCh = i > 0 ? fml.charAt(i - 1) : "";
          if (!/[A-Za-z0-9_!]/.test(prevCh)) {
            var mRef = /^(\$?)([A-Za-z]{1,3})(\$?)(\d+)(?![A-Za-z0-9_(])/.exec(fml.slice(i));
            if (mRef) {
              var cAbs = mRef[1], cLet = mRef[2].toUpperCase(), rAbs = mRef[3], rNum = parseInt(mRef[4], 10);
              if (rAbs === "$") {
                out += mRef[0];
              } else if (rNum - 1 === fromRow0) {
                out += cAbs + cLet + (toRow0 + 1);
              } else {
                return null;
              }
              i += mRef[0].length;
              continue;
            }
          }
          out += ch; i++;
        }
        return out;
      }
      function writeSort(S, rc, specObj) {
        if (S.partial) fail("大きいシートでの並べ替え", "LARGE_SHEET_BOUND", "sort");
        var hitMerges = mergeHits(S, rc);
        var hasHorizOnlyMerges = hitMerges.length > 0 && hitMerges.every(function (m) {
          return m.r1 === m.r2 && m.r1 >= rc.r1 && m.r2 <= rc.r2 && m.c1 >= rc.c1 && m.c2 <= rc.c2;
        });
        if (hitMerges.length && !hasHorizOnlyMerges) fail("結合のある範囲の並べ替え");
        var specs = parseSortSpecs(rc, specObj);
        for (var r = rc.r1; r <= rc.r2; r++) {
          for (var c = rc.c1; c <= rc.c2; c++) {
            var cSort = cellAt(S, r, c);
            if (cSort && cSort.textFormatRuns) fail("文字ごとに書式のあるセル");
            if (isSpillCell(cSort)) fail("数式を含む範囲の並べ替え", "FORMULA_RECALC", "sort_formula");
            if (isFormula(cSort)) {
              if (remapRowLocalFormula(cSort.userEnteredValue.formulaValue, r, r) === null) {
                fail("数式を含む範囲の並べ替え", "FORMULA_RECALC", "sort_formula");
              }
            }
          }
        }
        var gr = { sheetId: S.id, startRowIndex: rc.r1, endRowIndex: rc.r2 + 1, startColumnIndex: rc.c1, endColumnIndex: rc.c2 + 1 };
        // 元の順序をスナップショットして完全 Undo 生成
        var priors = [], rowsData = [];
        for (var r2 = rc.r1; r2 <= rc.r2; r2++) {
          var pRow = [], cRow = [], fRow = [];
          for (var c2 = rc.c1; c2 <= rc.c2; c2++) {
            var ce = cellAt(S, r2, c2);
            var fl = flagOf(S, r2, c2);
            pRow.push(pick(ce, ["userEnteredValue", "userEnteredFormat", "note"]));
            cRow.push(ce ? clone(ce) : null);
            fRow.push(fl ? clone(fl) : null);
          }
          priors.push({ values: pRow });
          rowsData.push({ idx: r2 - rc.r1, origRow: r2, cells: cRow, flags: fRow, keys: specs.map(function (sp) { return sortKeyOfCell(cellAt(S, r2, sp.col0)); }) });
        }
        if (hasHorizOnlyMerges) {
          hitMerges.forEach(function (m) {
            var mGrOld = { sheetId: S.id, startRowIndex: m.r1, endRowIndex: m.r2 + 1, startColumnIndex: m.c1, endColumnIndex: m.c2 + 1 };
            reqs.push({ unmergeCells: { range: mGrOld } });
            undos.push({ mergeCells: { range: mGrOld, mergeType: "MERGE_ALL" } });
          });
        }
        reqs.push({
          sortRange: {
            range: gr,
            sortSpecs: specs.map(function (sp) { return { dimensionIndex: sp.col0, sortOrder: sp.asc ? "ASCENDING" : "DESCENDING" }; })
          }
        });
        undos.push({ updateCells: { range: gr, rows: priors, fields: "userEnteredValue,userEnteredFormat,note" } });
        // 手元メモリ上の安定ソート（Google Sheets 準拠: 空セルは常に末尾）
        rowsData.sort(function (a, b) {
          for (var si = 0; si < specs.length; si++) {
            var ka = a.keys[si], kb = b.keys[si];
            if (ka.empty && kb.empty) continue;
            if (ka.empty) return 1;
            if (kb.empty) return -1;
            var d = 0;
            if (ka.rank !== kb.rank) d = ka.rank - kb.rank;
            else if (ka.v < kb.v) d = -1;
            else if (ka.v > kb.v) d = 1;
            if (d !== 0) return specs[si].asc ? d : -d;
          }
          return a.idx - b.idx;
        });
        var rowMap = {};
        for (var r3 = rc.r1; r3 <= rc.r2; r3++) {
          var origR = rowsData[r3 - rc.r1].origRow;
          rowMap[origR] = r3;
          var newCells = rowsData[r3 - rc.r1].cells;
          var newFlags = rowsData[r3 - rc.r1].flags;
          for (var c3 = rc.c1; c3 <= rc.c2; c3++) {
            var oldCell = cellAt(S, r3, c3);
            var bl = cellValLabel(oldCell);
            var nc = newCells[c3 - rc.c1];
            var nf = newFlags[c3 - rc.c1];
            if (nc && isFormula(nc) && origR !== r3) {
              var remapped = remapRowLocalFormula(nc.userEnteredValue.formulaValue, origR, r3);
              if (remapped !== null) {
                nc.userEnteredValue.formulaValue = remapped;
                delete nc.effectiveValue;
                delete nc.formattedValue;
                nf = nf || {};
                nf.wv = false; nf.efu = true;
              }
            }
            var rowArr = S.rows[r3] || (S.rows[r3] = []);
            rowArr[c3] = nc || {};
            if (nf) S.flags[r3 + "," + c3] = nf;
            else delete S.flags[r3 + "," + c3];
            var al = cellValLabel(nc);
            var dk = S.name + "\0" + r3 + "," + c3;
            var de = diffMap[dk];
            if (!de) diffMap[dk] = { sheet: S.name, r: r3, c: c3, val: true, fmt: true, before: bl, after: al, hasBefore: true };
            else { if (!de.hasBefore) { de.before = bl; de.hasBefore = true; } de.val = true; de.fmt = true; de.after = al; }
          }
        }
        if (hasHorizOnlyMerges) {
          hitMerges.forEach(function (m) {
            if (rowMap[m.r1] !== undefined) { m.r1 = rowMap[m.r1]; m.r2 = rowMap[m.r2]; }
            var mGrNew = { sheetId: S.id, startRowIndex: m.r1, endRowIndex: m.r2 + 1, startColumnIndex: m.c1, endColumnIndex: m.c2 + 1 };
            reqs.push({ mergeCells: { range: mGrNew, mergeType: "MERGE_ALL" } });
            undos.push({ unmergeCells: { range: mGrNew } });
          });
          rebuildMergeAt(S);
        }
        valuesDirty = true;
        var a1 = (S.name === activeName ? "" : S.name + "!") + rectA1(rc);
        if (changed[changed.length - 1] !== a1) changed.push(a1);
        touched[S.name] = true;
      }
      function filterObj(S) {
        return wrap("Filter", {
          toString: function () { return "Filter"; },
          getRange: function () {
            load(S);
            if (!S.basicFilter || !S.basicFilter.range) fail("フィルタの範囲が分からない");
            var gr = S.basicFilter.range;
            return range(S, gr.startRowIndex || 0, gr.startColumnIndex || 0, (gr.endRowIndex || S.rowCount) - 1, (gr.endColumnIndex || S.colCount) - 1);
          },
          remove: function () {
            load(S);
            if (!S.basicFilter) return;
            var prev = clone(S.basicFilter);
            reqs.push({ clearBasicFilter: { sheetId: S.id } });
            undos.push({ setBasicFilter: { filter: prev } });
            S.basicFilter = null;
            dimChangeCount++;
            changed.push((S.name === activeName ? "" : S.name + "!") + "フィルタを解除");
            touched[S.name] = true;
          }
        });
      }
      function writeCreateFilter(S, rc) {
        load(S);
        if (S.basicFilter) fail("既にフィルタがあります");
        var gr = { sheetId: S.id, startRowIndex: rc.r1, endRowIndex: rc.r2 + 1, startColumnIndex: rc.c1, endColumnIndex: rc.c2 + 1 };
        var filt = { range: gr };
        reqs.push({ setBasicFilter: { filter: clone(filt) } });
        undos.push({ clearBasicFilter: { sheetId: S.id } });
        S.basicFilter = filt;
        dimChangeCount++;
        changed.push((S.name === activeName ? "" : S.name + "!") + rectA1(rc) + " にフィルタを設定");
        touched[S.name] = true;
        return filterObj(S);
      }
      function splitSheetA1(raw) {
        var s = String(raw || "").trim();
        var bang = s.indexOf("!");
        if (bang < 0) return { sheet: null, a1: s };
        var head = s.slice(0, bang).trim(), tail = s.slice(bang + 1).trim();
        if (head.length >= 2 && head.charAt(0) === "'" && head.charAt(head.length - 1) === "'") {
          head = head.slice(1, -1).replace(/''/g, "'");
        }
        return { sheet: head, a1: tail };
      }
      function resolveSheet(n) {
        if (typeof n !== "string" || !n) return null;
        if (n === active.name) return sheetObj(active);
        if (preKnown[n]) return sheetObj(model(n));
        if (allSheetNames && allSheetNames.indexOf(n) < 0) return null;
        fail("ほかのシート: " + n, "OTHER_SHEET", n);
      }
      var active = model(activeName);
      var ss = wrap("Spreadsheet", {
        toString: function () { return "Spreadsheet"; },
        getName: function () { load(active); return props && props.title !== undefined ? props.title : fail("ブックの名前"); },
        getId: function () { return String(job.ssId || ""); },
        getUrl: function () { return "https://docs.google.com/spreadsheets/d/" + job.ssId + "/edit"; },
        getSpreadsheetTimeZone: function () { load(active); return props.timeZone; },
        getSpreadsheetLocale: function () { load(active); return props.locale; },
        getActiveSheet: function () { return sheetObj(active); },
        getActiveRange: function () { return selRange(active, selParts[0]); },
        getActiveCell: function () { return selRange(active, firstCell(selParts[0])); },
        getCurrentCell: function () { return selRange(active, firstCell(selParts[0])); },
        getActiveRangeList: function () { return selList(active); },
        getSelection: function () { return selectionObj(active); },
        getDataRange: function () { return sheetObj(active).getDataRange(); },
        getLastRow: function () { return sheetObj(active).getLastRow(); },
        getLastColumn: function () { return sheetObj(active).getLastColumn(); },
        getRange: function (a1) {
          if (arguments.length !== 1 || typeof a1 !== "string") fail("ブックの getRange の指定");
          var sp = splitSheetA1(a1);
          if (!sp.sheet) return sheetObj(active).getRange(sp.a1);
          var tgtSh = resolveSheet(sp.sheet);
          if (!tgtSh) fail("シート「" + sp.sheet + "」が見つからない");
          return tgtSh.getRange(sp.a1);
        },
        getRangeList: function (a1s) {
          if (!Array.isArray(a1s) || a1s.some(function (s) { return String(s).indexOf("!") >= 0; })) fail("ブックの getRangeList の指定");
          return sheetObj(active).getRangeList(a1s);
        },
        getSheetByName: function (n) { return resolveSheet(n); },
        getSheets: function () {
          if (allSheetNames && allSheetNames.length && allSheetNames.every(function (nm) { return nm === active.name || !!preKnown[nm]; })) {
            return allSheetNames.map(function (nm) { return sheetObj(nm === active.name ? active : model(nm)); });
          }
          fail("ほかのシート: getSheets", "OTHER_SHEET", "Spreadsheet.getSheets");
        },
        toast: function (m) { toasts.push(String(m || "")); },
        createTextFinder: function (findText) {
          var shList = ss.getSheets().map(function (sh) { return sh.getName() === active.name ? active : model(sh.getName()); });
          return makeTextFinder(shList, null, findText);
        }
      });
      var app = wrap("SpreadsheetApp", {
        toString: function () { return "SpreadsheetApp"; },
        getActive: function () { return ss; },
        getActiveSpreadsheet: function () { return ss; },
        getActiveSheet: function () { return sheetObj(active); },
        getActiveRange: function () { return selRange(active, selParts[0]); },
        getActiveRangeList: function () { return selList(active); },
        getCurrentCell: function () { return selRange(active, firstCell(selParts[0])); },
        getSelection: function () { return selectionObj(active); },
        flush: function () {},
        getUi: function () {
          return wrap("Ui", {
            alert: function (m1, m2) { toasts.push(String(m2 || m1 || "")); },
            toast: function (m) { toasts.push(String(m || "")); }
          });
        },
        ColorType: ENUM.ColorType, WrapStrategy: ENUM.WrapStrategy, Direction: ENUM.Direction, Dimension: ENUM.Dimension, BorderStyle: ENUM.BorderStyle, CopyPasteType: ENUM.CopyPasteType
      });

      // ---- マクロの元を組み立てて走らせる（GAS の道と同じく全文を new Function で包む） ----
      var fb = function (why, code, detail) {
        var cl = code ? { code: String(code), detail: String(detail || why) } : classifyFallback(why);
        return { kind: "fallback", code: cl.code, detail: cl.detail, reason: String(why || "") };
      };
      var src = String(job.src || ""), name = String(job.name || "");
      if (!activeName) return fb("シートが分からない");
      if (!/^[A-Za-z_$À-￿][0-9A-Za-z_$À-￿]*$/.test(name)) return fb("関数の名前の形");
      // コメント・文字列リテラルを除いたコード片に対して禁止構文を検査する
      var stripJsForGuard = function (s0) {
        var outS = "", n0 = s0.length, i0 = 0, prevT = "";
        var rePrev = { "": 1, "(": 1, "[": 1, "{": 1, ",": 1, ";": 1, ":": 1, "=": 1, "?": 1, "!": 1, "&": 1, "|": 1, "^": 1, "~": 1, "+": 1, "-": 1, "*": 1, "/": 1, "%": 1, "<": 1, ">": 1, return: 1, case: 1, throw: 1, in: 1, instanceof: 1, typeof: 1, void: 1, delete: 1, new: 1, yield: 1, await: 1, of: 1, else: 1, do: 1 };
        while (i0 < n0) {
          var c0 = s0.charAt(i0), c1 = s0.charAt(i0 + 1);
          if (c0 === "/" && c1 === "/") { i0 += 2; while (i0 < n0 && s0.charAt(i0) !== "\n" && s0.charAt(i0) !== "\r") i0++; outS += " "; continue; }
          if (c0 === "/" && c1 === "*") { var e0 = s0.indexOf("*/", i0 + 2); i0 = e0 >= 0 ? e0 + 2 : n0; outS += " "; continue; }
          if (c0 === "/" && rePrev[prevT]) {
            var j0 = i0 + 1, inC = false, okR = false;
            while (j0 < n0) {
              var rc0 = s0.charAt(j0);
              if (rc0 === "\\" && j0 + 1 < n0) { j0 += 2; continue; }
              if (rc0 === "\n" || rc0 === "\r") break;
              if (rc0 === "[") inC = true;
              else if (rc0 === "]" && inC) inC = false;
              else if (rc0 === "/" && !inC) { j0++; while (j0 < n0 && /[a-z]/i.test(s0.charAt(j0))) j0++; okR = true; break; }
              j0++;
            }
            if (okR) { outS += "/(?:)/"; prevT = "lit"; i0 = j0; continue; }
          }
          if (c0 === "'" || c0 === '"' || c0 === "`") {
            var q0 = c0, j1 = i0 + 1;
            while (j1 < n0) {
              var sc0 = s0.charAt(j1);
              if (sc0 === "\\" && j1 + 1 < n0) { j1 += 2; continue; }
              if (sc0 === q0) { j1++; break; }
              if (q0 !== "`" && (sc0 === "\n" || sc0 === "\r")) break;
              j1++;
            }
            outS += '""'; prevT = "lit"; i0 = j1; continue;
          }
          if (/[A-Za-z_$]/.test(c0)) {
            var j2 = i0 + 1;
            while (j2 < n0 && /[0-9A-Za-z_$]/.test(s0.charAt(j2))) j2++;
            var id0 = s0.slice(i0, j2);
            outS += id0; prevT = id0; i0 = j2; continue;
          }
          outS += c0;
          if (!/\s/.test(c0)) prevT = /[0-9]/.test(c0) ? "0" : c0;
          i0++;
        }
        return outS;
      };
      if (/\beval\s*\(|\bFunction\s*\(|\bimport\s*\(|\basync\b|\bawait\b/.test(stripJsForGuard(src))) return fb("eval・async などを使うマクロ");
      var trap = function (nm) {
        return new Proxy(function () {}, {
          get: function (t, p) { if (typeof p === "symbol") return undefined; fail(nm + "." + String(p), "EXTERNAL_GLOBAL", nm + "." + String(p)); },
          apply: function () { fail(nm, "EXTERNAL_GLOBAL", nm); },
          construct: function () { fail(nm, "EXTERNAL_GLOBAL", nm); }
        });
      };
      var dateTrap = new Proxy(RealDate, {
        get: function (t, p) {
          if (p === "prototype" || typeof p === "symbol") return t[p];
          if (p === "now") return function () { return RealDate.now(); };
          if (p === "UTC") return RealDate.UTC;
          if (p === "parse") return RealDate.parse;
          fail("Date." + String(p), "DATE_UNSUPPORTED", "Date." + String(p));
        },
        apply: function () { fail("Date（時刻はブラウザと GAS で時間帯が違う）", "DATE_UNSUPPORTED", "Date()"); },
        construct: function (t, args) {
          if (!args || !args.length) fail("new Date（時刻はブラウザと GAS で時間帯が違う）", "DATE_UNSUPPORTED", "new Date()");
          if (args.length === 1) {
            var v = args[0];
            if (typeof v === "number" || v instanceof RealDate) return new RealDate(v);
            if (typeof v === "string") {
              if (getTzMin() === null) fail("new Date（未対応タイムゾーン）", "DATE_UNSUPPORTED", v);
              var parsed = new RealDate(v);
              if (!isFinite(parsed.getTime())) fail("Date 文字列の解釈", "DATE_UNSUPPORTED", v);
              return parsed;
            }
            fail("new Date の引数", "DATE_UNSUPPORTED", "new Date(...)");
          }
          var tzMin = getTzMin();
          if (tzMin === null) fail("new Date（未対応タイムゾーン）", "DATE_UNSUPPORTED", "new Date(y,m,...)");
          var y = Number(args[0]), mo = Number(args[1]), da = args.length > 2 ? Number(args[2]) : 1;
          var hh = args.length > 3 ? Number(args[3]) : 0, mm = args.length > 4 ? Number(args[4]) : 0;
          var ss = args.length > 5 ? Number(args[5]) : 0, ms = args.length > 6 ? Number(args[6]) : 0;
          return new RealDate(RealDate.UTC(y, mo, da, hh, mm, ss, ms) - tzMin * 60000);
        }
      });
      var logger = {
        log: function () { logs.push(Array.prototype.slice.call(arguments).map(String).join(" ")); return logger; },
        getLog: function () { return logs.join("\n"); },
        clear: function () { logs.length = 0; }
      };
      var cons = {};
      ["log", "info", "warn", "error", "debug"].forEach(function (k) { cons[k] = function () { if (logs.length < 50) logs.push(Array.prototype.slice.call(arguments).map(String).join(" ")); }; });
      cons.time = cons.timeEnd = function () {};
      var hosts = HOST_GLOBALS.filter(function (h) { return GAS_GLOBALS.indexOf(h) < 0; });
      var params = ["SpreadsheetApp", "shelf", "Logger", "console", "Date", "Promise", "Intl"].concat(GAS_GLOBALS, hosts);
      var args = [app, function () { fail("棚を呼ぶマクロ"); }, logger, cons, dateTrap, trap("Promise"), trap("Intl")]
        .concat(GAS_GLOBALS.map(trap), hosts.map(function () { return undefined; }));
      var ret;
      var ctorDesc = Object.getOwnPropertyDescriptor(Function.prototype, "constructor");
      try {
        var maker = Function.apply(null, params.concat([src + "\nreturn (typeof " + name + " === 'function') ? " + name + " : null;"]));
        var fn = maker.apply(undefined, args);
        if (typeof fn !== "function") return fb("関数「" + name + "」が見つからない");
        try { Object.defineProperty(Function.prototype, "constructor", { value: undefined, writable: true, configurable: true }); } catch (eC1) {}
        try {
          ret = fn.call({});
        } finally {
          if (ctorDesc) { try { Object.defineProperty(Function.prototype, "constructor", ctorDesc); } catch (eC2) {} }
        }
      } catch (e) {
        if (poisoned) return fb(poisoned, poisonedCode, poisonedDetail);
        return fb("エラー: " + ((e && e.message) || e), "RUNTIME_ERROR", (e && e.name) ? (e.name + ": " + (e.message || "")) : String(e));
      }
      if (poisoned) return fb(poisoned, poisonedCode, poisonedDetail);
      var msg = [];
      if (ret !== undefined && ret !== null && ret !== "") {
        if (typeof ret.then === "function") return fb("Promise を返すマクロ");
        msg.push(String(ret).slice(0, 200));
      }
      if (toasts.length) msg.push(toasts.join(" / ").slice(0, 200));
      var sheetsOut = {};
      Object.keys(touched).forEach(function (n) {
        if (models[n] && models[n].partial) return;
        var l = lastOf(models[n]);
        sheetsOut[n] = { lastRow: l.r, lastCol: l.c, maxRows: models[n].rowCount, maxCols: models[n].colCount };
      });
      var undoByReq = undoStarts.map(function (stIdx, idx) {
        var edIdx = (idx + 1 < undoStarts.length) ? undoStarts[idx + 1] : undos.length;
        return undos.slice(stIdx, edIdx).reverse();
      });
      return {
        kind: "done",
        dryRun: !!job.dryRun,
        text: name + " を実行しました" + (msg.length ? "（" + msg.join(" / ") + "）" : ""),
        // reqs には独自プロパティ push（関数）が付いているため、Worker.postMessage の structuredClone 用に素の配列へ複製する
        requests: reqs.slice(),
        undo: undos.slice().reverse(),
        undoByReq: undoByReq,
        changed: changed,
        sheets: sheetsOut,
        preview: buildPreview(),
        valuesWritten: valuesDirty,
        usedDeleteOp: usedDeleteOp,
        loads: loads,
        logs: logs.slice(0, 50),
        toasts: toasts.slice(0, 10),
        retText: (ret !== undefined && ret !== null && ret !== "") ? String(ret).slice(0, 300) : "",
        ret: test ? ret : undefined
      };
    }
    return { run: run, FIELDS: FIELDS };
  }
  if (typeof module === 'object' && module && module.exports) {
    module.exports = { comboMacroRunnerCore: comboMacroRunnerCore, createCore: comboMacroRunnerCore };
  }
