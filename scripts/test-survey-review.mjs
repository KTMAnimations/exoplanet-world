import * as reviewUrlLib from "../src/lib/review-url.ts";
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
import * as discoveryLib from "../src/lib/discovery.ts";
import * as secondLookLib from "../src/lib/second-look.ts";
import * as consensusLib from "../src/lib/consensus.ts";
import * as curveLib from "../src/lib/review-curve.ts";

const require = createRequire(import.meta.url);
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load(calls = []) {
  const exports = {};
  const classes = new Proxy({}, { get: (_, name) => String(name) });
  const mocks = {
    react: React, "react/jsx-runtime": require("react/jsx-runtime"), "lucide-react": require("lucide-react"),
    "next/link": { __esModule: true, default: ({ href, children, ...props }) => React.createElement("a", { href, ...props }, children) },
    "@/lib/discovery-client": { discoveryApi: async (path, method = "GET", data) => { calls.push({ path, method, data }); return path === "investigations" ? { id: "inv-1" } : {}; }, discoveryErrorText: String },
    "@/lib/discovery": discoveryLib, "@/lib/second-look": secondLookLib, "@/lib/review-curve": curveLib, "@/lib/review-url": reviewUrlLib, "@/lib/consensus": consensusLib, "@/lib/investigations": {},
    "./field-guide": { FieldGuide: () => null, FieldGuideButton: () => null, useFieldGuide: () => [false, () => {}] },
    "./second-look-review": { CurvePlots: () => React.createElement("div", null, "panels"), CatalogLine: () => React.createElement("p", null, "catalogued") },
    "./discovery.module.css": { __esModule: true, default: classes }, "./second-look.module.css": { __esModule: true, default: classes },
  };
  const source = ts.transpileModule(readFileSync(new URL("../src/components/survey-review.tsx", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? require(name), URLSearchParams, Date, Number, String, Math, Object, Map, console });
  return exports;
}

const entry = { tic: "123", sector: 40, job_id: "job-1", state: "complete", signals: [], message: "", completed_at: 1 };
const signal = (changes = {}) => ({ tic: "123", rank: 1, period_days: 3.25, depth_ppm: 1200, transits: 8, status: "review", flux_status: "pass", reason: "", ...changes });
const row = changes => ({ entry, signal: signal(changes) });

test("survey rows read like the other review lists", () => {
  const { SurveyTable } = load();
  const html = renderToStaticMarkup(React.createElement(SurveyTable, { rows: [row(), row({ rank: 2, review: { disposition: "rejected", notes: "", reason: "eclipsing-binary" } })], busy: null, onStart() {}, onDecide() {} }));
  assert.match(html, /<th>Signal<\/th><th>Period<\/th><th>Depth<\/th><th>Notes<\/th>/);
  assert.match(html, /<button class="name">TIC 123<\/button><small>Signal 1 · sector 40 · 8 transits<\/small>/);
  assert.match(html, /3\.2500 d/);
  assert.match(html, /1,200 ppm/);
  assert.match(html, / Review<\/button><a href="\/discover\/job-1\?signal=1/, "Rows open the review; decisions are made beside the evidence");
  assert.doesNotMatch(html, /Dismiss TIC/);
  assert.match(html, /Dismissed: Eclipsing binary<\/span><button class="text-button"[^>]*>.*Undo/);
  assert.match(html, /href="\/discover\/job-1\?signal=1&amp;period=3\.25">Details/);
});

test("decisions save this account's disposition, reason and notes", async () => {
  const calls = [];
  const { decideSurvey } = load(calls);
  const dismissed = await decideSurvey(row({ review: { disposition: "unreviewed", notes: "Keep my note" } }), "dismiss", "systematics");
  assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1))), { path: "jobs/job-1", method: "POST", data: { action: "save", tic: "123", rank: 1, disposition: "rejected", notes: "Keep my note", reason: "systematics" } });
  assert.equal(dismissed.signal.review.reason, "systematics");
  const investigated = await decideSurvey(row({ rank: 2 }), "investigate");
  assert.deepEqual(JSON.parse(JSON.stringify(calls.slice(-2).map(call => [call.path, call.data.disposition ?? call.data.job_id]))), [["investigations", "job-1"], ["jobs/job-1", "follow-up"]]);
  assert.equal(investigated.investigation, "inv-1");
  const reset = await decideSurvey(investigated, "reset");
  assert.equal(calls.at(-1).data.disposition, "unreviewed");
  assert.equal(reset.investigation, undefined);
});

test("the survey review shows the same panels, flags and keys as Second look", () => {
  const { SurveySignalReview } = load();
  const base = { busy: false, dismissing: false, first: true, onDecide() {}, onDismissing() {}, onStep() {} };
  const loading = renderToStaticMarkup(React.createElement(SurveySignalReview, { ...base, row: row(), curve: { state: "building" } }));
  assert.match(loading, /TIC 123 · signal 1/);
  assert.match(loading, /Survey: 3\.2500 d · 1,200 ppm · 8 transits · sector 40/);
  assert.match(loading, /Loading TESS light curve/);
  assert.match(loading, /Keep<kbd>K<\/kbd>/);
  assert.doesNotMatch(loading, /Investigate<kbd>/);
  assert.match(loading, /Dismiss<kbd>D<\/kbd>/);
  assert.doesNotMatch(loading, /flags against a planet/i, "Nothing is cleared before the curve is measured");
  const measured = { depth_ppm: 1200, depth_error_ppm: 40, snr: 30, odd_even_sigma: .5, secondary_sigma: 12, transits: 8, red_noise: 1 };
  const ready = renderToStaticMarkup(React.createElement(SurveySignalReview, { ...base, row: row(), curve: { state: "ready", measured, events: [] } }));
  assert.match(ready, /<strong>Against a planet<\/strong> · Dip at phase 0\.5 \(12σ\)/);
  assert.match(ready, />panels</);
  assert.match(ready, />catalogued</, "Catalogued variables show as on Second look");
  const menu = renderToStaticMarkup(React.createElement(SurveySignalReview, { ...base, dismissing: true, row: row(), curve: null }));
  assert.match(menu, /Eclipsing binary<kbd>1<\/kbd>.*Nearby source<kbd>2<\/kbd>.*Systematics<kbd>3<\/kbd>.*Variability<kbd>4<\/kbd>.*Other<kbd>5<\/kbd>/s);
});
