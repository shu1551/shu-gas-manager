/**
 * GASコンボ 操作窓（ウェブアプリ /exec）
 * Chrome 拡張のサイドパネル（ws_browser_ext）が開く窓。本体・棚は大元ライブラリ {lib_symbol}、棚当ては画面の中（ComboSidebar に埋め込み）。
 * 12/4 に Workspace アドオン（シート右端のカード・テストデプロイ）をやめ、この窓だけにした。作る・入れ直すのは py gas.py combo window。
 */
var COMBO_ADDON_TARGET_PROP = 'ADDON_TARGET';
var COMBO_ADDON_KIND_PROP = 'ADDON_TARGET_KIND';

// 窓の番地（正式なデプロイの /exec）。py gas.py combo window が書き込む
var COMBO_ADDON_WINDOW_BASE = '{webapp_url}';
function comboAddonWindowUrl_(id, kind) {
  var base = COMBO_ADDON_WINDOW_BASE;
  if (!base || base.indexOf('{') === 0) { try { base = ScriptApp.getService().getUrl() || ''; } catch (e) {} }
  var q = 'id=' + encodeURIComponent(id || '');
  if (kind) q += '&kind=' + encodeURIComponent(kind);
  return base + (base.indexOf('?') >= 0 ? '&' : '?') + q;
}

function doGet(e) {
  var id = e && e.parameter && e.parameter.id;
  var kind = e && e.parameter && e.parameter.kind;
  try {
    var up = PropertiesService.getUserProperties();
    if (id) up.setProperty(COMBO_ADDON_TARGET_PROP, id);
    else id = up.getProperty(COMBO_ADDON_TARGET_PROP) || '';
    if (kind) up.setProperty(COMBO_ADDON_KIND_PROP, kind);
    else kind = up.getProperty(COMBO_ADDON_KIND_PROP) || 'sheet';
  } catch (err) {}
  // 別窓も Chrome のサイドパネルも等倍（z=1）で同じ見た目にする
  var z = Number((e && e.parameter && e.parameter.z) || 1) || 1;
  var out = {lib_symbol}.createComboSidebarHtml();
  // 初期化の答えを窓の中に入れて返す（開いた後にもう一度サーバーへ聞きに行く往復を省く）。失敗したら入れず、画面が自分で聞きに行く
  if (id) {
    var initWhy = '';
    try {
      var initRes = {lib_symbol}.comboInit(comboAddonReq_({
        targetId: id, kind: kind || '', sheet: '', assumeActive: true, lite: kind !== 'doc',
        includeQuick: true, wantCodes: true, includeLearned: true, clientStamp: ''
      }));
      if (!initRes || !initRes.ok) initWhy = String((initRes && initRes.error) || '答えが空');
      if (initRes && initRes.ok) {
        var initJson = JSON.stringify(initRes).replace(/</g, '\\u003c').split(String.fromCharCode(0x2028)).join('\\u2028').split(String.fromCharCode(0x2029)).join('\\u2029');
        var html = out.getContent();
        var at = html.indexOf('<head>');
        if (at >= 0) {
          html = html.slice(0, at + 6) + '<script>window.__comboInitData=' + initJson + ';<' + '/script>' + html.slice(at + 6);
          out = HtmlService.createHtmlOutput(html);
        } else initWhy = 'head が無い';
      }
    } catch (eInit) { initWhy = String((eInit && eInit.message) || eInit); }
    // 入れられなかった理由を画面の経過に出す（画面は自分で聞きに行く）
    if (initWhy) out.append('<script>window.__comboInitWhy=' + JSON.stringify(initWhy.slice(0, 200)).replace(/</g, '\\u003c') + ';<' + '/script>');
  }
  if (z !== 1) out.append('<style>html{zoom:' + z + '}</style>');
  // 拡張機能を使えない環境向け：操作窓に「右寄せ・縦長」で開き直すボタンを追加する
  if (!(e && e.parameter && String(e.parameter.z || '') === '1')) {
    var popUrl = comboAddonWindowUrl_(id || '', kind || '');
    out.append(
      '<script>(function(){' +
      'var url=' + JSON.stringify(popUrl) + ';' +
      'function openRight(){' +
      'var sw=(screen&&screen.availWidth)||1280,sh=(screen&&screen.availHeight)||800;' +
      'var sl=(screen&&screen.availLeft)||0,st=(screen&&screen.availTop)||0;' +
      'var w=Math.min(540,Math.max(460,Math.round(sw*0.42)));' +
      'var h=Math.max(600,sh);' +
      'var l=sl+Math.max(0,sw-w),t=st;' +
      'window.open(url,"gas_combo_right_"+Date.now(),"popup=yes,width="+w+",height="+h+",left="+l+",top="+t+",resizable=yes,scrollbars=yes");' +
      'try{window.top.close();}catch(e1){}try{window.close();}catch(e2){}' +
      '}' +
      'function mount(){' +
      'var bar=document.querySelector(".target-bar");if(!bar||document.getElementById("btnDockRight"))return;' +
      'var b=document.createElement("button");b.id="btnDockRight";b.type="button";b.className="btn";' +
      'b.textContent="右縦長";b.title="右寄せ・縦長の別窓で開き直す";b.onclick=openRight;' +
      'bar.appendChild(b);' +
      '}' +
      'if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",mount);else mount();' +
      '})();<' + '/script>'
    );
  }
  // Chrome 拡張のサイドパネルの中に入れられるようにする
  return out.setTitle('GASコンボ').setXFrameOptionsMode(HtmlService.XFrameOptionsMode.ALLOWALL);
}

// 操作窓から呼ばれる入口。相手のシートは、窓を開いたときに覚えた物
function comboAddonReq_(req) {
  req = req || {};
  try {
    var up = PropertiesService.getUserProperties();
    if (!req.targetId) {
      var id = up.getProperty(COMBO_ADDON_TARGET_PROP);
      if (id) req.targetId = id;
    }
    if (!req.kind) {
      var k = up.getProperty(COMBO_ADDON_KIND_PROP);
      if (k) req.kind = k;
    }
  } catch (e) {}
  return req;
}
function comboInit(req) { return {lib_symbol}.comboInit(comboAddonReq_(req)); }
function comboLook(req) { return {lib_symbol}.comboLook(comboAddonReq_(req)); }
function comboRunAsk(req) { return {lib_symbol}.comboRunAsk(comboAddonReq_(req)); }
function comboRunOps(req) { return {lib_symbol}.comboRunOps(comboAddonReq_(req)); }
function comboFind(req) { return {lib_symbol}.comboFind(comboAddonReq_(req)); }
function comboUndo(req) { return {lib_symbol}.comboUndo(comboAddonReq_(req)); }
function comboPollSelection(req) { return {lib_symbol}.comboPollSelection(comboAddonReq_(req)); }
function comboGetConfig() { return {lib_symbol}.comboGetConfig(); }
function comboGetLearned(req) { return {lib_symbol}.comboGetLearned(req); }
function comboLearn(req) { return {lib_symbol}.comboLearn(req); }
function comboSaveConfig(cfg) { return {lib_symbol}.comboSaveConfig(cfg); }
function comboQuickList(req) { return {lib_symbol}.comboQuickList(comboAddonReq_(req)); }
function comboQuickRun(req) { return {lib_symbol}.comboQuickRun(comboAddonReq_(req)); }
function comboQuickMake(req) { return {lib_symbol}.comboQuickMake(comboAddonReq_(req)); }
function comboQuickGetFn(req) { return {lib_symbol}.comboQuickGetFn(req); }
function comboQuickSaveFn(req) { return {lib_symbol}.comboQuickSaveFn(req); }
function comboQuickAddFn(req) { return {lib_symbol}.comboQuickAddFn(req); }
function comboQuickDeleteFn(req) { return {lib_symbol}.comboQuickDeleteFn(req); }
function comboQuickSaveOrder(req) { return {lib_symbol}.comboQuickSaveOrder(comboAddonReq_(req)); }
function comboQuickSavePins(req) { return {lib_symbol}.comboQuickSavePins(req); }
function comboQuickSaveSteps(req) { return {lib_symbol}.comboQuickSaveSteps(comboAddonReq_(req)); }
function comboQuickAiSave(req) { return {lib_symbol}.comboQuickAiSave(comboAddonReq_(req)); }
function comboCall(name, req) { return {lib_symbol}.comboCall(name, comboAddonReq_(req)); }

// ローカル操作窓からの軽量 POST 呼び出し（run_function の一時コード注入を使わず 1〜2 秒で応答する）
function doPost(e) {
  var out = { rpcOk: false, error: '不正な呼び出しです' };
  try {
    var raw = (e && e.postData && e.postData.contents) ? String(e.postData.contents) : '{}';
    var body = JSON.parse(raw);
    var fn = String((body && body.fnName) || '');
    var arg = body ? body.arg : undefined;
    var map = {
      comboInit: comboInit,
      comboLook: comboLook,
      comboRunAsk: comboRunAsk,
      comboRunOps: comboRunOps,
      comboFind: comboFind,
      comboUndo: comboUndo,
      comboGetConfig: comboGetConfig,
      comboGetLearned: comboGetLearned,
      comboLearn: comboLearn,
      comboSaveConfig: comboSaveConfig,
      comboQuickList: comboQuickList,
      comboQuickRun: comboQuickRun,
      comboQuickMake: comboQuickMake,
      comboQuickGetFn: comboQuickGetFn,
      comboQuickSaveFn: comboQuickSaveFn,
      comboQuickAddFn: comboQuickAddFn,
      comboQuickDeleteFn: comboQuickDeleteFn,
      comboQuickSaveOrder: comboQuickSaveOrder,
      comboQuickSavePins: comboQuickSavePins,
      comboQuickSaveSteps: comboQuickSaveSteps,
      comboQuickAiSave: comboQuickAiSave
    };
    if (!map[fn]) {
      out = { rpcOk: false, error: '未対応の関数: ' + fn };
    } else {
      var res = (arg === undefined || arg === null) ? map[fn]() : map[fn](arg);
      out = { rpcOk: true, result: res };
    }
  } catch (err) {
    out = { rpcOk: false, error: String((err && err.message) || err) };
  }
  return ContentService.createTextOutput(JSON.stringify(out)).setMimeType(ContentService.MimeType.JSON);
}
