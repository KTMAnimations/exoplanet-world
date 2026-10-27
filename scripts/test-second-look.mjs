import * as reviewUrlLib from "../src/lib/review-url.ts";
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
import { secondLookDepth, secondLookFlag, secondLookFlags, secondLookValidation, variableKind, variableText } from "../src/lib/second-look.ts";
import * as consensusLib from "../src/lib/consensus.ts";
import * as curveLib from "../src/lib/review-curve.ts";
import * as dipsGuideLib from "../src/lib/dips-guide.ts";
import * as secondLookGuideLib from "../src/lib/second-look-guide.ts";
import * as huntLib from "../src/lib/hunt.ts";

const require = createRequire(import.meta.url);
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load(file, extra = {}) {
  const exports = {};
  const classes = new Proxy({}, { get: (_, name) => String(name) });
  const mocks = {
    react: React, "react/jsx-runtime": require("react/jsx-runtime"), "lucide-react": require("lucide-react"),
    "next/link": { __esModule: true, default: ({ href, children, ...props }) => React.createElement("a", { href, ...props }, children) },
    "@/lib/discovery-client": { discoveryApi: async () => { throw new Error("no network in tests"); }, discoveryErrorText: String },
    "@/lib/second-look": { secondLookDepth, secondLookFlag, secondLookFlags, secondLookValidation, variableText, secondLookReasons: { "eclipsing-binary": "Eclipsing binary", systematics: "Systematics", other: "Other" } },
    "@/lib/review-curve": curveLib, "@/lib/review-url": reviewUrlLib, "@/lib/consensus": consensusLib,
    "./discovery.module.css": { __esModule: true, default: classes }, "./second-look.module.css": { __esModule: true, default: classes },
    "./field-guide.module.css": { __esModule: true, default: classes },
    "./field-guide": { FieldGuide: () => null, FieldGuideButton: () => null, useFieldGuide: () => [false, () => {}] },
    ...extra,
  };
  const source = ts.transpileModule(readFileSync(new URL(`../src/components/${file}`, import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? require(name), URLSearchParams, Date, Number, String, Math, Object, Map, console });
  return exports;
}
const review = () => load("second-look-review.tsx");
const view = () => load("second-look.tsx", { "./second-look-review": review() }).SecondLookView;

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

test("the queue shows tags, review decisions and the validation in Tags", () => {
  const SecondLookView = view();
  const html = renderToStaticMarkup(React.createElement(SecondLookView, props({ items: [
    signal("101"), signal("102", { tags: ["secondary", "toi-host"], category: 2 }),
    signal("103", { decision: { decision: "investigate", reason: null, notes: "", investigation_id: "inv-1", updated_at: 1 } }),
    signal("104", { decision: { decision: "dismiss", reason: "systematics", notes: "", investigation_id: null, updated_at: 1 } }),
    signal("105", { tags: ["ghost"], context: { neighbor: { name: "TOI 966.01", tic: "1", disposition: "KP", confirmed: true, separation_arcsec: 5.2 } } }),
  ] })));
  assert.match(html, /Secondary eclipse · Star already has a TOI/);
  assert.match(html, /TOI 966\.01 · 5″/);
  assert.match(html, /href="\/investigations\/inv-1"/);
  assert.match(html, /Dismissed: Systematics/);
  assert.equal((html.match(/ Undo</g) ?? []).length, 2, "Decided signals can be undone");
  assert.equal((html.match(/ Review</g) ?? []).length, 3, "Undecided signals open the review, where the evidence is");
  assert.equal((html.match(/ Investigate</g) ?? []).length, 0, "No decision without the light curve");
  assert.match(html, /Hiding removes 5 of 396 known planets and 53 of 182 false positives/);
  assert.doesNotMatch(html, /<option value="ghost"/, "Hidden-only tags are offered only with hidden signals included");
  assert.match(renderToStaticMarkup(React.createElement(SecondLookView, props({ hidden: true }))), /<option value="ghost"/);
  assert.doesNotMatch(html, /surveyState|micro-label|run-meter/, "No status lights or meters");
});

test("empty, loading and failed states offer one load action", () => {
  const SecondLookView = view();
  const empty = renderToStaticMarkup(React.createElement(SecondLookView, props({ status: { ...status, state: "empty", counts: undefined, validation: undefined, loaded_at: undefined } })));
  assert.match(empty, /Load SPOC lists/);
  assert.doesNotMatch(empty, /<table/);
  const loading = renderToStaticMarkup(React.createElement(SecondLookView, props({ status: { ...status, state: "loading" }, items: [signal("101")] })));
  assert.match(loading, /disabled=""[^>]*>.*Loading…/s);
  assert.match(loading, /<table/, "A reload keeps the previous queue visible");
  const failed = renderToStaticMarkup(React.createElement(SecondLookView, props({ status: { ...status, state: "failed", message: "Load failed: MAST unavailable" } })));
  assert.match(failed, /Load failed: MAST unavailable/);
  assert.match(renderToStaticMarkup(React.createElement(SecondLookView, props({ items: [], review: "dismissed" }))), /None\./);
});

test("details show SPOC's statistics unchanged, including unavailable values", () => {
  const SecondLookView = view();
  const open = signal("101", { statistics: { tce_bin_oedp_stat: "0.42", tce_ws_maxmes: "3.1", tce_dicco_msky: "4.5", tce_dicco_msky_err: "-1", boot_fap: "-1", tce_sradius: "1.02" } });
  const html = renderToStaticMarkup(React.createElement(SecondLookView, props({ items: [signal("101")], open })));
  assert.match(html, /Odd\/even statistic<\/dt><dd>0\.42/);
  assert.match(html, /Centroid error<\/dt><dd>—/);
  assert.match(html, /Bootstrap FAP<\/dt><dd>—/);
  assert.match(html, /Core aperture<\/dt><dd>—/);
  assert.match(html, /exofop\.ipac\.caltech\.edu\/tess\/target\.php\?id=101/);
});

const bins = (depth, offset = 0) => Array.from({ length: 80 }, (_, i) => { const hours = -9 + i * .225 + offset; return [hours, Math.abs(hours) < 1.5 ? 1 - depth : 1, 2e-5, 30]; });
const curve = (changes = {}) => ({
  state: "ready", ephemeris: { period_days: 3.25, epoch_btjd: 1400.5, duration_hours: 3, duration_assumed: false },
  sectors: [{ sector: 40, pipeline: "SPOC", cadence_seconds: 120 }, { sector: 41, pipeline: "SPOC", cadence_seconds: 120 }, { sector: 43, pipeline: "SPOC", cadence_seconds: 120 }],
  skipped: [], measured: { depth_ppm: 1200, depth_error_ppm: 40, snr: 30, odd_even_sigma: .8, secondary_sigma: -2, transits: 9 },
  transit: { points: [[0, .9988], [5, 1.0001]], bins: bins(1200e-6) }, odd: bins(1200e-6), even: bins(1100e-6), secondary: bins(0),
  timeline: [40, 41, 43].map((sector, i) => ({ sector, points: Array.from({ length: 50 }, (_, j) => [1400 + i * 30 + j * .5, 1 + (j % 7 === 0 ? -1.2e-3 : 0)]), transits: [1401 + i * 30] })),
  ...changes,
});

test("curves parse only complete finite data; progress and failures pass through", () => {
  assert.equal(curveLib.parseCurve(curve()).state, "ready");
  assert.deepEqual(curveLib.parseCurve({ state: "building" }), { state: "building" });
  assert.deepEqual(curveLib.parseCurve({ state: "failed", error: "MAST is unavailable." }), { state: "failed", error: "MAST is unavailable." });
  assert.equal(curveLib.parseCurve(curve({ odd: [[0, NaN, 1, 1]] })), null);
  assert.equal(curveLib.parseCurve(curve({ timeline: [] })), null);
  assert.equal(curveLib.parseCurve(curve({ timeline: [{ sector: 40, points: [[1, 1]], transits: ["x"] }] })), null);
  assert.equal(curveLib.parseCurve({ state: "ready" }), null);
  assert.equal(curveLib.parseCurve(null), null);
});

test("plots share one flux range and stay inside their frames", () => {
  const data = curve(), range = curveLib.foldRange(data);
  assert.ok(range[0] < 1 - 1200e-6 && range[1] > 1, "The full dip and the baseline are visible");
  const frame = { width: 600, height: 300, left: 58, right: 12, top: 10, bottom: 40 };
  const plot = curveLib.foldPlot([{ bins: data.transit.bins, points: data.transit.points }], 9, range, frame);
  assert.equal(plot.unit, "ppm");
  const numbers = plot.series[0].bins.match(/-?[0-9.]+/g).map(Number);
  assert.ok(numbers.every(value => value >= -5 && value <= 605), "Points stay inside the frame");
  assert.deepEqual(plot.xTicks.map(tick => tick.label), ["-5", "0", "5"]);
  assert.ok(plot.yTicks.some(tick => tick.label === "0"));
  assert.equal(curveLib.fluxUnit(.05).label, "%");
  const time = curveLib.timelinePlot(data, frame);
  assert.deepEqual(time.segments.map(segment => segment.label), ["S40", "S41", "S43"]);
  assert.ok(time.segments.every(segment => segment.marks.startsWith("M")), "Each sector marks its predicted transit");
  assert.ok(time.segments[1].x > time.segments[0].x + time.segments[0].width, "Sectors do not overlap");
});

test("formatting: sector ranges and significance", () => {
  assert.equal(curveLib.sectorList([43, 40, 41, 42, 69, 96, 97]), "40–43, 69, 96, 97");
  assert.equal(curveLib.sectorList([5]), "5");
  assert.equal(curveLib.sigma(3.84), "3.8σ");
  assert.equal(curveLib.sigma(374.7), "375σ");
  assert.equal(curveLib.sigma(null), "—");
  assert.deepEqual(curveLib.ticks(-1500, 500, 4), [-1500, -1000, -500, 0, 500]);
});

test("review shows SPOC facts, keys beside each decision and the curve state", () => {
  const { SignalReview } = review();
  const base = { rules: new Map(rules.map(rule => [rule.id, rule])), busy: false, dismissing: false, first: true, onDecide() {}, onDismissing() {}, onStep() {}, onStatistics() {} };
  const loading = renderToStaticMarkup(React.createElement(SignalReview, { ...base, signal: signal("101", { tags: ["toi-host"] }), curve: { state: "building" } }));
  assert.match(loading, /TIC 101\.01/);
  assert.match(loading, /TESS pipeline fit: 3\.2500 d · 1,200 ppm · 2\.3 R⊕ · MES 25\.0 · 8 transits/);
  assert.match(loading, /Star already has a TOI/);
  const known = renderToStaticMarkup(React.createElement(SignalReview, { ...base, rules: new Map([...rules, { id: "ctoi", label: "Community candidate" }, { id: "binary-star", label: "Binary star" }].map(rule => [rule.id, rule])),
    curve: null, signal: signal("165493409", { tags: ["binary-star", "ctoi"], links: { exofop: "https://exofop.test", simbad: "https://simbad.test/TIC+165493409" },
      context: { ctoi: { name: "TIC 165493409.01", disposition: "PC" }, simbad: { name: "TYC 7243-1498-1", type: "spectroscopic binary" } } }) }));
  assert.match(known, /Community candidate: TIC 165493409\.01 \(PC\)</, "A CTOI is context, not evidence against a planet");
  assert.match(known, /<strong>Against a planet<\/strong> · Binary star: TYC 7243-1498-1, SIMBAD spectroscopic binary</);
  assert.match(known, /href="https:\/\/simbad\.test\/TIC\+165493409"[^>]*>Star data \(SIMBAD\)/);
  const hosted = renderToStaticMarkup(React.createElement(SignalReview, { ...base, curve: null, signal: signal("101", { tags: ["toi-host"],
    host: [{ name: "TOI 902.01", period_days: 5, disposition: "PC" }, { name: "WASP-18 b", period_days: .9414526, disposition: "KNOWN" }] }) }));
  assert.match(hosted, /Star already has a TOI: TOI 902\.01 at 5\.0000 d \(PC\), WASP-18 b at 0\.9415 d</, "Known periods appear beside the tag for alias checks");
  assert.match(loading, /Loading TESS light curve/);
  assert.match(loading, /Investigate<kbd>I<\/kbd>/);
  assert.match(loading, /Dismiss<kbd>D<\/kbd>/);
  assert.match(loading, /disabled=""[^>]*>Back<kbd>←/, "Back is disabled on the first signal");
  assert.match(loading, /Skip<kbd>→/);
  const failed = renderToStaticMarkup(React.createElement(SignalReview, { ...base, signal: signal("101"), curve: { state: "failed", error: "No public TESS light curve for this star." } }));
  assert.match(failed, /role="alert"[^>]*>Light curve unavailable: No public TESS light curve for this star\./);
  const ready = renderToStaticMarkup(React.createElement(SignalReview, { ...base, signal: signal("101"), curve: curve() }));
  assert.match(ready, /Transit<\/strong><span>SNR 30</, "β is shown only when red noise matters");
  assert.match(ready, /No flags against a planet\./);
  assert.doesNotMatch(loading, /No flags/, "Nothing is cleared before the curve is measured");
  const binary = renderToStaticMarkup(React.createElement(SignalReview, { ...base, signal: signal("200955016", { tags: ["secondary", "ghost", "toi-host"] }),
    curve: curve({ measured: { ...curve().measured, odd_even_sigma: 18.2, secondary_sigma: 45.4 } }) }));
  assert.match(binary, /<strong>Against a planet<\/strong> · Odd and even depths differ \(18σ\) · Dip at phase 0\.5 \(45σ\) · Secondary eclipse: secondary · Signal strongest outside the star: halo</);
  assert.match(binary, /Star already has a TOI</, "Rescue tags stay as context");
  const measured = changes => ({ measured: { ...curve().measured, ...changes }, events: [] });
  const event = (depth_ppm, error_ppm = 25) => ({ epoch: 1400, depth_ppm, error_ppm });
  const few = { ...measured({ depth_ppm: 291, odd_even_sigma: 23, red_noise: 1.8 }), events: [event(924), event(-19), event(-74)] };
  assert.deepEqual(secondLookFlags([], new Map(), few), ["No dip at 2 of 3 transits"], "Missing transits explain an odd/even mismatch; it is not called a binary");
  const steady = { ...measured({ depth_ppm: 1943, red_noise: 1 }), events: [1989, 1500, 2195, 2202, 1859, 1843].map(depth => event(depth, 230)) };
  assert.deepEqual(secondLookFlags([], new Map(), steady), []);
  const many = { ...measured({ depth_ppm: 1400 }), events: Array.from({ length: 100 }, (_, i) => event(i < 2 ? -200 : 1400, 100)) };
  assert.deepEqual(secondLookFlags([], new Map(), many), [], "Two outliers among 100 transits are not a pattern");
  assert.deepEqual(secondLookFlags([], new Map(), measured({ snr: -27, secondary_sigma: -20 })), ["No clear dip in this light curve", "Brighter at phase 0.5 (20σ)"]);
  assert.deepEqual(secondLookFlags([], new Map(), measured({ snr: null, transits: 0, secondary_sigma: null })), ["No measurable transits in this light curve"]);
  const variable = (changes = {}) => ({ catalog: "VSX", name: "V690 Pup", type: "EA", period_days: 2.4496, separation_arcsec: .8, period_ratio: 1, binary: true, exoplanet: false, url: "https://vizier.test", ...changes });
  const catalogued = { ...measured({}), variables: { status: "checked", variables: [variable(), variable({ catalog: "Gaia DR3", name: "Gaia DR3 42", type: "EB", separation_arcsec: 36.4, period_ratio: 2 }),
    variable({ name: "ASASSN-V J1", catalog: "ASAS-SN", type: "ROT", binary: false, period_ratio: null })] } };
  assert.deepEqual(secondLookFlags([], new Map(), catalogued), ["Catalogued binary at this period: V690 Pup", "Catalogued binary 36″ away at 2× this period: Gaia DR3 42"],
    "A binary at the period on the star or a neighbour argues against a planet; other variables are context");
  assert.deepEqual(["EA", "EW", "ELL", "EP", "ROT", "BY", "RRAB", "DSCT", "SR", "XYZ", ""].map(type => variableKind({ catalog: "VSX", type })),
    ["eclipsing binary", "eclipsing binary", "ellipsoidal binary", "exoplanet transit", "spotted, rotating star", "spotted, rotating star", "RR Lyrae pulsator", "pulsating star", "long-period variable", "XYZ variable", "variable"]);
  assert.equal(variableText(variable({ separation_arcsec: 36.4 })), "V690 Pup (VSX: eclipsing binary, 2.4496 d, 36″ away)");
  const listed = renderToStaticMarkup(React.createElement(SignalReview, { ...base, signal: signal("145338612"), curve: curve({ variables: catalogued.variables }) }));
  assert.match(listed, /Known variable stars · V690 Pup \(VSX: eclipsing binary, 2\.4496 d\) · Gaia DR3 42 \(Gaia DR3: eclipsing binary, 2\.4496 d, 36″ away\) · ASASSN-V J1/);
  const none = renderToStaticMarkup(React.createElement(SignalReview, { ...base, signal: signal("101"), curve: curve({ variables: { status: "checked", variables: [] } }) }));
  assert.match(none, /No catalogued variable star within 2\.5′\./);
  assert.doesNotMatch(ready, /Catalogued|catalogued variable/, "Curves built before the lookup say nothing");
  const noisy = renderToStaticMarkup(React.createElement(SignalReview, { ...base, signal: signal("101"), curve: curve({ measured: { ...curve().measured, snr: 8, red_noise: 6.43 } }) }));
  assert.match(noisy, /SNR 8 · β 6\.4/);
  assert.match(ready, /0\.8σ apart/);
  assert.match(ready, /Phase 0\.5<\/strong><span>No dip/, "A brightening at phase 0.5 is not reported as a negative eclipse");
  assert.match(ready, /Sectors 40, 41, 43/);
  assert.match(ready, /9 transits/);
  assert.doesNotMatch(ready, /ppm ±|± /, "No box-depth number to confuse with SPOC's model depth");
  const menu = renderToStaticMarkup(React.createElement(SignalReview, { ...base, dismissing: true, signal: signal("101"), curve: null }));
  assert.match(menu, /Eclipsing binary<kbd>1<\/kbd>.*Systematics<kbd>2<\/kbd>.*Other<kbd>3<\/kbd>/s);
  assert.doesNotMatch(menu, /Investigate<kbd>/);
  const decided = renderToStaticMarkup(React.createElement(SignalReview, { ...base, signal: signal("101", { decision: { decision: "investigate", reason: null, notes: "", investigation_id: "inv-1", updated_at: 1 } }), curve: null }));
  assert.match(decided, /Investigated · <a href="\/investigations\/inv-1"/);
  assert.match(decided, /Undo<kbd>U<\/kbd>/);
});

test("the open queue offers Start review; other tabs do not", () => {
  const SecondLookView = view();
  const open = renderToStaticMarkup(React.createElement(SecondLookView, props({ items: [signal("101")] })));
  assert.match(open, /Start review/);
  assert.match(open, /<button class="name">TIC 101\.01<\/button>/);
  const dismissed = renderToStaticMarkup(React.createElement(SecondLookView, props({ items: [signal("101")], review: "dismissed" })));
  assert.doesNotMatch(dismissed, /Start review/);
  assert.match(dismissed, /<strong>TIC 101\.01<\/strong>/);
});

test("the field guide shows each Second look and Dips decision in every review panel with several real examples", () => {
  const plots = load("dip-plots.tsx", { "@/lib/hunt": huntLib, "@/lib/toi-followup": { days: value => `${value.toFixed(1)} d` }, "./second-look-review": review() });
  const guide = load("field-guide.tsx", { "@/lib/dips-guide": dipsGuideLib, "@/lib/second-look-guide": secondLookGuideLib, "@/lib/hunt": huntLib,
    "@/lib/second-look": { secondLookFlags }, "./second-look-review": review(), "./dip-plots": plots });
  const loading = renderToStaticMarkup(React.createElement(guide.FieldGuide, { screen: "secondLook" }));
  assert.match(loading, /Loading examples/, "Examples load only when the guide opens");
  assert.match(renderToStaticMarkup(React.createElement(guide.FieldGuide, { screen: "dips" })), /Loading examples/);
  const examples = JSON.parse(readFileSync(new URL("../public/guides/second-look-examples.json", import.meta.url), "utf8"));
  const second = renderToStaticMarkup(React.createElement(guide.SecondLookGuide, { initial: examples }));
  assert.deepEqual([...second.matchAll(/aria-pressed="(?:true|false)"[^>]*>([^<]+)</g)].map(match => match[1]),
    ["Planet-like", "Eclipsing binary", "Variability", "Systematics", "Nearby source"]);
  assert.match(second, /<strong>Planet-like<\/strong> · Investigate/);
  assert.deepEqual([...second.matchAll(/<dt>(.*?)<\/dt><dd>(.*?)<\/dd>/g)].map(match => match[1]), ["Transit", "Odd · Even", "Phase 0.5", "Sectors", "Each transit"]);
  assert.match(second, /<strong>TOI-191\.01<\/strong> · Known planet · 8\.16 d/);
  const titles = [...second.matchAll(/<figcaption><strong>(.*?)<\/strong>/g)].map(match => match[1].replace(/<[^>]+>/g, "").replace(/ [0-9, –]+$/, ""));
  assert.deepEqual(titles, ["Transit", "Odd · Even", "Phase 0.5", "Sectors", "Each transit"], "An example shows every review panel");
  assert.match(second, /Example 1 of 3/, "One example at a time, so the guide fits beside the review");
  assert.match(second, /No flags against a planet\./);
  assert.doesNotMatch(second, /PDCSAP|SAP/, "Second look never shows SAP flux");
  for (const item of secondLookGuideLib.guideCases) {
    const cases = examples.cases[item.id];
    assert.ok(cases.length >= 3, `${item.name} has several examples`);
    for (const example of cases) {
      const curve = example.curve;
      assert.ok(curve.transit.bins.length > 50 && curve.odd.length > 20 && curve.even.length > 20 && curve.secondary.length > 50, `${example.name} folds`);
      assert.ok(curve.timeline.length >= 1 && curve.timeline.length <= 4 && curve.timeline.every(part => part.points.length > 50), `${example.name} sectors`);
    }
  }
  // The examples carry their tags' labels, so Survey, which has no Second look status, shows the same flags.
  const rules = new Map(Object.entries(examples.rules));
  for (const example of Object.values(examples.cases).flat()) for (const tag of example.tags) assert.ok(rules.has(tag), `${tag} has a label`);
  const nearby = examples.cases.nearby.map(example => secondLookFlags(example.tags, rules, example.curve));
  assert.ok(nearby.every(flags => flags.some(flag => /^(Centroid offset|TOI nearby):/.test(flag))), "Nearby-source examples carry the tag that shows it");
  assert.deepEqual(nearby.slice(0, 2).map(flags => flags.filter(flag => !/^(Centroid offset|TOI nearby):/.test(flag))), [[], []],
    "The first nearby sources look like planets; only their tag shows otherwise");
  const tagged = { ...examples, cases: { ...examples.cases, planet: examples.cases.nearby } };  // the first tab, with tagged examples
  const first = renderToStaticMarkup(React.createElement(guide.SecondLookGuide, { initial: tagged }));
  assert.ok(first.includes(nearby[0].find(flag => /^(Centroid offset|TOI nearby):/.test(flag)).replaceAll("'", "&#x27;")), "The example shows its tag's plain description");
  assert.match(rules.get("offset").description, /^The light centre moves over 7\.5″ during the dip \(3σ\), so a nearby star may cause it\.$/);

  const dipsExamples = JSON.parse(readFileSync(new URL("../public/guides/dips-examples.json", import.meta.url), "utf8"));
  const dips = renderToStaticMarkup(React.createElement(guide.DipsGuide, { initial: dipsExamples }));
  assert.deepEqual([...dips.matchAll(/aria-pressed="(?:true|false)"[^>]*>([^<]+)</g)].map(match => match[1]), ["Transit", "Eclipsing binary", "Variability", "Systematics"]);
  assert.match(dips, /<strong>Transit<\/strong> · Keep/);
  assert.deepEqual([...dips.matchAll(/<dt>(.*?)<\/dt>/g)].map(match => match[1]), ["Dip", "Folded", "PDCSAP · SAP", "Sector"]);
  assert.match(dips, /<strong>TOI-3296\.01<\/strong> · TESS planet candidate · S94/, "Examples name their real source");
  assert.match(dips, /Matches a known planet&#x27;s period/, "Examples show the review's flags");
  assert.match(dips, /Not sure\? Skip\./);
  assert.doesNotMatch(dips, /Nearby source/, "Dips has no nearby-source decision");
  const dipTitles = [...dips.matchAll(/<figcaption><strong>(.*?)<\/strong>/g)].map(match => match[1].replace(/<[^>]+>/g, "").replace(/ [0-9.]+ d$| [0-9]+$/, ""));
  assert.deepEqual(dipTitles, ["Dip", "Folded at", "PDCSAP · SAP", "Sector"], "A transit example shows the review's panels");
  for (const item of dipsGuideLib.dipsCases) {
    const cases = dipsExamples.cases[item.id];
    assert.ok(cases.length >= 3, `${item.name} has several examples`);
    for (const example of cases) {
      const detail = dipsGuideLib.guideFigures(example.detail);
      assert.ok(detail.cutout.dip.length > 30 && detail.cutout.raw.length > 50 && detail.cutout.sector.length > 100, `${example.name} light curves`);
      assert.ok(detail.cutout.raw.every(row => row.length === 3 && row.every(Number.isFinite)), `${example.name} PDCSAP and SAP`);
      assert.ok(detail.groups.every(group => group.fold.length > 50), `${example.name} folds`);
      const mid = detail.cutout.sector.reduce((best, row) => Math.abs(row[0] - detail.mid_btjd) < Math.abs(best[0] - detail.mid_btjd) ? row : best);
      assert.ok(Math.abs(mid[0] - detail.mid_btjd) < .1, `${example.name}: the sector covers the dip`);
    }
  }
  const real = dipsExamples.cases.transit[0].detail;
  assert.deepEqual(dipsGuideLib.guideFigures(real).cutout.dip[0].map(value => Math.round(value * 1e3) / 1e3), [real.cutout.dip.start, 1 + real.cutout.dip.flux[0][0] / 1e5].map(value => Math.round(value * 1e3) / 1e3));
  const button = renderToStaticMarkup(React.createElement(guide.FieldGuideButton, { open: false, onToggle() {} }));
  assert.match(button, /aria-expanded="false"[^>]*>.*What to look for/);
});

test("each transit's depth is drawn against the folded depth, and transits without the dip stand out", () => {
  const curve = { measured: { depth_ppm: 1000, red_noise: 1 }, timeline: [{ sector: 27, points: [[2036, 1], [2060, 1]], transits: [] }, { sector: 94, points: [[3860, 1], [3885, 1]], transits: [] }],
    events: [{ epoch: 3870, depth_ppm: 3838, error_ppm: 75 }, { epoch: 2059, depth_ppm: -112, error_ppm: 61 }, { epoch: 2040, depth_ppm: 980, error_ppm: 60 }] };
  const plot = curveLib.eventsPlot(curve, { width: 300, height: 130, left: 58, right: 12, top: 10, bottom: 30 });
  assert.equal(plot.missing, 1, "The flat transit is the one without the dip");
  assert.deepEqual(plot.xLabels.map(label => label.label), ["S27", "S94"], "Transits run in time order, labelled by sector");
  assert.ok(plot.fold > plot.zero, "The folded depth is drawn below zero flux change");
  assert.equal((plot.missingPoints.match(/M/g) ?? []).length, 1);
  assert.equal(curveLib.missingDip({ depth_ppm: 980, error_ppm: 60 }, 1000, 1), false);
});

test("a star in the TESS eclipsing-binary catalogs is named with how its period compares", () => {
  const binary = { catalog: "TESS EB catalog", period_days: 1.577227, period_ratio: 2, url: "https://tessebs.villanova.edu/150101799" };
  assert.equal(curveLib.binaryCatalogText(binary), "eclipsing binary at 1.5772 d, twice this period");
  assert.equal(curveLib.binaryCatalogText({ ...binary, period_ratio: null }), "eclipsing binary at 1.5772 d");
  assert.equal(curveLib.binaryCatalogText({ ...binary, period_ratio: 1 }), "eclipsing binary at 1.5772 d, this period");
});
