import assert from "node:assert/strict";
import { test } from "node:test";
import { transitPlotData, timingPlotData, transitPlotCsv } from "../src/lib/moons-plot-data.ts";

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
