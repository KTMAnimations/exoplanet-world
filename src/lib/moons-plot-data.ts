import type { MoonEvent, MoonReviewCurve, MoonResult } from "./moons.ts";

/** One observation per physical transit; original run/cycle IDs stay intact.
 * The common epoch numbering comes from absolute times, not sector-local IDs.
 * Only unflagged midpoints set the shared, uncertainty-weighted ephemeris.
 */
export function moonTimeline(results: MoonResult[], period: number) {
  const candidates = results.filter(row => row.stage === "measure").flatMap(row => {
    const measurement = row.result.measurement;
    return (measurement?.events ?? []).map(event => ({ ...event, run: row.id,
      timing_residual_seconds: undefined,
      transit_key: `${row.id}:${event.sector}:${event.cycle}`,
      time_btjd: Number.isFinite(event.midpoint_btjd) ? event.midpoint_btjd! :
        measurement?.planet ? measurement.planet.epoch + event.cycle * measurement.planet.period : NaN,
    }));
  }).filter(event => Number.isFinite(event.time_btjd)).sort((a, b) => a.time_btjd - b.time_btjd);
  const origin = candidates[0]?.time_btjd ?? 0;
  const knownPeriod = Number.isFinite(period) && period > 0;
  const grouped = new Map<number | string, MoonEvent>();
  for (const event of candidates) {
    const epoch = knownPeriod ? Math.round((event.time_btjd - origin) / period) : event.transit_key;
    const previous = grouped.get(epoch);
    const rank = (item: MoonEvent) => item.state === "measured" && Number.isFinite(item.midpoint_error_seconds) && item.midpoint_error_seconds! > 0 ? item.midpoint_error_seconds! : Infinity;
    if (!previous || rank(event) < rank(previous)) grouped.set(epoch, { ...event, epoch_number: typeof epoch === "number" ? epoch : undefined });
  }
  const events = [...grouped.values()].sort((a, b) => a.time_btjd! - b.time_btjd!);
  const usable = events.filter(event => event.state === "measured" && Number.isFinite(event.midpoint_btjd) && Number.isFinite(event.midpoint_error_seconds) && event.midpoint_error_seconds! > 0);
  let ephemeris: { period_days: number; pivot_btjd: number; pivot_epoch: number; fitted_transits: number } | undefined;
  if (knownPeriod && usable.length >= 3) {
    const weights = usable.map(event => 1 / event.midpoint_error_seconds! ** 2);
    const total = weights.reduce((sum, value) => sum + value, 0);
    const pivot = usable.reduce((sum, event, i) => sum + event.epoch_number! * weights[i], 0) / total;
    const time = usable.reduce((sum, event, i) => sum + (event.midpoint_btjd! - origin) * weights[i], 0) / total;
    const variance = usable.reduce((sum, event, i) => sum + (event.epoch_number! - pivot) ** 2 * weights[i], 0);
    const slope = usable.reduce((sum, event, i) => sum + (event.epoch_number! - pivot) * (event.midpoint_btjd! - origin - time) * weights[i], 0) / variance;
    if (variance > 0 && Number.isFinite(slope) && slope > 0) {
      ephemeris = { period_days: slope, pivot_btjd: origin + time, pivot_epoch: pivot, fitted_transits: usable.length };
      for (const event of events) if (Number.isFinite(event.midpoint_btjd)) {
        event.timing_residual_seconds = ((event.midpoint_btjd! - origin - time) - slope * (event.epoch_number! - pivot)) * 86400;
      }
    }
  }
  return { events, ephemeris, sectors: new Set(events.map(event => event.sector)).size, duplicates: candidates.length - events.length };
}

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
    .toSorted((a, b) => (a.time_btjd ?? a.midpoint_btjd ?? a.cycle) - (b.time_btjd ?? b.midpoint_btjd ?? b.cycle) || a.sector - b.sector);
  return { cycle: rows.map(row => row.cycle), sector: rows.map(row => row.sector),
    offset: rows.map(row => row.timing_residual_seconds!), error: rows.map(row => row.midpoint_error_seconds!),
    lower: rows.map(row => row.timing_residual_seconds! - row.midpoint_error_seconds!),
    upper: rows.map(row => row.timing_residual_seconds! + row.midpoint_error_seconds!),
    time: rows.map(row => row.time_btjd ?? row.midpoint_btjd ?? row.cycle),
    key: rows.map(row => row.transit_key ?? ""), quality: rows.map(row => row.state),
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
  const columns = ["planet_orbit", "sector", "timing_offset_seconds", "timing_error_1sigma_seconds", "timing_lower_1sigma_seconds", "timing_upper_1sigma_seconds", "time_btjd", "transit_key", "quality"];
  return csv(Object.values(timingPlotData(events)).map((values, i) => ({ name: columns[i], values })));
}

function csv(entries: { name: string; values: (number | string)[] }[]) {
  return [entries.map(entry => entry.name).join(","), ...entries[0].values.map((_, i) => entries.map(entry => entry.values[i]).join(","))].join("\n") + "\n";
}
