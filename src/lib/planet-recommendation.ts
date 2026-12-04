import { planetCatalogKey } from "./finder-chart.ts";
import type { PlanetIdentity } from "./planet-identity";
import { CLOCK_ALLOWANCE_DAYS, observationWindows, type TransitRow, type TransitWindowMatch } from "./transit-window.ts";

export type TargetMetadata = { key: string; value: string; count?: number };
export type PlanetChoice = { name: string; source: "suggested" | "manual" | "confirmed" };
export type TransitEvent = { name: string; midpoint: number; uncertainty: number; source: string };
export type PlanetRecommendation = {
  name: string; confidence: "high" | "medium" | "low"; reason: string;
  alternatives: string[];
  /** Published times for every planet of the system put no transit in these frames: nothing is suggested. */
  noTransit?: boolean;
};
export const targetMetadataKeys = new Set(["OBJECT", "OBJNAME", "TARGET", "TARGNAME", "GROUPID", "OBSID", "REQNAME"]);
const targetKeys = new Set(["OBJECT", "OBJNAME", "TARGET", "TARGNAME"]);
const finite = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const positive = (value: unknown): value is number => finite(value) && value > 0;
const timeSystem = /^(?:(?:BJD|HJD)(?:[ _/-]?(?:TDB|TBD|TT|TCB|UTC))?|UTC-BJD)$/i;
const escape = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
// Delimiters may vary, but component letters, coordinate signs and planet
// suffixes cannot be dropped. Lowercase planet b is distinct from stellar B.
function containsAlias(value: string, alias: string): boolean {
  const pattern = alias.split(/[\s_-]+/).map(escape).join("[\\s_-]*");
  const matches = value.matchAll(new RegExp(`(?:^|[^a-zA-Z0-9.])(${pattern})(?=$|[^a-zA-Z0-9.])`, "gi"));
  return [...matches].some(match => planetCatalogKey(match[1]) === planetCatalogKey(alias)
    && !(/[b-z]$/.test(alias) && /[B-Z]$/.test(match[1])));
}
function abbreviatedAliases(planet: PlanetIdentity): string[] {
  const result = new Set<string>();
  for (const alias of [planet.name, ...(planet.aliases ?? [])]) {
    const parts = /^(.*?) ([b-z])$/.exec(alias);
    if (!parts) continue;
    const host = parts[1], suffix = parts[2];
    // Derive short forms from the verified host, never from a system-specific map.
    const pieces = /^([A-Za-z]+(?:[- ]+[A-Za-z]+)*)[- ]*(\d+(?:[- ]+\d+)*)(?: ([A-Z]))?$/.exec(host);
    if (!pieces) continue;
    const words = pieces[1].split(/[- ]+/), digits = pieces[2].replace(/[- ]/g, ""), component = pieces[3] ?? "";
    for (const prefix of [words.map(word => word[0]).join(""), words[0][0]]) result.add(`${prefix}${digits}${component}${suffix}`);
  }
  return [...result];
}
function metadataEvidence(planet: PlanetIdentity, metadata: TargetMetadata[]) {
  let score = 0, reason = "";
  for (const entry of metadata) {
    const exact = [planet.name, ...(planet.aliases ?? [])].some(alias => containsAlias(entry.value, alias));
    const short = !exact && !targetKeys.has(entry.key) && abbreviatedAliases(planet).some(alias => containsAlias(entry.value, alias));
    const next = exact ? targetKeys.has(entry.key) ? 120 : 100 : short ? 80 : 0;
    if (next > score) { score = next; reason = `${entry.key}=${entry.value} ${short ? "matches this planet’s short name" : "names this planet"}.`; }
  }
  return { score, reason };
}
const distance = (mid: number, windows: [number, number][]) => Math.min(...windows.map(([a, b]) => Math.max(a - mid, mid - b, 0)));
function timingEvidence(name: string, rows: TransitRow[], windows: [number, number][], events: TransitEvent[]) {
  const records = rows.filter(row => row.pl_name === name);
  const ttv = records.some(row => row.ttv_flag === 1);
  const nontransiting = records.length > 0 && records.every(row => row.tran_flag === 0);
  const duration = records.filter(row => row.pl_trandurlim === 0 && positive(row.pl_trandur))
    .sort((a, b) => String(b.pl_pubdate ?? "").localeCompare(String(a.pl_pubdate ?? "")))[0]?.pl_trandur as number | undefined;
  if (!windows.length) return { distance: Infinity, overlaps: false, ttv, nontransiting, forecast: false, informative: false };
  const forecast = events.filter(event => event.name === name && positive(event.midpoint) && finite(event.uncertainty) && event.uncertainty >= 0)
    .sort((a, b) => distance(a.midpoint, windows) - distance(b.midpoint, windows))[0];
  if (forecast) {
    const gap = distance(forecast.midpoint, windows);
    return { distance: gap, overlaps: positive(duration) && gap <= duration / 48 + 3 * forecast.uncertainty + CLOCK_ALLOWANCE_DAYS,
      ttv, nontransiting, forecast: true, durationKnown: positive(duration), informative: true, source: forecast.source, midpoint: forecast.midpoint,
      // Time between the mid-transit and the nearer end of the frames: the baseline a fit gets on its short side.
      margin: Math.max(...windows.map(([a, b]) => Math.min(forecast.midpoint - a, b - forecast.midpoint))) };
  }
  const midpoint = (windows[0][0] + windows.at(-1)![1]) / 2;
  const estimates = records.flatMap(row => {
    const period = row.pl_orbper, epoch = row.pl_tranmid;
    if (row.tran_flag !== 1 || !positive(period) || !positive(epoch) || epoch < 2400000 || epoch > 2500000
      || row.pl_orbperlim !== 0 || row.pl_tranmidlim !== 0 || !timeSystem.test(String(row.pl_tsystemref))) return [];
    const periodError = Math.max(Math.abs(Number(row.pl_orbpererr1 ?? 0)), Math.abs(Number(row.pl_orbpererr2 ?? 0)));
    const epochError = Math.max(Math.abs(Number(row.pl_tranmiderr1 ?? 0)), Math.abs(Number(row.pl_tranmiderr2 ?? 0)));
    const uncertainty = epochError + Math.abs((midpoint - epoch) / period) * periodError;
    if (!finite(uncertainty) || 3 * uncertainty >= period / 2) return [];
    const gap = Math.min(...windows.map(([a, b]) => {
      const cycle = Math.round(((a + b) / 2 - epoch) / period);
      return Math.min(...[cycle - 1, cycle, cycle + 1].map(n => distance(epoch + n * period, [[a, b]])));
    }));
    return [{ gap, age: Math.abs(midpoint - epoch), uncertainty, published: String(row.pl_pubdate ?? ""), duration: row.pl_trandur }];
  });
  // Select a publication by its validity/precision, not whichever happens to
  // predict a desired transit. TTVs favour a nearby reference epoch.
  estimates.sort((a, b) => ttv ? a.age - b.age || a.uncertainty - b.uncertainty : a.uncertainty - b.uncertainty || a.age - b.age);
  const best = estimates[0];
  return { distance: best?.gap ?? Infinity, overlaps: !!best && positive(best.duration) && best.gap <= best.duration / 48 + CLOCK_ALLOWANCE_DAYS,
    ttv, nontransiting, forecast: false, durationKnown: positive(best?.duration), informative: !!best };
}

// A barycentric mid-transit differs from UTC by minutes at most; the label says "about".
const about = (midpoint: number | undefined) => positive(midpoint)
  ? `, about ${new Date((midpoint - 2440587.5) * 86400000).toISOString().slice(11, 16)} UT` : "";
/** A recommendation is an identity aid, never a transit detection or fit prior. */
export function recommendPlanet(planets: PlanetIdentity[], metadata: TargetMetadata[], rows: TransitRow[], times: string[], strict?: TransitWindowMatch, events: TransitEvent[] = []): PlanetRecommendation | null {
  if (!planets.length) return null;
  const windows = observationWindows(times);
  const ranked = planets.map(planet => {
    const identity = metadataEvidence(planet, metadata), timing = timingEvidence(planet.name, rows, windows, events);
    const strictMatch = strict?.candidates.find(candidate => candidate.name === planet.name);
    const certain = strict?.planet === planet.name && strictMatch?.status === "overlap";
    const timingScore = timing.nontransiting ? -100 : certain ? 50 : timing.overlaps ? timing.forecast ? 50 : 25 : timing.informative ? 10 / (1 + timing.distance * 24) : 0;
    return { planet, identity, timing, strictMatch, certain, score: identity.score * 10 + timingScore };
  // Equal evidence: prefer the transit the frames cover best, then the name for a stable order.
  }).sort((a, b) => b.score - a.score || (b.timing.margin ?? -Infinity) - (a.timing.margin ?? -Infinity) || a.planet.name.localeCompare(b.planet.name));
  const best = ranked[0], second = ranked[1];
  const tied = !!second && Math.abs(best.score - second.score) < 1e-6;
  const conflictingMetadata = ranked.some(other => other !== best && other.identity.score > 0);
  const competitors = ranked.filter(other => other !== best && (other.timing.overlaps || other.certain));
  const competingTiming = competitors.length > 0;
  // One fit models one planet, so the reviewer needs to know whose dips share the frames and when.
  const shared = `${competitors.map(other => `${other.planet.name}${about(other.timing.midpoint)}`).join("; ")}`;
  const sharedNote = `${positive(best.timing.midpoint) ? ` Mid-transit${about(best.timing.midpoint).slice(1)}.` : ""} Also in these frames: ${shared}.`;
  const allForecast = ranked.every(other => other.timing.forecast || other.timing.nontransiting);
  const outside = best.strictMatch?.status === "outside" || best.timing.forecast && best.timing.durationKnown && !best.timing.overlaps;
  let confidence: PlanetRecommendation["confidence"] = "low";
  let reason = "Catalog candidates are tied; no planet is identified by the metadata or timing.";
  if (best.identity.score) {
    confidence = best.identity.score >= 100 ? "high" : "medium";
    reason = best.identity.reason;
    if (best.identity.score < 100 && !competingTiming && (best.certain || best.timing.forecast && best.timing.overlaps && allForecast)) {
      confidence = "high"; reason += " Transit timing also overlaps.";
    }
    if (competingTiming && best.timing.overlaps) reason += sharedNote;
    if (conflictingMetadata) { confidence = "low"; reason += " Metadata names more than one planet."; }
    else if (outside || best.timing.nontransiting) { confidence = "low"; reason += " The transit timing does not support it."; }
  } else if (best.certain || best.timing.forecast && best.timing.overlaps) {
    confidence = !competingTiming && (best.certain || allForecast) ? "high" : "medium";
    reason = best.timing.forecast ? "Published TTV forecast overlaps these frames." : "Published transit timing overlaps these frames.";
    if (competingTiming) reason += sharedNote;
    if (tied && positive(best.timing.margin)) reason += ` ${best.planet.name} has the most frames on both sides of its transit.`;
  } else if (best.timing.overlaps) {
    confidence = best.timing.ttv ? "low" : "medium";
    reason = best.timing.ttv ? "Nearest nominal transit overlaps; timing variations are not bounded." : "Approximate transit timing overlaps these frames.";
  } else if (planets.length === 1) {
    confidence = "medium"; reason = "The catalog identifies one planet for this target.";
    if (best.timing.informative) { confidence = "low"; reason += " No predicted transit overlaps these frames."; }
  } else if (best.timing.informative && !tied) {
    reason = `No predicted transit overlaps; the nearest midpoint is about ${(best.timing.distance * 24).toFixed(1)} h outside these frames.`;
    if (!best.timing.durationKnown) reason = `The nearest predicted midpoint is ${(best.timing.distance * 24).toFixed(1)} h outside these frames; transit duration is unavailable.`;
    if (best.timing.ttv && !best.timing.forecast) reason += " TTV timing is uncertain.";
  }
  if (tied) confidence = "low";
  const alternatives = ranked.slice(1).map(entry => entry.planet.name);
  // A published time exists for every planet and none reaches these frames, and nothing in the file names a
  // planet. Naming the nearest one would read as a suggestion to reduce a transit that is not there.
  if (planets.length > 1 && !best.identity.score && ranked.every(other => other.timing.nontransiting
      || other.timing.forecast && other.timing.durationKnown && !other.timing.overlaps)) {
    const nearest = finite(best.timing.distance) ? ` The nearest is ${best.planet.name}${about(best.timing.midpoint)}, about ${(best.timing.distance * 24).toFixed(1)} h outside them.` : "";
    return { name: best.planet.name, confidence: "low", alternatives, noTransit: true,
      reason: `No published transit of a ${best.planet.name.replace(/ [b-z]$/, "")} planet falls in these frames.${nearest}` };
  }
  return { name: best.planet.name, confidence, reason, alternatives };
}

export function mayPrefillPlanet(choice: PlanetChoice | undefined, current: string, expected: string) {
  return choice?.source !== "manual" && choice?.source !== "confirmed" && current.trim() === expected.trim();
}
export function restoredPlanetChoice(saved: PlanetChoice | undefined, savedName: string | undefined, initial: string): PlanetChoice | undefined {
  if (saved && saved.name === savedName && ["manual", "confirmed", "suggested"].includes(saved.source)) return saved;
  // An older draft that differs from the original header may be a manual edit.
  if (savedName !== undefined && planetCatalogKey(savedName) !== planetCatalogKey(initial)) return { name: savedName, source: "manual" };
  return undefined;
}
