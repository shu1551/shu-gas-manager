  // ---- マイマクロを画面の中で走らせる（GAS を起こさない） ----
  // マクロの元を画面の中の SpreadsheetApp の代わりで走らせる。読む所はその場で Sheets API に聞き、
  // 書く所はためて最後に 1 回の batchUpdate で撃つ。代わりに無い命令や、GAS と答えが食い違うおそれの
  // ある所に当たったら、何も書かずに今の GAS の道へ回す（マクロが try で握りつぶしても回す）。
  // comboMacroRunnerCore は外の変数を一つも使わない（toString() して Worker の中で動かすため）。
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
      "URL", "performance", "crypto"];
    var FIELDS = "properties(title,locale,timeZone,defaultFormat),sheets(properties(sheetId,title,index,hidden," +
      "gridProperties(rowCount,columnCount,frozenRowCount,frozenColumnCount)),merges,data(startRow,startColumn," +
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
    function hasContent(cell) { return !!(cell && cell.userEnteredValue && Object.keys(cell.userEnteredValue).length); }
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
      var test = !!job.test, poisoned = "";
      function fail(why) {
        if (!test && !poisoned) poisoned = String(why);
        throw new Error("UNSUPPORTED: " + why);
      }
      var base = "https://sheets.googleapis.com/v4/spreadsheets/" + encodeURIComponent(job.ssId || "");
      var props = null, models = {}, reqs = [], undos = [], changed = [], touched = {}, toasts = [], logs = [];
      var valuesDirty = false, loads = 0;
      var activeName = String(job.sheetName || "");
      var preJson = job.pre || null;   // 実行の前に読んでおいた今のシートの中身（読む往復を省く）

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
        if (preJson && S.name === activeName) { js = preJson; preJson = null; }
        else {
          var qTarget = pRange ? (q + "!" + pRange) : q;
          js = getJson(base + "?ranges=" + encodeURIComponent(qTarget) + "&fields=" + encodeURIComponent(FIELDS));
        }
        if (js.properties) props = js.properties;
        var sh = js.sheets && js.sheets[0];
        if (!sh || !sh.properties || sh.properties.title !== S.name) fail("シート「" + S.name + "」を読めません");
        var p = sh.properties, gp = p.gridProperties || {};
        S.id = p.sheetId; S.index = p.index || 0;
        S.rowCount = gp.rowCount || 0; S.colCount = gp.columnCount || 0; S.frozenRows = gp.frozenRowCount || 0;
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
        } else {
          S.rows = []; S.rowPx = []; S.colPx = [];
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
            (d.rowMetadata || []).forEach(function (m, ri) { if (m && typeof m.pixelSize === "number") S.rowPx[sr + ri] = m.pixelSize; });
            (d.columnMetadata || []).forEach(function (m, ci) { if (m && typeof m.pixelSize === "number") S.colPx[sc + ci] = m.pixelSize; });
          });
        }
        S.merges = (sh.merges || []).map(function (m) {
          return { r1: m.startRowIndex || 0, c1: m.startColumnIndex || 0, r2: (m.endRowIndex || 1) - 1, c2: (m.endColumnIndex || 1) - 1 };
        });
        S.mergeAt = {};
        S.merges.forEach(function (m) { for (var r = m.r1; r <= m.r2; r++) for (var c = m.c1; c <= m.c2; c++) S.mergeAt[r + "," + c] = m; });
        S.loaded = true;
        return S;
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

      // ---- 1 つのセルの答え（GAS で確かめた返し方に合わせる） ----
      function gValue(S, r, c) {
        var cell = cellAt(S, r, c);
        guardDerived(S, r, c, cell, "値");
        var ev = cell && cell.effectiveValue;
        if (!ev) return "";
        if (ev.numberValue !== undefined) { if (looksDateNf(effNf(cell))) fail("日付・時刻の値"); return ev.numberValue; }
        if (ev.stringValue !== undefined) return ev.stringValue;
        if (ev.boolValue !== undefined) return ev.boolValue;
        if (ev.errorValue && typeof cell.formattedValue === "string") return cell.formattedValue;
        fail("読めない値");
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
        if (!st) return dflt();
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
        bg: { path: "userEnteredFormat.backgroundColorStyle", conv: function (v) { var c = color(v, false); return c ? { rgbColor: c } : undefined; } },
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
      function isPlainText(v) {
        if (/^[+\-@]/.test(v) && v !== "-") return false;
        if (/^[０-９]+$/.test(v)) return true;
        if (!/[0-9０-９]/.test(v)) return true;
        var rest = v.replace(/[年月日時分秒午前後令和平成昭大正明治円〇一二三四五六七八九十百千万億兆]/g, "");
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
        if (/^(true|false)$/i.test(v)) {
          if (t === "TEXT") fail("文字の書式のセルへ TRUE/FALSE");
          return { kind: "bool", uv: { boolValue: v.toLowerCase() === "true" } };
        }
        if (!isPlainText(v)) fail("数や日付に読まれるかもしれない文字「" + v.slice(0, 20) + "」");
        return { kind: "str", uv: { stringValue: v } };
      }
      function rectA1(rc) {
        var a = colName(rc.c1) + (rc.r1 + 1);
        return (rc.r1 === rc.r2 && rc.c1 === rc.c2) ? a : a + ":" + colName(rc.c2) + (rc.r2 + 1);
      }
      // 1 回の書き込み: 先の要求・戻しの要求（書く前の中身）・手元の写しの書き換え
      function record(S, rc, paths, uniform, perCell, after) {
        var gr = { sheetId: S.id, startRowIndex: rc.r1, endRowIndex: rc.r2 + 1, startColumnIndex: rc.c1, endColumnIndex: rc.c2 + 1 };
        var fields = paths.join(","), priors = [], same = true, first;
        for (var r = rc.r1; r <= rc.r2; r++) {
          var row = [];
          for (var c = rc.c1; c <= rc.c2; c++) {
            var pk = pick(cellAt(S, r, c), paths), js = JSON.stringify(pk);
            if (first === undefined) first = js; else if (js !== first) same = false;
            row.push(pk);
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
          if (isFormula(cell)) { flag(S, r, c).efu = true; return; }
          var nf = cell.userEnteredFormat && cell.userEnteredFormat.numberFormat;
          setPath(cell, "effectiveFormat.numberFormat", clone(nf));
        };
      }
      function writeFmt(S, rc, key, v) {
        var sp = SPEC[key], val = sp.conv(v), patch = {};
        if (val !== undefined) setPath(patch, sp.path, val);
        if (sp.text) noRuns(S, rc);
        record(S, rc, [sp.path], patch, null, key === "nf" ? afterNf(S) : null);
      }
      function writeFmtGrid(S, rc, key, grid) {
        checkGrid(rc, grid);
        var sp = SPEC[key];
        if (sp.text) noRuns(S, rc);
        var per = grid.map(function (row) { return row.map(function (v) { var val = sp.conv(v), p = {}; if (val !== undefined) setPath(p, sp.path, val); return p; }); });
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
        var cvs = grid.map(function (row, i) { return row.map(function (v, j) { return toCellValue(v, cellAt(S, rc.r1 + i, rc.c1 + j)); }); });
        var per = cvs.map(function (row) { return row.map(function (cv) { return cv.uv ? { userEnteredValue: cv.uv } : {}; }); });
        record(S, rc, ["userEnteredValue"], null, per, function (cell, r, c) {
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
      function clearCells(S, rc, values, formats) {
        if (formats && mergeHits(S, rc).length) fail("結合のある所の書式を消す");
        noRuns(S, rc);
        var paths = [];
        if (values) paths.push("userEnteredValue");
        if (formats) paths.push("userEnteredFormat");
        record(S, rc, paths, {}, null, function (cell, r, c) {
          var f = flag(S, r, c);
          if (values) { delete cell.formattedValue; delete cell.effectiveValue; f.wf = false; f.wv = true; f.efu = false; }
          if (formats) {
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
            fail(kind + "." + p);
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
        Dimension: mkEnum("Dimension", ["COLUMNS", "ROWS"])
      };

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
      function range(S, r1, c1, r2, c2, form) {
        load(S);
        var rc = { r1: r1, c1: c1, r2: r2, c2: c2 };
        if (!inGridRc(S, rc)) fail("シートの外の範囲");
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
            if (typeof v === "string" && v.charAt(0) === "=" && (r1 !== r2 || c1 !== c2)) fail("いくつものセルへ同じ式");
            writeValues(S, rc, each(function () { return v; }));
            return R;
          },
          setValues: function (g) { writeValues(S, rc, g); return R; },
          setFormula: function (f) {
            if (typeof f !== "string" || !f) fail("式の指定");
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
          clearFormat: function () { clearCells(S, rc, false, true); return R; }
        });
        return R;
      }
      function rangeList(ranges) {
        var L;
        var each = function (name) { return function () { var a = arguments; ranges.forEach(function (rg) { rg[name].apply(rg, a); }); return L; }; };
        var o = { toString: function () { return "RangeList"; }, getRanges: function () { return ranges.slice(); } };
        ["setBackground", "setFontColor", "setFontWeight", "setFontStyle", "setFontSize", "setFontFamily", "setFontLine",
          "setHorizontalAlignment", "setVerticalAlignment", "setWrap", "setWrapStrategy", "setNumberFormat", "setNote",
          "setValue", "setFormula", "clear", "clearContent", "clearFormat", "clearNote"].forEach(function (n) { o[n] = each(n); });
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
          getLastRow: function () { load(S); return lastOf(S).r; },
          getLastColumn: function () { load(S); return lastOf(S).c; },
          getDataRange: function () { load(S); var l = lastOf(S); return l.r ? range(S, 0, 0, l.r - 1, l.c - 1) : range(S, 0, 0, 0, 0); },
          getColumnWidth: function (c) { return dimPx(S.colPx, c, S.colCount, "列の幅"); },
          getRowHeight: function (r) { return dimPx(S.rowPx, r, S.rowCount, "行の高さ"); },
          getRange: function (a, b, c, d) {
            if (typeof a === "string" && arguments.length === 1) {
              var p = parseA1(S, a);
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
          appendRow: function (arr) {
            load(S);
            if (!Array.isArray(arr) || !arr.length) fail("appendRow の指定");
            var r0 = lastOf(S).r;
            if (r0 >= S.rowCount || arr.length > S.colCount) fail("行・列が足りない appendRow");
            writeValues(S, { r1: r0, c1: 0, r2: r0, c2: arr.length - 1 }, [arr]);
            return me;
          },
          setColumnWidth: function (c, w) { writeDim(S, "COLUMNS", c, 1, w); return me; },
          setColumnWidths: function (c, n, w) { writeDim(S, "COLUMNS", c, n, w); return me; },
          setRowHeight: function (r, h) { writeDim(S, "ROWS", r, 1, h); return me; }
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
        changed.push((S.name === activeName ? "" : S.name + "!") + (dim === "COLUMNS" ? colName(s0) + "列の幅" : (s0 + 1) + "行の高さ"));
        touched[S.name] = true;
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
        getDataRange: function () { return sheetObj(active).getDataRange(); },
        getLastRow: function () { return sheetObj(active).getLastRow(); },
        getLastColumn: function () { return sheetObj(active).getLastColumn(); },
        getRange: function (a1) {
          if (arguments.length !== 1 || typeof a1 !== "string" || a1.indexOf("!") >= 0) fail("ブックの getRange の指定");
          return sheetObj(active).getRange(a1);
        },
        getRangeList: function (a1s) {
          if (!Array.isArray(a1s) || a1s.some(function (s) { return String(s).indexOf("!") >= 0; })) fail("ブックの getRangeList の指定");
          return sheetObj(active).getRangeList(a1s);
        },
        getSheetByName: function (n) { if (n === active.name) return sheetObj(active); fail("ほかのシート"); },
        toast: function (m) { toasts.push(String(m || "")); }
      });
      var app = wrap("SpreadsheetApp", {
        toString: function () { return "SpreadsheetApp"; },
        getActive: function () { return ss; },
        getActiveSpreadsheet: function () { return ss; },
        getActiveSheet: function () { return sheetObj(active); },
        getActiveRange: function () { return selRange(active, selParts[0]); },
        getActiveRangeList: function () { return selList(active); },
        getCurrentCell: function () { return selRange(active, firstCell(selParts[0])); },
        flush: function () {},
        getUi: function () {
          return wrap("Ui", {
            alert: function (m1, m2) { toasts.push(String(m2 || m1 || "")); },
            toast: function (m) { toasts.push(String(m || "")); }
          });
        },
        ColorType: ENUM.ColorType, WrapStrategy: ENUM.WrapStrategy, Direction: ENUM.Direction, Dimension: ENUM.Dimension
      });

      // ---- マクロの元を組み立てて走らせる（GAS の道と同じく全文を new Function で包む） ----
      var fb = function (why) { return { kind: "fallback", reason: why }; };
      var src = String(job.src || ""), name = String(job.name || "");
      if (!activeName) return fb("シートが分からない");
      if (!/^[A-Za-z_$À-￿][0-9A-Za-z_$À-￿]*$/.test(name)) return fb("関数の名前の形");
      if (/\beval\s*\(|\bFunction\s*\(|\bimport\s*\(|\basync\b|\bawait\b/.test(src)) return fb("eval・async などを使うマクロ");
      var trap = function (nm) {
        return new Proxy(function () {}, {
          get: function (t, p) { if (typeof p === "symbol") return undefined; fail(nm + "." + String(p)); },
          apply: function () { fail(nm); },
          construct: function () { fail(nm); }
        });
      };
      var RealDate = Date;
      var dateTrap = new Proxy(RealDate, {
        get: function (t, p) {
          if (p === "prototype" || typeof p === "symbol") return t[p];
          if (p === "now") return function () { return RealDate.now(); };
          fail("Date." + String(p));
        },
        apply: function () { fail("Date（時刻はブラウザと GAS で時間帯が違う）"); },
        construct: function () { fail("new Date（時刻はブラウザと GAS で時間帯が違う）"); }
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
      try {
        var maker = Function.apply(null, params.concat([src + "\nreturn (typeof " + name + " === 'function') ? " + name + " : null;"]));
        var fn = maker.apply(undefined, args);
        if (typeof fn !== "function") return fb("関数「" + name + "」が見つからない");
        ret = fn.call({});
      } catch (e) {
        return fb(poisoned || ("エラー: " + ((e && e.message) || e)));
      }
      if (poisoned) return fb(poisoned);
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
        sheetsOut[n] = { lastRow: l.r, lastCol: l.c };
      });
      return {
        kind: "done",
        text: name + " を実行しました" + (msg.length ? "（" + msg.join(" / ") + "）" : ""),
        requests: reqs,
        undo: undos.slice().reverse(),
        changed: changed,
        sheets: sheetsOut,
        valuesWritten: valuesDirty,
        loads: loads,
        logs: logs.slice(0, 50),
        toasts: toasts.slice(0, 10),
        retText: (ret !== undefined && ret !== null && ret !== "") ? String(ret).slice(0, 300) : "",
        ret: test ? ret : undefined
      };
    }
    return { run: run, FIELDS: FIELDS };
  }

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
      if (Number(dims.rows) > 0) box.r2 = Math.min(box.r2, Number(dims.rows) - 1);
      if (Number(dims.cols) > 0) box.c2 = Math.min(box.c2, Number(dims.cols) - 1);
    }
    if (box.r2 < box.r1 || box.c2 < box.c1) return "";
    var cells = (box.r2 - box.r1 + 1) * (box.c2 - box.c1 + 1);
    if (cells > 30000) return "";
    return colStr(box.c1) + (box.r1 + 1) + ":" + colStr(box.c2) + (box.r2 + 1);
  }

  // 画面の中で走らせられないときの理由（空なら走らせる）
  function myMacroInBrowserBlocker(item, sheetName) {
    if (!item || item.src !== "my" || !item.name) return "マイマクロでない";
    if (typeof Worker !== "function" || typeof Blob !== "function" || typeof URL === "undefined" || !URL.createObjectURL || typeof fetch !== "function") return "この画面では Worker が使えない";
    if (!state.oauthToken || !state.target.id || state.target.kind !== "sheet" || !sheetName) return "対象のシートが分からない";
    if (els.chkBackup && els.chkBackup.checked) return "控えが ON";
    var cc = state.quick && state.quick.codeCache;
    if (!cc || typeof cc.src !== "string" || !cc.src || !state.quick.myStamp || cc.stamp !== state.quick.myStamp) return "マクロの元がまだ届いていない";
    var dims = state.sheetDimsMap && state.sheetDimsMap[sheetName];
    if (dims && Number(dims.rows || 0) * Number(dims.cols || 0) > 30000) {
      if (!inferLargeSheetPartialRange(item, sheetName)) return "大きいシート";
    }
    return "";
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
  function tryRunMyMacroInBrowser(item, sheetName, fallbackFn) {
    var why = myMacroInBrowserBlocker(item, sheetName);
    if (why) {
      appendLog(els.traceLog, "is-info", "[GAS の道] " + ((item && item.name) || ""), why);
      return false;
    }
    if (state.busy) {
      appendLog(els.chatLog, "is-err", "⚠ 別の処理を実行中です", "完了までお待ちください。");
      return true;
    }
    var w;
    try { w = new Worker(getMacroWorkerUrl()); } catch (eW) {
      appendLog(els.traceLog, "is-info", "[GAS の道] " + item.name, "Worker を作れません: " + ((eW && eW.message) || eW));
      return false;
    }
    var dimsNow = state.sheetDimsMap && state.sheetDimsMap[sheetName];
    var isLargeSheet = !!(dimsNow && Number(dimsNow.rows || 0) * Number(dimsNow.cols || 0) > 30000);
    var partialRange = isLargeSheet ? inferLargeSheetPartialRange(item, sheetName) : "";
    var label = "マイマクロ " + item.name;
    var t0 = performance.now();
    var done = false;
    var pre = partialRange ? null : grabMacroPre(sheetName);
    var tSent = 0, tBack = 0, usedPre = false;
    var traceTimes = function (out, tEnd) {
      var ms = function (a, b) { return Math.max(0, Math.round(b - a)) + "ms"; };
      appendLog(els.traceLog, "is-info", "[画面の中] " + item.name,
        "読み: " + (usedPre ? "先読みを使用" : "その場で読む") + (out && out.loads ? "（読み " + out.loads + " 回）" : "") +
        " ／ 待ち " + ms(t0, tSent) + " ／ 走り " + ms(tSent, tBack) + (tEnd ? " ／ 書き " + ms(tBack, tEnd) : ""));
    };
    var toGas = function (reason) {
      setBusy(false);
      appendLog(els.traceLog, "is-info", "[画面の中 → GAS の道] " + item.name, String(reason || ""));
      fallbackFn();
    };
    setBusy(true, item.name + " を実行中…");
    var timer = setTimeout(function () {
      if (done) return;
      done = true;
      try { w.terminate(); } catch (e) {}
      setBusy(false);
      recordExecution(false, label, "20 秒で終わらないので止めました（何も書いていません）", performance.now() - t0, 0, false, true);
      if (els.quickNote) els.quickNote.textContent = "⚠ " + item.name + " を止めました（何も書いていません）";
    }, 20000);
    w.onerror = function (ev) {
      if (done) return;
      done = true;
      clearTimeout(timer);
      try { w.terminate(); } catch (e) {}
      if (ev && ev.preventDefault) ev.preventDefault();
      toGas("Worker のエラー: " + ((ev && ev.message) || ""));
    };
    w.onmessage = function (ev) {
      if (done) return;
      done = true;
      clearTimeout(timer);
      try { w.terminate(); } catch (e) {}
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
      if (!reqs.length) {
        traceTimes(out, 0);
        setBusy(false);
        report([out.text, head, "書いた所はありません（画面の中で実行）"], performance.now() - t0);
        return;
      }
      var undoItem = {
        sheet: sheetName,
        what: "マイマクロ「" + item.name + "」",
        requests: out.undo || [],
        restoreSnapshot: function () {
          invalidateSnapshotsAfterMacro(names);
          prefetchSheetSnapshot(state.curSheet || sheetName);
        }
      };
      var canInlinePre = !partialRange && names.length === 1 && names[0] === sheetName;
      var qShInline = "'" + String(sheetName).replace(/'/g, "''") + "'";
      var fldsInline = macroPreFields || comboMacroRunnerCore().FIELDS;
      var url = "https://sheets.googleapis.com/v4/spreadsheets/" + encodeURIComponent(state.target.id) + ":batchUpdate" +
        (canInlinePre ? ("?fields=" + encodeURIComponent("replies,updatedSpreadsheet(" + fldsInline + ")")) : "");
      var postBody = canInlinePre
        ? { requests: reqs, includeSpreadsheetInResponse: true, responseRanges: [qShInline], responseIncludeGridData: true }
        : { requests: reqs };
      fetch(url, {
        method: "POST",
        headers: { "Authorization": "Bearer " + state.oauthToken, "Content-Type": "application/json" },
        body: JSON.stringify(postBody)
      }).then(function (res) {
        if (!res.ok) { toGas("書き込みが通りませんでした（HTTP " + res.status + "・何も書いていません）"); return null; }
        return res.json().catch(function () { return {}; });
      }).then(function (respJson) {
        if (!respJson) return;
        var wallMs = performance.now() - t0;
        traceTimes(out, performance.now());
        dropMacroPre();
        var updatedSs = (canInlinePre && respJson && respJson.updatedSpreadsheet && Array.isArray(respJson.updatedSpreadsheet.sheets))
          ? respJson.updatedSpreadsheet : null;
        if (updatedSs) {
          var focusedNow = true;
          try { focusedNow = !(typeof document !== "undefined" && document.hidden); } catch (eF2) {}
          macroPre = { key: macroPreKey(sheetName), at: Date.now(), gen: macroPreGen, json: updatedSs, pending: false, waits: [], blind: !focusedNow };
        }
        setBusy(false);
        state.directUndoStack.push(undoItem);
        names.forEach(function (nm) {
          var s = out.sheets[nm];
          if (s && state.sheetDimsMap) state.sheetDimsMap[nm] = { rows: s.lastRow, cols: s.lastCol };
        });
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
      }, function () {
        setBusy(false);
        state.directUndoStack.push(undoItem);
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

