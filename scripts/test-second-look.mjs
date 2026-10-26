import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
import { secondLookDepth, secondLookValidation } from "../src/lib/second-look.ts";

const require = createRequire(import.meta.url);
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function view() {
  const exports = {};
  const classes = new Proxy({}, { get: (_, name) => String(name) });
  const mocks = {
    react: React, "react/jsx-runtime": require("react/jsx-runtime"), "lucide-react": require("lucide-react"),
    "next/link": { __esModule: true, default: ({ href, children, ...props }) => React.createElement("a", { href, ...props }, children) },
    "@/lib/discovery-client": { discoveryApi: async () => { throw new Error("no network in tests"); }, discoveryErrorText: String },
    "@/lib/second-look": { secondLookDepth, secondLookValidation, secondLookReasons: { "eclipsing-binary": "Eclipsing binary", systematics: "Instrument systematics", other: "Other" } },
    "./discovery.module.css": { __esModule: true, default: classes }, "./second-look.module.css": { __esModule: true, default: classes },
  };
  const source = ts.transpileModule(readFileSync(new URL("../src/components/second-look.tsx", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? require(name), URLSearchParams, Date, Number, String, Math, Object, Map, console });
  return exports.SecondLookView;
}

const rules = [
  { id: "ghost", kind: "hide", label: "Signal strongest outside the star", description: "Halo." },
  { id: "secondary", kind: "flag", label: "Secondary eclipse", description: "Secondary." },
  { id: "toi-host", kind: "rescue", label: "Star already has a TOI", description: "TOI." },
];
const status = {
  state: "ready", loaded_at: 1_800_000_000, sources: [{ run: "tess2018206190142-s0001-s0096", url: "https://archive.stsci.edu/tce.csv", sha256: "a", bytes: 1 }],
  counts: { tces: 20207, toi_matched: 1951, rejected: 18256, hidden: 8030, categories: [327, 1247, 8652, 8030], tags: { secondary: 6188, "toi-host": 450 } },
  validation: { 0: { planets: 215, planets_hidden: 4, false_positives: 81, false_positives_hidden: 26, planet_categories: [148, 4, 59, 4] },
    1: { planets: 181, planets_hidden: 1, false_positives: 101, false_positives_hidden: 27, planet_categories: [112, 4, 64, 1] } },
  rules, dismiss_reasons: ["eclipsing-binary", "systematics", "other"], reviewed: { investigate: 2, dismiss: 5 },
};
const signal = (id, changes = {}) => ({ id, run: "r", tceid: `0000${id}-01`, tic: id, planet: 1, period_days: 3.25, epoch_btjd: 1400.5,
  duration_hours: 2.5, depth_ppm: 1200, mes: 25, transits: 8, radius_earth: 2.3, status: "rejected", category: 0, hidden: false,
  tags: [], links: { exofop: `https://exofop.ipac.caltech.edu/tess/target.php?id=${id}` }, decision: null, ...changes });
const props = (changes = {}) => ({ status, items: [], hasMore: false, page: 1, review: "open", tag: "", hidden: false, error: "", busy: null, open: null,
  onRefresh() {}, onRetry() {}, onReview() {}, onTag() {}, onHidden() {}, onPage() {}, onInspect() {}, onDecide() {}, ...changes });

test("validation sums both halves and reports planet loss with every count", () => {
  assert.deepEqual(secondLookValidation(status), { planets: 396, planetsHidden: 5, falsePositives: 182, falsePositivesHidden: 53, planetsClean: 260 });
  assert.equal(secondLookValidation({ validation: {} }), null);
  assert.equal(secondLookDepth(1234.4), "1,234 ppm");
  assert.equal(secondLookDepth(24466), "2.45%");
  assert.equal(secondLookDepth(null), "—");
});

test("the queue shows counts, honest validation, tags and review decisions", () => {
  const SecondLookView = view();
  const html = renderToStaticMarkup(React.createElement(SecondLookView, props({ items: [
    signal("101"), signal("102", { tags: ["secondary", "toi-host"], category: 2 }),
    signal("103", { decision: { decision: "investigate", reason: null, notes: "", investigation_id: "inv-1", updated_at: 1 } }),
    signal("104", { decision: { decision: "dismiss", reason: "systematics", notes: "", investigation_id: null, updated_at: 1 } }),
  ] })));
  assert.match(html, /18,256 SPOC signals that never became TOIs/);
  assert.match(html, /hiding removed 5 of 396 confirmed planets \(1\.3%\) and 53 of 182 false positives \(29%\)/);
  assert.match(html, /10,226<\/strong><span>to review · 8,030 hidden/);
  assert.match(html, /Your reviews: 2 investigated · 5 dismissed/);
  assert.match(html, /No flags/);
  assert.match(html, /data-kind="rescue"[^>]*>Star already has a TOI/);
  assert.match(html, /href="\/investigations\/inv-1"/);
  assert.match(html, /Dismissed · Instrument systematics/);
  assert.equal((html.match(/ Undo</g) ?? []).length, 2, "Decided signals can be undone");
  assert.equal((html.match(/ Investigate</g) ?? []).length, 2, "Only open signals offer Investigate");
  assert.doesNotMatch(html, /<option value="ghost"/, "Hidden-only tags are offered only with hidden signals included");
  assert.match(renderToStaticMarkup(React.createElement(SecondLookView, props({ hidden: true }))), /<option value="ghost"/);
});

test("empty, loading and failed states never show a stale queue", () => {
  const SecondLookView = view();
  const empty = renderToStaticMarkup(React.createElement(SecondLookView, props({ status: { ...status, state: "empty", counts: undefined, validation: undefined, loaded_at: undefined } })));
  assert.match(empty, /Load SPOC&#x27;s lists/);
  assert.doesNotMatch(empty, /<table/);
  const loading = renderToStaticMarkup(React.createElement(SecondLookView, props({ status: { ...status, state: "loading" } })));
  assert.match(loading, /run-meter--indeterminate/);
  assert.match(loading, /disabled=""[^>]*>.*Loading lists…/s);
  assert.match(loading, /Signals<\/h3>/, "A reload keeps the previous queue visible");
  const failed = renderToStaticMarkup(React.createElement(SecondLookView, props({ status: { ...status, state: "failed", message: "Could not load the published lists: MAST unavailable" } })));
  assert.match(failed, /MAST unavailable/);
  assert.match(renderToStaticMarkup(React.createElement(SecondLookView, props({ items: [], review: "dismissed" }))), /No dismissed signals yet/);
});

test("details show SPOC's statistics unchanged, including unavailable values", () => {
  const SecondLookView = view();
  const open = signal("101", { statistics: { tce_bin_oedp_stat: "0.42", tce_ws_maxmes: "3.1", tce_dicco_msky: "4.5", tce_dicco_msky_err: "-1", boot_fap: "-1", tce_sradius: "1.02" } });
  const html = renderToStaticMarkup(React.createElement(SecondLookView, props({ items: [signal("101")], open })));
  assert.match(html, /Odd\/even depth statistic<\/dt><dd>0\.42/);
  assert.match(html, /Centroid offset uncertainty<\/dt><dd>Not measured/);
  assert.match(html, /Bootstrap false-alarm probability<\/dt><dd>Not computed/);
  assert.match(html, /Core aperture statistic<\/dt><dd>—/);
  assert.match(html, /exofop\.ipac\.caltech\.edu\/tess\/target\.php\?id=101/);
});
