import * as reviewUrlLib from "../src/lib/review-url.ts";
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
import * as hunt from "../src/lib/hunt.ts";
import * as followup from "../src/lib/toi-followup.ts";
import { secondLookDepth } from "../src/lib/second-look.ts";

const require = createRequire(import.meta.url);
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load(overrides = {}) {
  const exports = {};
  const classes = new Proxy({}, { get: (_, name) => String(name) });
  const mocks = {
    react: React, "react/jsx-runtime": require("react/jsx-runtime"), "lucide-react": require("lucide-react"),
    "@/lib/review-url": reviewUrlLib, "@/lib/discovery-client": { discoveryApi: async () => { throw new Error("no network in tests"); }, discoveryErrorText: String },
    "@/lib/second-look": { secondLookDepth }, "@/lib/toi-followup": followup, "@/lib/hunt": hunt,
    "./second-look-review": { Fold: ({ title }) => React.createElement("figure", null, React.createElement("figcaption", null, title)), useCanvas: () => [{ current: null }, null] },
    "./discovery.module.css": { __esModule: true, default: classes }, "./second-look.module.css": { __esModule: true, default: classes },
    "./toi-followup.module.css": { __esModule: true, default: classes },
    "./field-guide": { FieldGuide: () => null, FieldGuideButton: () => null, useFieldGuide: () => [false, () => {}] },
    "./dip-plots": { DipPlots: ({ dipMessage }) => React.createElement("div", null, dipMessage ?? "panels") },
  };
  Object.assign(mocks, overrides);
  const source = ts.transpileModule(readFileSync(new URL("../src/components/hunt-review.tsx", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? require(name), URLSearchParams, Date, Number, String, Math, Object, Map, Intl, console });
  return exports;
}

const dip = (id, changes = {}) => ({ id, tic: "260128333", campaign: "binaries", mid_btjd: 3085.4166, duration_hours: 9, depth_ppm: 2966, snr: 13.7,
  flags: [], category: 2, grouped: null, tmag: 11.5, decision: null, links: { exofop: "https://exofop.ipac.caltech.edu/tess/target.php?id=260128333" },
  group_id: null, members: 1, period_days: null, ...changes });
const status = { campaigns: { systems: { label: "Known systems", targets: 8461, searched: 12, dips: 22, review: 8 }, binaries: { label: "Eclipsing binaries", targets: 2756, searched: 10, dips: 48, review: 6 } },
  running: { tic: "123", campaign: "systems" }, reviewed: { keep: 0, dismiss: 0 }, threshold: 7, reasons: ["systematics", "variability", "eclipse", "other"] };
const viewProps = changes => ({ status, campaign: "systems", review: "open", hidden: false, items: [dip("a")], hasMore: false, page: 1, error: "", busy: null,
  onCampaign() {}, onReview() {}, onHidden() {}, onPage() {}, onRetry() {}, onDecide() {}, onStart() {}, ...changes });

test("words: flags, kinds, masks and ranges", () => {
  assert.equal(hunt.dipName(dip("a")), "TIC 260128333 · BTJD 3085.417");
  assert.equal(hunt.huntKind(dip("a", { grouped: "train", members: 5, period_days: 225.1029522 })), "5 dips every 225.1030 d");
  assert.equal(hunt.huntKind(dip("a", { grouped: "pair", members: 2 })), "Two dips");
  assert.equal(hunt.huntKind(dip("a", { category: 3, flags: ["near-gap"] })), "Flagged dip");
  assert.equal(hunt.huntKind(dip("a")), "Single dip");
  assert.equal(hunt.maskedText({ masked: [{ name: "Primary eclipse", kind: "eclipse", period_days: 14.6085828 }, { name: "TOI-1338 b", kind: "transit", period_days: 95.4001 }], binary: { period_days: 14.6085828 } }),
    "Masked: eclipses (P = 14.6086 d), TOI-1338 b (95.4001 d)");
  assert.equal(hunt.maskedText({ masked: [], binary: null }), "Nothing masked");
  assert.equal(hunt.maskedText({ masked: [{ name: "TOI-763.02", kind: "transit", period_days: 12.2772444 }], binary: null, unmasked: [{ name: "TOI-763 c", period_days: 12.2737 }] }),
    "Masked: TOI-763.02 (12.2772 d) · timing too uncertain to mask: TOI-763 c (12.2737 d)");
  for (const flag of ["one-sided", "near-gap", "like-noise", "asymmetric", "noisy", "step", "not-in-sap", "eclipse-depth", "binary-period", "eclipse-phase", "known-planet", "known-period", "wide"]) {
    assert.ok(hunt.huntFlags[flag], `Every worker flag has words: ${flag}`);
  }
  const range = hunt.dipRange([[0, .997], [1, 1.0002], [2, .9999]], 3000);
  assert.ok(range[0] < .996 && range[1] > 1.0002);
  const plot = hunt.sectorPlot([[3070, 1], [3080, .999], [3090, 1.001]], 3085.4, { width: 600, height: 150, left: 58, right: 12, top: 10, bottom: 30 });
  assert.match(plot.mark, /^M[0-9.]+,123v8$/);
  assert.ok(plot.xTicks.length >= 3);
});

test("the dip list shows campaigns, progress, one row per group and Start review", () => {
  const { HuntView } = load();
  const html = renderToStaticMarkup(React.createElement(HuntView, viewProps({ items: [
    dip("a", { grouped: "train", members: 5, period_days: 225.103, group_id: "g" }), dip("b", { category: 3, flags: ["one-sided", "near-gap"] }),
    dip("c", { decision: { decision: "keep", reason: null, updated_at: 1 } }),
  ] })));
  assert.match(html, /<label class="filter">Stars<select><option value="systems" selected="">Known systems<\/option><option value="binaries">Eclipsing binaries<\/option>/);
  assert.match(html, /<label class="filter">Decisions<select>/);
  assert.doesNotMatch(html, /aria-pressed/);
  assert.match(html, /12 of 8,461 stars searched · searching TIC 123\./);
  assert.match(html, /5 dips every 225\.1030 d/);
  assert.match(html, /Flagged dip<small>Baseline on one side only · Near a data gap<\/small>/);
  assert.match(html, /Kept/);
  assert.match(html, /Start review/);
  assert.match(html, /<button class="name">TIC 260128333 · BTJD 3085\.417<\/button>/);
  const binaries = renderToStaticMarkup(React.createElement(HuntView, viewProps({ campaign: "binaries" })));
  assert.match(binaries, /10 of 2,756 stars searched\./);
  const kept = renderToStaticMarkup(React.createElement(HuntView, viewProps({ review: "kept", items: [] })));
  assert.match(kept, /None\./);
  assert.doesNotMatch(kept, /Start review/);
});

test("the review screen states what was masked, the keys and the periods still possible", () => {
  const { DipReview, GroupPeriods } = load();
  const base = { busy: false, dismissing: false, first: true, onDecide() {}, onDismissing() {}, onStep() {} };
  const loading = renderToStaticMarkup(React.createElement(DipReview, { ...base, dip: dip("a", { flags: ["like-noise"] }), detail: null }));
  assert.match(loading, /Single dip: 2,966 ppm · 9 h · SNR 13\.7 · T 11\.5/);
  assert.match(loading, /No stronger than this star&#x27;s brightenings/);
  assert.match(loading, /Keep<kbd>K<\/kbd>/);
  assert.match(loading, /Dismiss<kbd>D<\/kbd>/);
  assert.match(loading, /Loading the light curve/);
  const group = { id: "g", kind: "pair", fold: [[0, .997]], dips: [2331, 3085.4], members: [2331, 3085.4], gap_days: 847.36, depth_ppm: 2800, duration_hours: 9, excluded: 843,
    periods: [{ n: 1, period_days: 847.36, transits_seen: 2, covered: 0, duration_ratio: .33, next: [{ mid_bjd_tdb: 2461780.1462, mid_utc: "2028-01-09T15:28Z" }] }],
    shortest_checked_days: 1, truncated: false, best_period_days: 847.36, best_transits: 2 };
  const detail = { ...dip("a"), depth_error_ppm: 200, sector: 65, sap_ratio: .94, cutout: null, star: null, sectors: [65],
    masked: [{ name: "Primary eclipse", kind: "eclipse", period_days: 14.6 }], binary: { period_days: 14.6085828 }, groups: [group],
    others: [{ id: "o", mid_btjd: 2331.012, duration_hours: 4.5, depth_ppm: 2648, snr: 10, flags: [], category: 1 }] };
  const ready = renderToStaticMarkup(React.createElement(DipReview, { ...base, dip: dip("a"), detail }));
  assert.match(ready, /S65/);
  assert.match(ready, /Masked: eclipses \(P = 14\.6086 d\)/);
  assert.match(ready, /No saved dip close-ups/);
  assert.match(ready, /Two dips 847\.4 d apart: 1 of 844 periods remain/);
  assert.match(ready, /Other dips on this star \(1\)/);
  const menu = renderToStaticMarkup(React.createElement(DipReview, { ...base, dismissing: true, dip: dip("a"), detail: null }));
  assert.match(menu, /Systematics<kbd>1<\/kbd>.*Variability<kbd>2<\/kbd>.*Eclipse<kbd>3<\/kbd>.*Other<kbd>4<\/kbd>/s);
  const decided = renderToStaticMarkup(React.createElement(DipReview, { ...base, dip: dip("a", { decision: { decision: "dismiss", reason: "eclipse", updated_at: 1 } }), detail: null }));
  assert.match(decided, /Dismissed: Eclipse/);
  assert.match(decided, /Undo<kbd>U<\/kbd>/);
  const failed = renderToStaticMarkup(React.createElement(DipReview, { ...base, dip: dip("a"), detail: { error: "Not found." } }));
  assert.match(failed, /role="alert">Light curve unavailable: Not found\./);
  const train = renderToStaticMarkup(React.createElement(GroupPeriods, { group: { ...group, kind: "train", best_transits: 5, best_period_days: 225.103 } }));
  assert.match(train, /5 dips fit 225\.1 d/);
  const refresh = renderToStaticMarkup(React.createElement(GroupPeriods, { group: { ...group, kind: "train", best_transits: 3, best_period_days: 4.454, known: ["TOI-4199.01"] } }));
  assert.match(refresh, /3 dips fit 4\.4540 d<\/strong> · matches TOI-4199\.01/);
  const alias = renderToStaticMarkup(React.createElement(GroupPeriods, { group: { ...group, kind: "train", best_transits: 4, best_period_days: 22.3032, known: ["TOI-4706.01"], known_ratio: { "TOI-4706.01": 33 } } }));
  assert.match(alias, /matches TOI-4706\.01, catalogued at 33 × this period/);
});

test("a train whose dips outlast any transit at its period says so", () => {
  const train = { kind: "train", best_period_days: 3.8979, periods: [{ n: 1, period_days: 3.8979, duration_ratio: 1.75 }] };
  assert.equal(hunt.longDips({ groups: [train] }), "Dips last 1.8× longer than any transit at this period could");
  assert.equal(hunt.longDips({ groups: [{ ...train, periods: [{ ...train.periods[0], duration_ratio: 1.05 }] }] }), null);
  assert.equal(hunt.longDips({ groups: [{ ...train, kind: "pair" }] }), null, "A pair has no single period");
});

test("a dip says what its star is and whether the dip itself is catalogued", () => {
  const detail = { masked: [{ name: "Kepler-1518 b", kind: "transit", period_days: 5.11 }, { name: "Kepler-1518 c", kind: "transit", period_days: 9.63 }], binary: null };
  assert.equal(hunt.dipKnownAs({ campaign: "systems", flags: [] }, detail), "Star: host of Kepler-1518 b, Kepler-1518 c · This dip: uncategorized; no catalog lists it");
  assert.equal(hunt.dipKnownAs({ campaign: "systems", flags: ["known-planet"] }, detail), "Star: host of Kepler-1518 b, Kepler-1518 c · This dip: a known planet's transit");
  assert.equal(hunt.dipKnownAs({ campaign: "binaries", flags: ["eclipse-phase"] }, { masked: [], binary: { period_days: 1.577227 } }), "Star: eclipsing binary (1.5772 d) · This dip: at the binary's eclipse timing");
});


test("close-up choices include this group chronologically, never unrelated dips", () => {
  const original = { ...dip("a"), mid_btjd: 20, cutout: { dip: [[0, 1]] }, groups: [{ members: [10, 20, 30] }], others: [
    { id: "unrelated", mid_btjd: 21 }, { id: "c", mid_btjd: 30, has_cutout: true }, { id: "b", mid_btjd: 10, has_cutout: true },
  ] };
  assert.deepEqual(hunt.dipCloseupChoices(original).map(d => d.id), ["b", "a", "c"]);
  assert.deepEqual(hunt.dipCloseupChoices({ ...original, groups: [] }).map(d => d.id), ["a"]);
});

test("switching dips keeps plots tied to the selection and ignores a late response", async () => {
  const state = [], effects = [];
  let cursor = 0, effectCursor = 0;
  const requests = [];
  const hooks = { ...React,
    useState(initial) { const index = cursor++; if (!(index in state)) state[index] = initial; return [state[index], value => { state[index] = typeof value === "function" ? value(state[index]) : value; }]; },
    useEffect(run, dependencies) { const index = effectCursor++; const previous = effects[index]; if (!previous || dependencies.some((value, i) => value !== previous.dependencies[i])) { previous?.cleanup?.(); effects[index] = { dependencies, cleanup: run() }; } },
  };
  const { DipCloseups } = load({ react: hooks, "@/lib/discovery-client": {
    discoveryApi: path => new Promise((resolve, reject) => requests.push({ path, resolve, reject })), discoveryErrorText: String,
  } });
  const group = { members: [10, 20, 30] };
  const detail = { ...dip("a"), mid_btjd: 10, cutout: { dip: [[0, 1]] }, groups: [group], others: [{ id: "b", mid_btjd: 20, has_cutout: true }, { id: "c", mid_btjd: 30, has_cutout: true }] };
  const walk = node => !node || typeof node !== "object" ? [] : [node, ...React.Children.toArray(node.props?.children).flatMap(walk)];
  const render = () => { cursor = effectCursor = 0; return walk(DipCloseups({ detail })); };
  const select = (nodes, id) => nodes.find(n => n.type === "select").props.onChange({ target: { value: id } });
  const plot = nodes => nodes.find(n => n.type?.name === "DipPlots");
  let nodes = render();
  assert.equal(plot(nodes).props.selectedDip.id, "a");
  select(nodes, "b"); nodes = render();
  assert.equal(plot(nodes).props.selectedDip, null);
  assert.equal(plot(nodes).props.detail, detail, "the surrounding panels retain their original data while loading");
  assert.equal(requests[0].path, "hunt/dips/b");
  select(nodes, "c"); nodes = render();
  requests[0].resolve({ ...detail, id: "b" }); await Promise.resolve();
  assert.equal(plot(render()).props.selectedDip, null, "late b must not appear while c is selected");
  requests[1].resolve({ ...detail, id: "c", mid_btjd: 30 }); await Promise.resolve();
  nodes = render(); assert.equal(plot(nodes).props.selectedDip.id, "c");
  assert.equal(plot(nodes).props.detail.groups, detail.groups, "combined group stays fixed");
  select(nodes, "a"); nodes = render(); assert.equal(plot(nodes).props.selectedDip.id, "a");
  assert.equal(requests.length, 2, "the original close-up needs no new request");
  select(nodes, "b"); render(); requests[2].resolve({ ...detail, id: "b", cutout: null }); await Promise.resolve();
  nodes = render(); assert.equal(plot(nodes).props.selectedDip.id, "a", "a missing close-up is removed and the selector falls back to an available dip");
  assert.equal(plot(nodes).props.detail, detail);
  assert.equal(plot(nodes).props.dipMessage, undefined);
  assert.ok(!JSON.stringify(nodes.find(n => n.type === "select").props.children).includes("BTJD 20.000"));
});

test("only the individual dip panel changes, including while loading or unavailable", () => {
  const exports = {};
  const mocks = {
    react: { ...React, useMemo: calculate => calculate() }, "react/jsx-runtime": require("react/jsx-runtime"),
    "@/lib/toi-followup": followup, "@/lib/hunt": hunt,
    "./second-look-review": { Fold: () => null, useCanvas: () => [] },
    "./second-look.module.css": { __esModule: true, default: {} },
    "./dip-overview": { DipOverview: () => null },
  };
  const source = ts.transpileModule(readFileSync(new URL("../src/components/dip-plots.tsx", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? require(name) });
  const group = { fold: [[-2, 1], [-1, .999], [0, .998], [1, .999], [2, 1]], depth_ppm: 2000,
    best_period_days: 5, duration_hours: 2, members: [10, 15] };
  const detail = { duration_hours: 2, depth_ppm: 2000, sap_ratio: 1, sector: 4, mid_btjd: 10,
    cutout: { dip: [[-2, 1], [0, .998], [2, 1]], raw: [[0, .998, .998]], sector: [[10, .998]] }, groups: [group] };
  const plots = value => React.Children.toArray(exports.DipPlots({ detail, selectedDip: value }).props.children);
  const first = plots(detail);
  const next = plots({ ...detail, depth_ppm: 20000, duration_hours: 6,
    cutout: { ...detail.cutout, dip: [[-5, 1.01], [0, .98], [5, 1.005]] } });
  const fold = rows => rows.find(row => typeof row.props.title === "string" && row.props.title.startsWith("Folded at"));
  assert.notDeepEqual(exports.IndividualDip(first[0].props).props.range, exports.IndividualDip(next[0].props).props.range, "individual dip rescales to its own data");
  assert.deepEqual(fold(first).props, fold(next).props, "combined data, axes, duration and labels stay fixed");
  for (const shown of [next, plots(null), plots({ ...detail, cutout: null })]) {
    assert.deepEqual(first.slice(1), shown.slice(1), "every surrounding panel retains its type, key and props");
  }
});


test("missing close-ups are excluded and overview markers map across saved sectors", () => {
  const detail = { ...dip("a"), mid_btjd: 10, cutout: null, groups: [{ members: [10, 20, 30, 40] }], others: [
    { id: "b", mid_btjd: 20, has_cutout: false }, { id: "c", mid_btjd: 30, has_cutout: true }, { id: "d", mid_btjd: 40 },
  ] };
  assert.deepEqual(hunt.dipCloseupChoices(detail).map(d => d.id), ["c"]);
  const data = hunt.dipOverviewData([{ sector: 31, points: [[100, 1], [110, .999]] }, { sector: 4, points: [[5, 1], [15, .998]] }]);
  assert.deepEqual(data.labels, { "5": "S4", "15.7": "S31" });
  assert.equal(hunt.dipOverviewPosition(data, { mid_btjd: 10, sector: 4 }), 5);
  assert.ok(Math.abs(hunt.dipOverviewPosition(data, { mid_btjd: 105, sector: 31 }) - 15.7) < 1e-10);
  assert.equal(hunt.dipOverviewPosition(data, { mid_btjd: 105, sector: 4 }), null, "never mark a different sector");
  assert.equal(hunt.dipOverviewPosition(data, { mid_btjd: 50 }), null, "never fabricate a point in a data gap");
  assert.deepEqual(data.time, [5, 15, 100, 110]);
});

test("masked intervals preserve exact window widths, eclipse phases and sector breaks", () => {
  const sectors = [{ sector: 4, points: [[5, 1], [15, 1]] }, { sector: 31, points: [[100, 1], [110, 1]] }];
  const masks = [
    { name: "Primary eclipse", kind: "eclipse", period_days: 10, epochs_btjd: [5], half_width_days: .5 },
    { name: "Secondary eclipse", kind: "eclipse", period_days: 10, epochs_btjd: [8], half_width_days: .25 },
    { name: "Known b", kind: "transit", period_days: null, epochs_btjd: [104], half_width_days: .1, estimated: true },
    { name: "No timing", kind: "transit", period_days: 20 },
  ];
  const data = hunt.dipOverviewData(sectors, masks);
  assert.deepEqual(data.bands.filter(b => b.name === "Primary eclipse").map(b => [b.start, b.end]), [[4.5, 5.5], [14.5, 15.5], [104.5, 105.5]]);
  assert.deepEqual(data.bands.filter(b => b.name === "Secondary eclipse").map(b => [b.start, b.end]), [[7.75, 8.25], [107.75, 108.25]]);
  assert.equal(data.bands.find(b => b.name === "Known b").timing, "Catalog estimate");
  assert.equal(data.masks.find(m => m.name === "No timing").available, false);
  assert.ok(data.bands.every(b => data.blocks.some(s => b.left >= s.offset && b.right <= s.offset + s.end - s.start)), "shading never bridges the compressed gaps between sectors");
  for (const block of data.blocks) for (let t = block.start + .037; t < block.end; t += .073) {
    const expected = masks.some(m => m.epochs_btjd?.some(epoch => Math.abs(m.period_days ? ((t - epoch + m.period_days / 2) % m.period_days + m.period_days) % m.period_days - m.period_days / 2 : t - epoch) < m.half_width_days));
    const x = block.offset + t - block.start;
    assert.equal(data.bands.some(b => x > b.left && x < b.right), expected, `Mask membership at BTJD ${t}`);
  }
  const wide = hunt.dipOverviewData(sectors, [{ ...masks[0], half_width_days: 6 }]);
  assert.equal(wide.bands.length, 2, "overlapping repeating windows cover each sector once");
});
