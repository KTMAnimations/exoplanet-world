import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

const require = createRequire(import.meta.url);
function component(file, dependencies = {}) {
  const exports = {};
  const code = ts.transpileModule(readFileSync(new URL(file, import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  vm.runInNewContext(code, {
    exports,
    require: name => name === "./roman.module.css" ? { default: {} } : dependencies[name] ?? require(name),
  });
  return exports;
}

const shared = component("shared.tsx", { "@/lib/roman-client": {}, "@/lib/api-response": {} });
const { LensDiagnostics } = component("diagnostics.tsx", { "./shared": shared });
function display(binary) {
  return renderToStaticMarkup(createElement(LensDiagnostics, {
    result: { signal: { binary_lens: binary }, time_system: "BJD_TDB", diagnostics: {} },
  }));
}
const best = { configuration: "wide", q: 0.00013, s: 1.37, delta_bic_vs_parallax: 19.3 };
const check = {
  status: "unconstrained",
  reasons: ["Strong residuals remain."],
  trials: { half: { q: 0.000065, status: "evaluated", delta_chi2: -2 } },
  largest_residual: { band: "F146", score: -9.1, points: 5, start: 2461710.4, end: 2461710.45 },
  strongest_point: { band: "F087", epoch: 2461710.42, delta_chi2: 182, remaining_delta_bic: -103 },
};

test("Roman reports the numerical binary solution as a trial when checks fail", () => {
  const html = display({ status: "fitted", best, mass_ratio_check: check,
    alternatives: [{ configuration: "close", s: 0.74, q: 0.00025, delta_chi2_from_best: 3.91 }] });
  for (const value of ["Trial mass ratio q", "0.00013", "Strong residuals remain.", "ΔBIC vs parallax",
    "19.3", "0.000065", "0.00025", "3.91", "Largest residual window", "BJD_TDB", "-9.1", "2461710.42", "-103"]) {
    assert.ok(html.includes(value), value);
  }
  assert.doesNotMatch(html, /Local mass ratio q/);
});

test("Roman keeps the limits of a local fit visible", () => {
  const html = display({ status: "fitted", best, mass_ratio_check: { ...check, reasons: [], status: "local_fit" } });
  assert.match(html, /Local mass ratio q/);
  assert.match(html, /Other mass ratios may still fit/);
  assert.doesNotMatch(html, /Trial mass ratio q/);
});

test("Roman handles archived fits and missing binary solutions separately", () => {
  assert.match(display({ status: "fitted", best }), /Run a detailed fit to check/);
  assert.doesNotMatch(display({ status: "not_run" }), /mass ratio q|Binary solutions and residuals/);
  const html = display({ status: "unavailable", reason: "Solver unavailable." });
  assert.match(html, /Solver unavailable/);
  assert.doesNotMatch(html, /mass ratio q|Binary solutions and residuals/);
});
