import type { MoonEvent, MoonReviewCurve } from "./moons.ts";

export function transitPlotData(curve: MoonReviewCurve) {
  const rows = curve.points.filter(row => [row[0], row[1], row[4]].every(Number.isFinite) && row[4] >= 0 &&
    (curve.has_fit === false || [row[2], row[3]].every(Number.isFinite))).toSorted((a, b) => a[0] - b[0]);
  return {
    time: rows.map(row => row[0]), hours: rows.map(row => (row[0] - curve.center_btjd) * 24),
    flux: rows.map(row => row[1]), planet: rows.map(row => row[2] ?? NaN), moon: rows.map(row => row[3] ?? NaN),
    error: rows.map(row => row[4]), lower: rows.map(row => row[1] - row[4]), upper: rows.map(row => row[1] + row[4]),
    cadences: rows.map(row => row[5]),
    planetResidual: rows.map(row => (row[1] - (row[2] ?? NaN)) * 1e6),
    moonResidual: rows.map(row => (row[1] - (row[3] ?? NaN)) * 1e6),
    residualError: rows.map(row => row[4] * 1e6),
  };
}

export function timingPlotData(events: MoonEvent[]) {
  const rows = events.filter(event => Number.isFinite(event.timing_residual_seconds) && Number.isFinite(event.midpoint_error_seconds) && event.midpoint_error_seconds! >= 0)
    .toSorted((a, b) => a.cycle - b.cycle || a.sector - b.sector);
  return { cycle: rows.map(row => row.cycle), sector: rows.map(row => row.sector),
    offset: rows.map(row => row.timing_residual_seconds!), error: rows.map(row => row.midpoint_error_seconds!),
    lower: rows.map(row => row.timing_residual_seconds! - row.midpoint_error_seconds!),
    upper: rows.map(row => row.timing_residual_seconds! + row.midpoint_error_seconds!),
  };
}

export function timingQuality(events: MoonEvent[], showFlagged = false) {
  return events.filter(event => showFlagged || event.state === "measured");
}

export function transitPlotCsv(curve: MoonReviewCurve) {
  const columns = ["time_btjd", "hours_from_transit", "normalized_flux", "planet_model", "planet_moon_model", "flux_error_1sigma", "flux_lower_1sigma", "flux_upper_1sigma", "cadences", "planet_residual_ppm", "planet_moon_residual_ppm", "residual_error_ppm"];
  const entries = Object.values(transitPlotData(curve)).map((values, i) => ({ name: columns[i], values }))
    .filter(entry => (curve.has_moon !== false || !entry.name.startsWith("planet_moon_")) &&
      (curve.has_fit !== false || !entry.name.includes("model") && !entry.name.includes("residual")));
  return csv(entries);
}

export function timingPlotCsv(events: MoonEvent[]) {
  const columns = ["planet_orbit", "sector", "timing_offset_seconds", "timing_error_1sigma_seconds", "timing_lower_1sigma_seconds", "timing_upper_1sigma_seconds"];
  return csv(Object.values(timingPlotData(events)).map((values, i) => ({ name: columns[i], values })));
}

function csv(entries: { name: string; values: number[] }[]) {
  return [entries.map(entry => entry.name).join(","), ...entries[0].values.map((_, i) => entries.map(entry => entry.values[i]).join(","))].join("\n") + "\n";
}
