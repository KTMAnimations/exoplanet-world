import snapshot from "../data/archive-timing.json" with { type: "json" };
import { CLOCK_ALLOWANCE_DAYS } from "./transit-window.ts";
import { planetCatalogKey } from "./finder-chart.ts";
import type { ArchiveRun } from "./microobservatory";

type Planet = [name: string, host: string, period: number | null, epoch: number | null, duration: number | null,
  periodError: number | null, epochError: number | null, variable: boolean, hasTimeSystem: boolean, durationError: number | null];
const planets = new Map<string, Planet[]>(), hosts = new Map<string, Planet[]>();
for (const row of snapshot.planets as Planet[]) {
  for (const [map, name] of [[planets, row[0]], [hosts, row[1]]] as const) {
    const key = planetCatalogKey(name);
    map.set(key, [...map.get(key) ?? [], row]);
  }
}

export type ArchiveTiming = { rank: number; label: string };
export function cataloguedTransitPlanet(name: string) {
  return planets.has(planetCatalogKey(name));
}
type Window = Pick<ArchiveRun, "start" | "end" | "target"> & {frames?: number};
const day = 86_400_000;
const unknown = { rank: 3, label: "Transit timing unavailable" };

function timing(row: Planet, start: number, end: number): ArchiveTiming {
  const [name, , period, epoch, hours, periodError, epochError, variable, hasTimeSystem, durationError] = row;
  if (!period || !epoch) return unknown;
  const cycle = Math.round(((start + end) / 2 - epoch) / period);
  const mid = epoch + cycle * period;
  const utc = new Date((mid - 2440587.5) * day).toISOString();
  const when = `${name} · predicted midpoint ≈ ${utc.slice(0, 10)} ${utc.slice(11, 16)} UTC`;
  if (variable) return { rank: 3, label: `${when} · transit times vary` };
  if (!hasTimeSystem) return { rank: 3, label: `${name} · published time standard unclear` };
  if (!periodError || !epochError) return { rank: 3, label: `${when} · timing uncertainty unpublished` };
  if (!hours || hours >= period * 24) return { rank: 3, label: `${when} · transit duration unavailable` };
  const midpointMargin = CLOCK_ALLOWANCE_DAYS + 3 * (epochError + Math.abs(cycle) * periodError);
  if (!durationError) {
    const inside = mid - midpointMargin >= start && mid + midpointMargin <= end;
    return { rank: inside ? 1 : 3, label: `${when} · ${inside ? "midpoint in window" : "coverage uncertain"}, duration uncertainty unpublished` };
  }
  // Sum the three-sigma epoch and period errors conservatively. UTC frame
  // times also need an allowance when compared to a barycentric ephemeris.
  const margin = midpointMargin + 3 * durationError / 48;
  const first = mid - hours / 48, last = mid + hours / 48;
  if (start <= first - margin && end >= last + margin) return { rank: 0, label: `${when} · observing window spans ingress and egress` };
  if (end < first - margin || start > last + margin) return { rank: 4, label: `${when} · outside observing window` };
  if (mid - midpointMargin >= start && mid + midpointMargin <= end) return { rank: 1, label: `${when} · midpoint in window, partial or uncertain baseline` };
  if (margin < hours / 48 && start < last - margin && end > first + margin)
    return { rank: 2, label: `${when} · predicted ${end < mid ? "ingress" : start > mid ? "egress" : "transit"} overlaps the window` };
  return { rank: 3, label: `${when} · overlap uncertain` };
}

export function archiveTiming(run: Window): ArchiveTiming {
  if (run.frames !== undefined && run.frames < 5) return { rank: 8, label: `Only ${run.frames} science frames. EXOTIC needs at least 5.` };
  const zoned = (v: string) => /(?:Z|[+-]\d\d:\d\d)$/.test(v) ? Date.parse(v) / day + 2440587.5 : NaN;
  const start = zoned(run.start), end = zoned(run.end), key = planetCatalogKey(run.target);
  if (!Number.isFinite(start + end) || end < start || end - start > 2) return unknown;
  const matches = /[A-Z]$/.test(run.target.trim()) ? hosts.get(key) : planets.get(key) ?? hosts.get(key);
  return matches?.map(row => timing(row, start, end)).sort((a, b) => a.rank - b.rank)[0] ?? unknown;
}

// LT OBJECT labels can name an offset field. Keep a named planet specific,
// including candidate suffixes in TIC/TOI labels, when resolving its ephemeris.
export function liverpoolTiming(run: Window & {host?: string}) {
  const name = run.target.replace(/(?:[_ ]field[_ ]cent(?:er|re)|[_ ]fld\d+)$/i, "").trim();
  const specific = /(?:[\d\s][b-z]|\.\d{2}(?:\)|$))$/i.test(name);
  const target = planets.has(planetCatalogKey(name)) || hosts.has(planetCatalogKey(name)) || specific
    ? name : run.host || name;
  return archiveTiming({ ...run, target });
}
