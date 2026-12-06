// 足の手 script（11/27・Excel マネージャーの「VBA を書いて run-macro で動かす」の写し）:
// 棚にも api にも無い手（込み入った並べ替え・まとめて作る・行ごとの計算 等）を、AI が書いた Apps Script の本文で撃つ。
// ws_do の中を通す＝撃つ前に触るシートを丸ごと控え、失敗したらその場で戻し、台帳に載り、ws_undo で戻せる。
// 渡すのは ss（このスプレッドシート）と sheet（sheet 引数のシート）だけ。ほかのファイル・メール・外への通信に届く語は断る（戻せないため）。
var SCRIPT_DENY_ = /\b(DriveApp|DocumentApp|GmailApp|MailApp|UrlFetchApp|PropertiesService|CacheService|ScriptApp|CalendarApp|FormApp|SlidesApp|LockService|ContentService|HtmlService|Session|Sheets|eval|Function|setTimeout|globalThis|constructor|__proto__|Reflect|Proxy|import|require|XmlService|Jdbc|Maps|LanguageApp|CardService|AdminDirectory|BigQuery)\b|SpreadsheetApp\s*\.\s*(open|create)\w*|\.\s*(addEditor|addViewer|removeEditor|removeViewer|setSharing|makeCopy)\s*\(/;
var SCRIPT_DELETE_ = /\.\s*(delete\w*|clear\w*|remove\w*)\s*\(/;
// ss・sheet と、そこから取った物（範囲・シートなど）の手で、外に届く・戻せない物（12/3）
var SCRIPT_DENY_CALL_ = /^(addEditor|addEditors|addViewer|addViewers|removeEditor|removeViewer|setSharing|copy|makeCopy|rename|setOwner|addMenu|setSpreadsheetTimeZone|setSpreadsheetLocale|setRecalculationInterval|setIterativeCalculationEnabled)$/;
var SCRIPT_READ_CALL_ = /^(get|is|has|can|find|create(TextFinder|Developer)|toString|valueOf)/;
// 本文のかぎかっこ・コメントを抜く（セルに書く文字の「Session」などで断らない）
function scriptStripLits_(code) {
  return String(code)
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/\/\/[^\n]*/g, ' ')
    .replace(/(['"`])(?:\\[\s\S]|(?!\1)[^\\])*\1/g, '""');
}
// ss・sheet を包んで渡す。角かっこで呼んでも包みを通るので、消す手は ok、外に届く手は断り、控えに無いシートを書き換える手は止める
function scriptWrap_(ctx, allowSheets, created) {
  var real = typeof WeakMap === 'function' ? new WeakMap() : null;
  var unwrap = function (v) { return (v && real && (typeof v === 'object' || typeof v === 'function') && real.has(v)) ? real.get(v) : v; };
  var sheetNameOf = function (t) {
    try {
      if (typeof t.getSheet === 'function') return t.getSheet().getName();
      if (typeof t.getSheetId === 'function' && typeof t.getName === 'function') return t.getName();
    } catch (e) { }
    return null;
  };
  var wrap = function (o) {
    if (o === null || o === undefined || typeof o !== 'object') return o;
    if (o instanceof Date) return o;
    if (Array.isArray(o)) {
      if (o.length && o[0] && typeof o[0] === 'object' && !Array.isArray(o[0]) && !(o[0] instanceof Date)) return o.map(wrap);
      return o;
    }
    if (typeof Proxy !== 'function') return o;
    var px = new Proxy(o, {
      get: function (t, prop) {
        var v = t[prop];
        if (typeof prop !== 'string' || typeof v !== 'function') return v;
        return function () {
          if (SCRIPT_DENY_CALL_.test(prop)) throw new ArgError('棚「script」: 「' + prop + '」は使えません（このスプレッドシートの外に届くか、ws_undo で戻せないため）');
          if (/^(delete|clear|remove)/.test(prop)) guardDelete_(ctx, 'script の本文に消す手「' + prop + '」があります', false);
          if (!SCRIPT_READ_CALL_.test(prop)) {
            var nm = sheetNameOf(t);
            if (nm && allowSheets.indexOf(nm) < 0 && created.indexOf(nm) < 0 && !(ctx.ss && ctx._scriptBefore && ctx._scriptBefore.indexOf(nm) < 0))
              throw new ArgError('棚「script」: シート「' + nm + '」は控えに入っていません（書き換えると ws_undo で戻せません）。sheets に「' + nm + '」を並べて撃ち直してください');
          }
          var args = Array.prototype.slice.call(arguments).map(unwrap);
          return wrap(v.apply(t, args));
        };
      }
    });
    if (real) real.set(px, o);
    return px;
  };
  return wrap;
}

// 棚: script
// 題: Apps Script の本文を控えつきで撃つ
// 分類: 範囲
// 語: スクリプトで|Apps Scriptで|GASで書いて|コードで直して
// 違い: 棚・api で足りる手は棚を使う。script は棚にも api にも無い手だけ。本文は function の中身（ss と sheet が使える・return した値は返事に出る）。消す・クリアする手を含むなら ok が要る
// 引数: code*=文字, sheets=配列, why=文字, dry_run=真偽, commit_token=文字, partial_range=文字
// 例: 「B 列の名前の前後の空白を全部取って（棚に無い書き方で）」 → {"shelf":"script","code":"var r=sheet.getRange('B3:B15');r.setValues(r.getValues().map(function(x){return [String(x[0]).trim()];}));return r.getA1Notation();","why":"B 列の前後の空白を取る"}
// 危ない: 消す
// 触る: 値 書式 幅 シート構成 固定 隠し グループ 保護 名前 タブ色 グラフ フィルタ
// 控え: 今
SHELF['script'] = function (ctx, op) {
  need_(op, ['code']);
  var code = String(op.code), ss = ctx.ss;
  var bare = scriptStripLits_(code);
  var deny = SCRIPT_DENY_.exec(bare);
  if (deny) throw new ArgError('棚「script」: 「' + deny[0] + '」は使えません（このスプレッドシートの外に届く手は ws_undo で戻せないため）。ss と sheet だけで書いてください');
  var del = SCRIPT_DELETE_.exec(bare);
  if (del) guardDelete_(ctx, 'script の本文に消す手「' + del[1] + '」があります', false);
  var fn;
  try { fn = new Function('ss', 'sheet', '"use strict";\n' + code); }
  catch (eSyn) { throw new ArgError('棚「script」: 本文が JavaScript として読めません（何も変わっていません）: ' + String(eSyn.message || eSyn).slice(0, 200)); }
  var sh = sheetOf_(ss, op.sheet || ((op.sheets || [])[0]) || '', ctx.sheetName);
  var before = ss.getSheets().map(function (s) { return s.getName(); });
  ctx.curSheet = sh.getName();
  ctx._scriptBefore = before;
  var allowSheets = DYNAMIC['script'].sheets(ctx, op);
  var wrap = scriptWrap_(ctx, allowSheets, ctx.createdSheets);
  // 動かしている間は関数の constructor を外す（(function(){}).constructor で Function に届く抜け道を塞ぐ）
  var ctorHolders = [Function.prototype];
  try { ctorHolders.push(Object.getPrototypeOf(function* () { })); } catch (eG) { }
  try { ctorHolders.push(Object.getPrototypeOf(eval('(async function () {})'))); } catch (eA) { }
  var saved = ctorHolders.map(function (p) { return Object.getOwnPropertyDescriptor(p, 'constructor'); });
  var ret;
  try {
    ctorHolders.forEach(function (p) { try { Object.defineProperty(p, 'constructor', { value: undefined, configurable: true, writable: false }); } catch (eD) { } });
    ret = fn(wrap(ss), wrap(sh));   // 実行時の失敗は、そのまま runDo_ の catch に落ちて控えから戻る
  } finally {
    ctorHolders.forEach(function (p, i) { try { if (saved[i]) Object.defineProperty(p, 'constructor', saved[i]); } catch (eR) { } });
  }
  SpreadsheetApp.flush();
  ss.getSheets().forEach(function (s) { if (before.indexOf(s.getName()) < 0) ctx.createdSheets.push(s.getName()); });   // 増えたシートは、失敗・undo で消す
  var retStr = '';
  if (ret !== undefined && ret !== null) { try { retStr = JSON.stringify(ret); } catch (eJ) { retStr = String(ret); } }
  chg_(ctx, sh, '', 'script を撃った' + (op.why ? '：' + op.why : ''));
  if (retStr) ctx.notes.push('script の返り値: ' + retStr.slice(0, 300));
};

DYNAMIC['script'] = {
  // 控えるシート: sheets に書いた物と sheet。書いていなければ今のシート（ほかのシートを触る本文なら sheets に並べる）
  sheets: function (ctx, op) {
    var names = [];
    var add = function (n) { if (n && names.indexOf(n) < 0) names.push(n); };
    (Array.isArray(op.sheets) ? op.sheets : (op.sheets ? [op.sheets] : [])).forEach(add);
    add(op.sheet || (names.length ? '' : (ctx.sheetName || ctx.ss.getSheets()[0].getName())));
    return names;
  },
  touch: function () { return ['値', '書式', '幅', 'シート構成', '固定', '隠し', 'グループ', '保護', '名前', 'タブ色', 'グラフ', 'フィルタ']; }
};
