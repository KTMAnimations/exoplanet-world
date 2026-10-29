import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
import * as followup from "../src/lib/toi-followup.ts";
import { sectorList } from "../src/lib/review-curve.ts";
import { secondLookDepth } from "../src/lib/second-look.ts";

const require = createRequire(import.meta.url);
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load() {
  const exports = {};
  const classes = new Proxy({}, { get: (_, name) => String(name) });
  const mocks = {
    react: React, "react/jsx-runtime": require("react/jsx-runtime"), "lucide-react": require("lucide-react"),
    "@/lib/discovery-client": { discoveryApi: async () => { throw new Error("no network in tests"); }, discoveryErrorText: String },
    "@/lib/second-look": { secondLookDepth }, "@/lib/review-curve": { sectorList }, "@/lib/toi-followup": followup,
    "./discovery.module.css": { __esModule: true, default: classes }, "./toi-followup.module.css": { __esModule: true, default: classes },
  };
  const source = ts.transpileModule(readFileSync(new URL("../src/components/toi-followup.tsx", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? require(name), URLSearchParams, Date, Number, String, Math, Object, Intl, console });
  return exports;
}

const transit = (mid, iso, sigma) => ({ mid_bjd_tdb: mid, mid_utc: iso, sigma_hours: sigma });
const target = (toi, changes = {}) => ({ toi, tic: "312862941", disposition: "PC", period_days: .91512, duration_hours: .7, depth_ppm: 4305, tmag: 12.13,
  radius_earth: 4, updated: "2026-10-01", links: { exofop: "https://exofop.ipac.caltech.edu/tess/target.php?id=312862941" },
  timing_sigma_hours: .33, window_hours: 1.36, next: [transit(2461340.5135, "2026-10-27T00:12Z", .33)], ...changes });
const list = (items, changes = {}) => ({ items, page: 1, has_more: false, matching: items.length, counts: { lost: 931, gaps: 83 }, checked_at: 1_793_000_000, ...changes });
const props = changes => ({ view: "lost", reach: "40cm", unobserved: false, page: 1, list: list([target("1638.01")]), error: "", open: null, checks: {},
  onView() {}, onReach() {}, onUnobserved() {}, onPage() {}, onRetry() {}, onOpen() {}, ...changes });

test("formatting: UTC times, hours and duration fit", () => {
  const now = new Date("2026-10-26T09:00:00Z");
  assert.equal(followup.utcTime("2026-10-27T00:12Z", now), "27 Oct 00:12 UTC");
  assert.equal(followup.utcTime("2028-03-01T14:57Z", now), "1 Mar 2028 14:57 UTC");
  assert.equal(followup.utcTime(null, now), "—");
  assert.equal(followup.hours(.33), "20 min");
  assert.equal(followup.hours(.004), "<1 min", "Two well-timed transits predict to minutes, not 0.0 h");
  assert.equal(followup.hours(1.25), "1.3 h");
  assert.equal(followup.hours(30), "30 h");
  assert.equal(followup.hours(80), "3.3 d");
  assert.equal(followup.days(.91512), "0.9151 d");
  assert.equal(followup.days(1453.77), "1453.8 d");
  assert.equal(followup.durationFit(.98), "Fits · 0.98");
  assert.equal(followup.durationFit(1.3), "Long · 1.30");
  assert.equal(followup.durationFit(2), "Too long · 2.00");
  assert.equal(followup.durationFit(null), "—");
});

test("lost timing rows give the next transit, its uncertainty and the time to cover", () => {
  const { ToiFollowupView } = load();
  const html = renderToStaticMarkup(React.createElement(ToiFollowupView, props()));
  assert.match(html, /<label class="filter">Observation goal<select><option value="lost" selected="">Recover uncertain timing \(931\)<\/option><option value="gaps">Resolve a two-transit period \(83\)<\/option>/);
  assert.doesNotMatch(html, /aria-pressed/);
  assert.match(html, /TOI-1638\.01/);
  assert.match(html, /TIC 312862941 · T 12\.1/);
  assert.match(html, /4,305 ppm/);
  assert.match(html, /BJD 2461340\.5135/);
  assert.match(html, /±20 min<small>Observe 1\.4 h/);
  assert.match(html, /href="\/discover\/investigations\?candidate=TOI-1638\.01"/);
  assert.match(html, /ground light curves are counted from ExoFOP, not used for timing/);
  assert.match(html, /No ground light curves<\/label>/);
  assert.doesNotMatch(html, /<small>No ground light curves/, "Unknown counts show nothing");
  const counted = renderToStaticMarkup(React.createElement(ToiFollowupView, props({ list: list([target("1.01", { ground_series: 0 }), target("2.01", { ground_series: 3 })]) })));
  assert.match(counted, /<small>No ground light curves<\/small>/);
  assert.match(counted, /<small>3 ground light curves<\/small>/);
  assert.doesNotMatch(html, /Check periods/);
  const empty = renderToStaticMarkup(React.createElement(ToiFollowupView, props({ list: list([], { matching: 0 }) })));
  assert.match(empty, /None with these filters\./);
});

test("two-transit rows check periods on request and list only those TESS allows", () => {
  const { ToiFollowupView } = load();
  const gap = target("1812.01", { period_days: 1453.77, duration_hours: 7.5, next: undefined, timing_sigma_hours: undefined, window_hours: undefined });
  const closed = renderToStaticMarkup(React.createElement(ToiFollowupView, props({ view: "gaps", list: list([gap]) })));
  assert.match(closed, /Check periods/);
  assert.doesNotMatch(closed, /Next transit/);
  const building = renderToStaticMarkup(React.createElement(ToiFollowupView, props({ view: "gaps", list: list([gap]), open: "1812.01" })));
  assert.match(building, /Checking TESS light curves/);
  const ready = renderToStaticMarkup(React.createElement(ToiFollowupView, props({ view: "gaps", list: list([gap]), open: "1812.01", checks: { "1812.01": {
    state: "ready", sectors: [15, 16, 22, 23, 24, 25, 49], catalog_transits: [{ mid_btjd: 1924.6, depth_ppm: 13600, error_ppm: 280 }, { mid_btjd: 3378.4, depth_ppm: 14300, error_ppm: 300 }],
    excluded: 992, shortest_checked_days: 1.4538, truncated: true,
    remaining: [{ n: 13, period_days: 111.83, transits_seen: 0, duration_ratio: .98, next: [transit(2461384.8, "2026-12-10T07:30Z", .1)] }] } } })));
  assert.match(ready, /992 of 993 periods ruled out by TESS sectors 15, 16, 22–25, 49; periods under 1\.4538 d not checked\./);
  assert.match(ready, /111\.8 d<small>Transit gap ÷ 13/);
  assert.match(ready, /Fits · 0\.98/);
  assert.match(ready, /BJD 2461384\.8000/);
  assert.doesNotMatch(ready, /catalog transits/, "Both catalog transits are present: no warning");
  const missing = renderToStaticMarkup(React.createElement(load().Periods, { check: { state: "ready", sectors: [1], catalog_transits: [], excluded: 0, remaining: [], shortest_checked_days: 2, truncated: false } }));
  assert.match(missing, /Only 0 of the two catalog transits are in these light curves/);
  const failed = renderToStaticMarkup(React.createElement(load().Periods, { check: { state: "failed", error: "MAST is unavailable." } }));
  assert.match(failed, /role="alert">Check failed: MAST is unavailable\./);
});
