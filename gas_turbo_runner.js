#!/usr/bin/env node
// gas_turbo_runner.js - GASターボ・エンジン Node.js 実行アダプタ
// Python 側（GASマネージャー）から stdin で job JSON を受け取り、
// 純JS正本コア（gas_turbo_core.js）上で実行して stdout へ結果 JSON を返す。
// 任意プラグイン（HyperFormula）がユーザー環境に別途導入されていれば、
// コア内蔵の定番関数で未対応の高度数式を自動で委譲する（MIT 本体へは同梱しない）。
"use strict";

const { createCore } = require("./gas_turbo_core.js");

function tryLoadOptionalHyperFormula() {
  if (process.env.GAS_TURBO_NO_HF === "1") return null;
  try {
    const mod = require("hyperformula");
    return (mod && mod.HyperFormula) ? mod.HyperFormula : mod;
  } catch (e) {
    return null;
  }
}

function createOptionalFormulaEval(HF) {
  if (!HF || typeof HF.buildFromSheets !== "function") return null;
  return function evalWithHyperFormula(req) {
    try {
      const sheets = (req && req.sheets) || {};
      if (!Object.keys(sheets).length) return { ok: false };
      const hf = HF.buildFromSheets(sheets, {
        licenseKey: "gpl-v3",
        useArrayArithmetic: false
      });
      try {
        const sid = hf.getSheetId(req.sheet);
        if (sid === undefined) return { ok: false };
        const val = hf.getCellValue({ sheet: sid, row: req.row, col: req.col });
        if (val && typeof val === "object" && typeof val.value === "string") {
          // HyperFormula が未対応関数（#NAME?）や解析不能（#ERROR!）を返した場合は実機 GAS へフォールバックする
          if (val.type === "NAME" || val.type === "ERROR" || val.type === "LIC" || val.value === "#NAME?" || val.value === "#ERROR!" || val.value === "#LIC!") {
            return { ok: false };
          }
          return { ok: true, value: val.value };
        }
        if (val === null || val === undefined) return { ok: true, value: "" };
        if (typeof val === "number" || typeof val === "string" || typeof val === "boolean") {
          return { ok: true, value: val };
        }
        return { ok: false };
      } finally {
        if (typeof hf.destroy === "function") hf.destroy();
      }
    } catch (e) {
      return { ok: false };
    }
  };
}

if (require.main === module) {
  if (process.argv.includes("--fields")) {
    process.stdout.write(createCore().FIELDS);
    process.exit(0);
  }
  if (process.argv.includes("--has-hf")) {
    process.stdout.write(tryLoadOptionalHyperFormula() ? "1" : "0");
    process.exit(0);
  }

  const core = createCore();
  const extEval = createOptionalFormulaEval(tryLoadOptionalHyperFormula());
  const runOneJob = function (raw) {
    try {
      const job = JSON.parse(raw);
      const io = {
        http: function () {
          throw new Error("この道では今のシートしか読まない");
        }
      };
      if (extEval) io.evalFormula = extEval;
      return core.run(job, io);
    } catch (e) {
      const msg = (e && e.message) ? String(e.message) : String(e);
      return {
        kind: "fallback",
        code: "RUNNER_ERROR",
        detail: msg.slice(0, 120),
        reason: "走り手の失敗: " + msg
      };
    }
  };

  if (process.argv.includes("--worker")) {
    const readline = require("readline");
    const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
    rl.on("line", function (line) {
      if (!line || !line.trim()) return;
      const out = runOneJob(line);
      process.stdout.write(JSON.stringify(out) + "\n");
    });
  } else {
    const chunks = [];
    process.stdin.on("data", function (c) {
      chunks.push(c);
    });
    process.stdin.on("end", function () {
      const raw = Buffer.concat(chunks).toString("utf8");
      const out = runOneJob(raw);
      process.stdout.write(JSON.stringify(out));
    });
  }
} else {
  module.exports = {
    createOptionalFormulaEval: createOptionalFormulaEval,
    tryLoadOptionalHyperFormula: tryLoadOptionalHyperFormula
  };
}
