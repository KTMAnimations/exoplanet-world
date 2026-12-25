import snapshot from "../data/archive-timing.json" with { type: "json" };
import { CLOCK_ALLOWANCE_DAYS, archiveTransitCoverage, publishedTransit, type ArchiveTransitCoverage } from "./transit-window.ts";
import { planetCatalogKey } from "./finder-chart.ts";
import type { ArchiveRun } from "./microobservatory";
import binarySnapshot from "../data/eclipsing-binary-hosts.json" with { type: "json" };
import published from "../data/published-transit-events.json" with { type: "json" };
import { eclipseTime, nearestEclipse, type EclipsingBinary } from "./eclipsing-binary.ts";

//published only for paired period and time
type Published = [period: number, epoch: number, periodError: number | null, epochError: number | null,
  reference: string | null, periodReference: string | null, epochReference: string | null];
type Planet = [name: string, host: string, period: number | null, epoch: number | null, duration: number | null,
  periodError: number | null, epochError: number | null, variable: boolean, hasTimeSystem: boolean, durationError: number | null,
  exoticPeriodUncertainty?: number | null, exoticEpochUncertainty?: number | null, published?: Published | null];
const planets = new Map<string, Planet[]>(), hosts = new Map<string, Planet[]>();
for (const row of snapshot.planets as Planet[]) {
  for (const [map, name] of [[planets, row[0]], [hosts, row[1]]] as const) {
    const key = planetCatalogKey(name);
    map.set(key, [...map.get(key) ?? [], row]);
  }
}

//eclipsing binary hosts from refresh script
const binaries = new Map<string, EclipsingBinary>();
for (const [host, type, periodDays, epoch, periodError, url] of binarySnapshot.hosts as [string, string | null, number | null, number | null, number | null, string | null][]) {
  binaries.set(planetCatalogKey(host), { host, type, periodDays, epoch, periodError, url });
}

export type ArchiveTiming = { rank: number; label: string };
export function cataloguedTransitPlanet(name: string) {
  return planets.has(planetCatalogKey(name));
}
type Window = Pick<ArchiveRun, "start" | "end" | "target"> & {frames?: number};
const day = 86_400_000;
const unknown = { rank: 3, label: "Transit timing unavailable" };

const VERDICT_RANK: Record<ArchiveTransitCoverage["kind"], number> = {
  full: 0, "late-start": 1, "early-end": 1, middle: 1, "midpoint-only": 1, egress: 2, ingress: 2, "duration-unknown": 4, none: 4,
};
const VERDICT: Record<ArchiveTransitCoverage["kind"], string> = {
  full: "full transit in window", "late-start": "no baseline before transit", "early-end": "no baseline after transit",
  middle: "no baseline before or after transit", "midpoint-only": "midpoint in window, duration unknown",
  egress: "transit end only", ingress: "transit start only", none: "no predicted transit",
  "duration-unknown": "no predicted midpoint in window, duration unknown",
};
//rank below no transit, above submitted
export const TOO_SHORT_RANK = 5;
//stellar eclipse night ranks below planet nights
export const STELLAR_ECLIPSE_RANK = 6;
const span = (days: number) => days * 24 >= 1 ? `${(days * 24).toFixed(1)} h` : `${Math.round(days * 1440)} min`;

//published transit forecasts in time order
const forecasts = published.planets as Record<string, number[][]>;

//verdict from published forecast within its dates
function forecastTiming(row: Planet, run: Window, start: number, end: number): ArchiveTiming | null {
  const [name, , period, , hours] = row, events = forecasts[name];
  if (!events?.length || !period || start < events[0][0] + published.offset || end > events.at(-1)![0] + published.offset) return null;
  const away = (mid: number) => Math.max(start - mid, mid - end, 0);
  let mid = events[0][0] + published.offset;
  for (const [event] of events) if (away(event + published.offset) < away(mid)) mid = event + published.offset;
  const coverage = archiveTransitCoverage(run.start, run.end, { period, tranmid: mid, duration: hours });
  if (!coverage) return null;
  const utc = new Date((mid - 2440587.5) * day).toISOString();
  return { rank: VERDICT_RANK[coverage.kind], label: `${name} · published midpoint ≈ ${utc.slice(0, 10)} ${utc.slice(11, 16)} UTC · ${VERDICT[coverage.kind]}` };
}

//paired values decide verdict outside search
function pairedTiming(row: Planet, run: Window, start: number, end: number): ArchiveTiming | null {
  const [name, , period, epoch, hours, , , variable, , , periodUncertainty, tranmidUncertainty, own] = row;
  if (!period || !epoch || !own) return null;
  const transit = publishedTransit({ period, tranmid: epoch, periodUncertainty: periodUncertainty ?? 0, tranmidUncertainty: tranmidUncertainty ?? 0,
    published: { period: own[0], tranmid: own[1], periodError: own[2], tranmidError: own[3], reference: own[4] } }, start, end);
  if (!transit?.missed) return null;
  const coverage = archiveTransitCoverage(run.start, run.end, { period: own[0], tranmid: own[1], duration: hours });
  if (!coverage) return null;
  const utc = new Date((transit.mid - 2440587.5) * day).toISOString(), away = span(Math.abs(transit.searched - transit.mid));
  //offer published time only inside frames
  const offered = VERDICT_RANK[coverage.kind] < 2 && transit.mid >= start - .01 && transit.mid <= end + .01
    && !!transit.uncertainty && transit.uncertainty <= 1 && !!own[2];
  const caveats = [variable ? "transit times vary" : "",
    transit.uncertainty === null ? "timing uncertainty unpublished" : 3 * transit.uncertainty > CLOCK_ALLOWANCE_DAYS ? `prediction uncertain by ±${span(3 * transit.uncertainty)}` : "",
    offered ? `EXOTIC searches ${away} ${transit.searched < transit.mid ? "earlier" : "later"} unless the published time is chosen at review`
      : `EXOTIC pairs this time with ${own[5] ?? "another publication"}’s period and searches ${away} ${transit.searched < transit.mid ? "earlier" : "later"}`];
  //chosen published time decides the verdict
  return { rank: offered ? VERDICT_RANK[coverage.kind] + .5 : Math.max(4, VERDICT_RANK[coverage.kind]),
    label: [`${name} · published midpoint ≈ ${utc.slice(0, 10)} ${utc.slice(11, 16)} UTC${own[4] ? ` (${own[4]})` : ""}`, VERDICT[coverage.kind], ...caveats.filter(Boolean)].join(" · ") };
}

//one planet verdict for a listed window
function timing(row: Planet, run: Window, start: number, end: number): ArchiveTiming {
  const [name, , period, epoch, hours, periodError, epochError, variable, hasTimeSystem] = row;
  if (!period || !epoch) return unknown;
  const coverage = archiveTransitCoverage(run.start, run.end, { period, tranmid: epoch, duration: hours });
  if (!coverage) return unknown;
  //too short sequences rank lowest
  if (hours && end - start < hours / 48) {
    return { rank: TOO_SHORT_RANK, label: `${name} · only ${span(end - start)} of data; the transit lasts ${hours.toFixed(1)} h` };
  }
  const forecast = forecastTiming(row, run, start, end) ?? pairedTiming(row, run, start, end);
  if (forecast) return forecast;
  const previous = epoch + Math.floor((start - CLOCK_ALLOWANCE_DAYS - epoch) / period) * period, upcoming = previous + period;
  const inside = upcoming <= end + CLOCK_ALLOWANCE_DAYS;
  const mid = inside || upcoming - end < start - previous ? upcoming : previous;
  const utc = new Date((mid - 2440587.5) * day).toISOString();
  const caveats: string[] = [];
  let reachable = false;
  if (variable) caveats.push("transit times vary");
  if (!hasTimeSystem) caveats.push("published time standard unclear");
  if (!periodError || !epochError) caveats.push("timing uncertainty unpublished");
  else {
    const margin = 3 * (epochError + Math.abs(Math.round((mid - epoch) / period)) * periodError);
    if (margin > CLOCK_ALLOWANCE_DAYS) caveats.push(`prediction uncertain by ±${span(margin)}`);
    reachable = !inside && Math.max(start - mid, mid - end) - (hours ?? 0) / 48 <= margin;
  }
  const base = VERDICT_RANK[coverage.kind];
  //caveat sorts a night lower
  const rank = base < 3 ? base + (caveats.length ? .5 : 0) : reachable ? 3.5 : base;
  return { rank, label: [`${name} · predicted midpoint ≈ ${utc.slice(0, 10)} ${utc.slice(11, 16)} UTC`, VERDICT[coverage.kind], ...caveats].join(" · ") };
}

export function archiveTiming(run: Window): ArchiveTiming {
  if (run.frames !== undefined && run.frames < 5) return { rank: 8, label: `Only ${run.frames} science frames. EXOTIC needs at least 5.` };
  const zoned = (v: string) => /(?:Z|[+-]\d\d:\d\d)$/.test(v) ? Date.parse(v) / day + 2440587.5 : NaN;
  const start = zoned(run.start), end = zoned(run.end), key = planetCatalogKey(run.target);
  if (!Number.isFinite(start + end) || end < start || end - start > 2) return unknown;
  const matches = /[A-Z]$/.test(run.target.trim()) ? hosts.get(key) : planets.get(key) ?? hosts.get(key);
  const best = matches?.map(row => timing(row, run, start, end)).sort((a, b) => a.rank - b.rank)[0] ?? unknown;
  const binary = matches?.length ? binaries.get(planetCatalogKey(matches[0][1])) : undefined;
  if (!binary || best.rank >= TOO_SHORT_RANK) return best;
  const eclipse = nearestEclipse(binary, start, end);
  const stars = `eclipsing binary host${eclipse ? ` · stellar eclipse predicted ≈ ${eclipseTime(eclipse.mid)} UTC` : ""}`;
  //planet transit keeps verdict, eclipses are caveat
  if (best.rank < 3) return { rank: Math.floor(best.rank) + .5, label: `${best.label} · ${stars}` };
  return { rank: STELLAR_ECLIPSE_RANK, label: `${matches![0][1]} · ${stars} · no predicted planet transit` };
}

//keep named planet specific for lookup
export function liverpoolTiming(run: Window & {host?: string}) {
  const name = run.target.replace(/(?:[_ ]field[_ ]cent(?:er|re)|[_ ]fld\d+)$/i, "").trim();
  const specific = /(?:[\d\s][b-z]|\.\d{2}(?:\)|$))$/i.test(name);
  const target = planets.has(planetCatalogKey(name)) || hosts.has(planetCatalogKey(name)) || specific
    ? name : run.host || name;
  return archiveTiming({ ...run, target });
}
