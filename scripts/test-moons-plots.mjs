import assert from "node:assert/strict";
import { test } from "node:test";
import { transitPlotData, timingPlotData, transitPlotCsv } from "../src/lib/moons-plot-data.ts";
import { moonPendingOutputs, moonCampaignProgress } from "../src/lib/moons.ts";

test('a rejected campaign is visible and does not leave later outputs waiting for it', () => {
  const target = { assessment: { measured_sectors: 5, available_sectors: 6, excluded_campaigns: [{sector:45,reason:'No usable data.'}] }, coverage: {} };
  assert.equal(moonCampaignProgress(target), '5 / 6 campaigns measured · 1 unusable');
  assert.match(moonPendingOutputs({target,tasks:[{stage:'diagnostics',state:'queued'}],results:[]}).searches, /^Searches queued/);
});

test('missing search outputs identify the unmet stage rather than implying a result exists', () => {
  const detail = { target: { assessment: { measured_sectors: 2, available_sectors: 6 }, coverage: {} }, tasks: [], results: [] };
  assert.match(moonPendingOutputs(detail).searches, /2 of 6 campaigns.*4 more/);
  detail.target.assessment.measured_sectors = 6;
  detail.tasks = [{ stage: 'diagnostics', state: 'queued' }, { stage: 'joint', state: 'queued' }];
  assert.match(moonPendingOutputs(detail).searches, /queued.*Browser contributions/);
  assert.match(moonPendingOutputs(detail).sensitivity, /Orbital fits queued.*automatically/);
  detail.tasks[0].state = 'leased';
  assert.match(moonPendingOutputs(detail).searches, /^Running/);
  detail.target.assessment.state = 'not-selected';
  detail.target.eligibility = { reason: 'Only 3 usable transits.' };
  assert.match(moonPendingOutputs(detail).searches, /not scheduled.*3 usable/);
});

test("transit plotting preserves measurements, uncertainties and model differences", () => {
  const curve = { center_btjd: 100, points: [[100.125, .99, .992, .991, .0001, 8], [100, 1, 1, 1, .0002, 4], [101, NaN, 1, 1, 0, 1]] };
  const saved = structuredClone(curve);
  const d = transitPlotData(curve);
  assert.deepEqual(d.time, [100, 100.125]); assert.deepEqual(d.hours, [0, 3]);
  assert.deepEqual(d.flux, [1, .99]); assert.deepEqual(d.cadences, [4, 8]);
  assert.ok(Math.abs(d.planetResidual[1] + 2000) < 1e-8);
  assert.ok(Math.abs(d.moonResidual[1] + 1000) < 1e-8);
  assert.deepEqual(d.residualError, [200, 100]);
  assert.equal(d.lower[1], .99 - .0001); assert.equal(d.upper[1], .99 + .0001);
  assert.deepEqual(curve, saved);
  const exportRows = transitPlotCsv({ ...curve, has_moon: false }).trim().split("\n");
  assert.equal(exportRows.length, 3);
  assert.ok(!exportRows[0].includes("planet_moon"));
  assert.ok(exportRows[0].includes("flux_error_1sigma"));
  assert.equal(exportRows[0].split(",").length, exportRows[1].split(",").length);
});

test("timing plots keep separate sector measurements and one-sigma intervals", () => {
  const d = timingPlotData([{ cycle: 2, sector: 3, timing_residual_seconds: 12, midpoint_error_seconds: 4 },
    { cycle: 2, sector: 2, timing_residual_seconds: 10, midpoint_error_seconds: 3 }, { cycle: 4, sector: 3 }]);
  assert.deepEqual(d.cycle, [2, 2]); assert.deepEqual(d.sector, [2, 3]);
  assert.deepEqual(d.lower, [7, 8]); assert.deepEqual(d.upper, [13, 16]);
});

test("weak flagged fits do not flatten the default timing plot", async () => {
  const { timingQuality } = await import("../src/lib/moons-plot-data.ts");
  const events = [
    { cycle: 460, sector: 84, state: "measured", timing_residual_seconds: -121.67, midpoint_error_seconds: 40.04 },
    { cycle: 461, sector: 84, state: "measured", timing_residual_seconds: -30.59, midpoint_error_seconds: 35 },
    { cycle: 462, sector: 84, state: "measured", timing_residual_seconds: 65.43, midpoint_error_seconds: 26.28 },
    { cycle: 463, sector: 84, state: "flagged", timing_residual_seconds: 37.43, midpoint_error_seconds: 5623.52 },
  ];
  const d = timingPlotData(timingQuality(events));
  assert.equal(d.cycle.length, 3);
  assert.ok(Math.max(...d.upper) - Math.min(...d.lower) < 300);
  assert.equal(timingPlotData(timingQuality(events, true)).cycle.length, 4);
  assert.equal(events.length, 4);
});

test("unfitted observations remain visible without invented models or residuals", () => {
  const curve = { has_fit: false, has_moon: false, center_btjd: 100, points: [[100, .99, null, null, .001, 1]] };
  assert.deepEqual(transitPlotData(curve).flux, [.99]);
  const csv = transitPlotCsv(curve);
  assert.ok(!csv.includes("model")); assert.ok(!csv.includes("residual")); assert.ok(!csv.includes("NaN"));
  assert.ok(csv.includes("0.99"));
});

test("all-sector timing aligns independent run orbit numbers to one ephemeris", async () => {
  const { moonTimeline } = await import("../src/lib/moons-plot-data.ts");
  const result = (id, sector, epoch) => ({ id, stage: "measure", result: { measurement: {
    planet: { epoch, period: 10 }, events: [0, 1, 2].map((cycle, i) => ({ cycle, sector, state: "measured",
      midpoint_btjd: epoch + cycle * 10 + [0, 40, -40][i] / 86400, midpoint_error_seconds: 5 })) } } });
  const rows = [result("a", 1, 100), result("b", 2, 200)];
  const saved = structuredClone(rows);
  const timeline = moonTimeline(rows, 10);
  assert.equal(timeline.events.length, 6); assert.equal(timeline.sectors, 2);
  assert.deepEqual(timeline.events.map(e => e.epoch_number), [0, 1, 2, 10, 11, 12]);
  assert.equal(timeline.ephemeris.fitted_transits, 6);
  assert.ok(Math.abs(timeline.events.reduce((s, e) => s + e.timing_residual_seconds, 0)) < 1e-6);
  assert.ok(Math.abs(timeline.events.reduce((s, e) => s + e.timing_residual_seconds * (e.epoch_number - timeline.ephemeris.pivot_epoch), 0)) < 1e-5);
  assert.ok(Math.max(...timeline.events.map(e => Math.abs(e.timing_residual_seconds))) > 30);
  assert.deepEqual(rows, saved);
  const repeated = result("c", 3, 100);
  repeated.result.measurement.events.forEach(e => { e.state = "flagged"; e.midpoint_error_seconds = .01; });
  const merged = moonTimeline([...rows, repeated], 10);
  assert.equal(merged.duplicates, 3); assert.equal(merged.events.length, 6);
  assert.ok(merged.events.every(e => e.run !== "c"));
  assert.deepEqual(merged.ephemeris, timeline.ephemeris);
});

test("unfitted transits remain browsable and do not invent timing offsets", async () => {
  const { moonTimeline } = await import("../src/lib/moons-plot-data.ts");
  const result = { id: "a", stage: "measure", result: { measurement: { planet: { epoch: 100, period: 10 },
    events: [{ cycle: 0, sector: 1, state: "insufficient-data" }, { cycle: 1, sector: 1, state: "measured", midpoint_btjd: 110, midpoint_error_seconds: 5 }] } } };
  const timeline = moonTimeline([result], 10);
  assert.equal(timeline.events.length, 2); assert.equal(timeline.events[0].time_btjd, 100);
  assert.equal(timeline.ephemeris, undefined);
  assert.ok(timeline.events.every(e => e.timing_residual_seconds === undefined));
});
