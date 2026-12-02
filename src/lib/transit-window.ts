import { planetCatalogKey } from "./finder-chart.ts";

// Scheduling aid only: these bounds must never replace EXOTIC's scientific
// timestamps or priors. UTC frame dates are compared with barycentric or
// heliocentric predictions using a deliberately wide 20-minute allowance for
// light travel and time scale.
export const CLOCK_ALLOWANCE_DAYS = 20 / 1440;
// BJD or HJD on any of these scales is within two minutes of BJD_TDB. Plain JD
// does not say whether it is geocentric, so it stays a manual decision.
const TIME_SYSTEM = /^(?:(?:BJD|HJD)(?:[ _/-]?(?:TDB|TBD|TT|TCB|UTC))?|UTC-BJD)$/i;
export function isTransitTimeSystem(value: unknown) { return typeof value === "string" && TIME_SYSTEM.test(value.trim()); }
export type TransitRow = Record<string, unknown>;
export type TransitCandidate = {
  name: string; status: "overlap" | "outside" | "uncertain"; reason: string;
  // Intervals (days, in the predictions' time system) where any part of a
  // transit could fall while touching the frames; null when they cannot be bounded.
  windows: [number, number][] | null;
};
export type TransitWindowMatch = { planet: string | null; reason: string; candidates: TransitCandidate[]; ephemerides?: Record<string, ExoticEphemeris | null> };
export type SiblingTransits = { frames: Record<string, string>; coincident: string[]; unknown: string[]; separable: boolean };
const finite = (x: unknown): x is number => typeof x === "number" && Number.isFinite(x);
const positive = (x: unknown): x is number => finite(x) && x > 0;
const error = (row: TransitRow, key: string) => {
  const a = row[`${key}err1`], b = row[`${key}err2`];
  return finite(a) && finite(b) && a !== 0 && b !== 0 ? Math.max(Math.abs(a), Math.abs(b)) : null;
};
const julian = (ms: number) => ms / 86400_000 + 2440587.5;
const intersects = (a: [number, number][], b: [number, number][]) => a.some(([s, e]) => b.some(([t, u]) => s <= u && t <= e));
const list = (names: string[]) => new Intl.ListFormat("en").format(names);
const frameCount = (count: number) => `${count} frame${count === 1 ? "" : "s"}`;
const below = (points: number[], value: number) => {
  let low = 0, high = points.length;
  while (low < high) { const middle = (low + high) >> 1; if (points[middle] < value) low = middle + 1; else high = middle; }
  return low;
};

function coverage(times: string[]): { points: number[]; windows: [number, number][] } | null {
  // Do not guess the time zone or turn an observation date into a full night.
  const dates = times.map(value => {
    if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)) return NaN;
    const [year, month, day] = value.slice(0, 10).split("-").map(Number);
    if (month < 1 || month > 12 || day < 1 || day > new Date(Date.UTC(year, month, 0)).getUTCDate()) return NaN;
    return Date.parse(value);
  });
  if (dates.some(value => !Number.isFinite(value))) return null;
  const points = [...new Set(dates)].sort((a, b) => a - b);
  if (points.length < 3 || points[0] < Date.UTC(1972, 0, 1) || points.at(-1)! > Date.UTC(2035, 0, 1)) return null;
  const gaps = points.slice(1).map((value, i) => value - points[i]).sort((a, b) => a - b);
  const cadence = gaps[Math.floor(gaps.length / 2)];
  if (cadence > 20 * 60_000 || points.at(-1)! - points[0] > 31 * 86400_000) return null;
  const split = Math.min(5 * cadence, 20 * 60_000);
  const groups: number[][] = [];
  for (const point of points) {
    const group = groups.at(-1);
    if (!group || point - group.at(-1)! > split) groups.push([point]); else group.push(point);
  }
  const covered = groups.filter(group => group.length >= 3);
  return covered.length ? { points: covered.flat().map(julian), windows: covered.map(group => [julian(group[0]), julian(group.at(-1)!)]) } : null;
}

export function observationWindows(times: string[]): [number, number][] {
  return coverage(times)?.windows ?? [];
}

export function matchTransitWindow(names: string[], rows: TransitRow[], times: string[]): TransitWindowMatch {
  const observed = coverage(times);
  const result: TransitWindowMatch = { planet: null, reason: "Choose the observed planet; the timing data are incomplete.", candidates: [] };
  // EXOTIC can only fit a planet with a published transit.
  const transiting = names.filter(name => !rows.some(row => row.pl_name === name) || rows.some(row => row.pl_name === name && row.tran_flag !== 0));
  const onlyTransiting = names.length > 1 && transiting.length === 1 ? transiting[0] : null;
  const selectOnlyTransiting = (detail = "") => {
    result.planet = onlyTransiting;
    result.reason = `Selected ${onlyTransiting}, the only planet in this system with a published transit.${detail}`;
  };
  if (!observed) {
    if (onlyTransiting) selectOnlyTransiting(); else result.reason = "Choose the observed planet; reliable UTC frame times are unavailable.";
    return result;
  }
  const { points, windows } = observed;
  const start = windows[0][0], end = windows.at(-1)![1];
  for (const name of names) {
    const records = rows.filter(row => row.pl_name === name);
    let candidate: TransitCandidate = { name, status: "uncertain", reason: "Published transit timing, duration or uncertainties are incomplete.", windows: null };
    if (records.some(row => row.ttv_flag === 1)) {
      candidate.reason = "Transit timing variations require review.";
      result.candidates.push(candidate); continue;
    }
    if (records.length && records.every(row => row.tran_flag === 0)) {
      result.candidates.push({ name, status: "outside", reason: "No transit has been published.", windows: [] }); continue;
    }
    const predictions: { complete: boolean; period: number; epoch: number; timing: number; status: TransitCandidate["status"]; windows: [number, number][] }[] = [];
    const longest = Math.max(0, ...records.filter(row => row.pl_trandurlim === 0 && positive(row.pl_trandur)).map(row => row.pl_trandur as number));
    for (const row of records) {
      const period = row.pl_orbper, epoch = row.pl_tranmid, duration = row.pl_trandur;
      const periodError = error(row, "pl_orbper"), epochError = error(row, "pl_tranmid"), durationError = error(row, "pl_trandur");
      if (row.tran_flag !== 1 || !positive(period) || !positive(epoch) || epoch < 2400000 || epoch > 2500000
        || row.pl_orbperlim !== 0 || row.pl_tranmidlim !== 0) continue;
      // Each PS row is one publication. Never combine an epoch from one paper
      // with a period from another or interpret limits as measurements. An
      // incomplete row cannot place a transit, but it can contradict one.
      const complete = row.ttv_flag === 0 && isTransitTimeSystem(row.pl_tsystemref) && positive(duration) && periodError !== null && epochError !== null
        && durationError !== null && 3 * durationError < duration && row.pl_trandurlim === 0 && duration / 24 < period / 2 && periodError < period / 100;
      const farCycle = Math.max(Math.abs((start - epoch) / period), Math.abs((end - epoch) / period)) + 2 + Math.ceil(CLOCK_ALLOWANCE_DAYS / period);
      // Linear uncertainty sum is conservative even when epoch/period covariance
      // is unknown. Three sigma is an inference policy, not an identity proof.
      const timing = 3 * ((epochError ?? 0) + farCycle * (periodError ?? 0));
      // Any part of the transit may fall within `possible` of a predicted
      // midpoint; the planet is in transit throughout `certain` of it.
      const possible = (complete ? duration + 3 * durationError! : longest) / 48 + timing + CLOCK_ALLOWANCE_DAYS;
      const certain = complete ? (duration - 3 * durationError!) / 48 - timing - CLOCK_ALLOWANCE_DAYS : 0;
      // A prediction allowing every orbital phase carries no timing information.
      if (!longest || possible >= period / 2) continue;
      const first = Math.floor((start - epoch - possible) / period), last = Math.ceil((end - epoch + possible) / period);
      if (last - first > 10000) continue;
      const touching: [number, number][] = [];
      let transiting = false;
      for (let cycle = first; cycle <= last; cycle++) {
        const mid = epoch + cycle * period;
        if (windows.some(([a, b]) => mid + possible >= a && mid - possible <= b)) touching.push([mid - possible, mid + possible]);
        // Three frames certainly in transit identify it, even when the frames
        // miss the midpoint; a padded overlap alone cannot select a planet.
        if (certain > 0 && below(points, mid + certain + 1e-9) - below(points, mid - certain) >= 3) transiting = true;
      }
      predictions.push({ complete, period, epoch, timing, status: transiting ? "overlap" : touching.length ? "uncertain" : "outside", windows: touching });
    }
    const precise = predictions.filter(value => value.complete).sort((a, b) => a.timing - b.timing)[0];
    if (precise) {
      // The most precise complete prediction decides when every other published
      // prediction puts its transits around these frames within their combined
      // uncertainty. A conflict stays a manual decision, keeping every window.
      const mids: number[] = [];
      for (let cycle = Math.ceil((start - precise.period / 2 - precise.epoch) / precise.period); precise.epoch + cycle * precise.period <= end + precise.period / 2; cycle++) mids.push(precise.epoch + cycle * precise.period);
      const consistent = predictions.every(other => mids.every(mid => {
        const nearest = other.epoch + Math.round((mid - other.epoch) / other.period) * other.period;
        return Math.abs(nearest - mid) <= precise.timing + other.timing + CLOCK_ALLOWANCE_DAYS;
      }));
      candidate = !consistent ? { ...candidate, windows: predictions.flatMap(value => value.windows).sort((a, b) => a[0] - b[0]), reason: "Published transit predictions disagree for this observing window." }
        : { name, status: precise.status, windows: precise.windows, reason: precise.status === "overlap" ? "Predicted transit overlaps the observed frames."
          : precise.status === "outside" ? "Predicted transits fall outside the observed frames." : "Only a partial or uncertain timing overlap is available." };
    }
    result.candidates.push(candidate);
  }
  const matches = result.candidates.filter(candidate => candidate.status === "overlap");
  const possible = result.candidates.filter(candidate => candidate.status !== "outside");
  if (names.length > 1 && matches.length === 1) {
    const chosen = matches[0], others = result.candidates.filter(candidate => candidate !== chosen);
    const unknown = others.filter(candidate => !candidate.windows).map(candidate => candidate.name);
    const coincident = others.filter(candidate => candidate.windows && intersects(candidate.windows, chosen.windows!)).map(candidate => candidate.name);
    if (unknown.length) result.reason = `Choose the observed planet; published transit times cannot rule out a dip from ${list(unknown)}.`;
    else if (coincident.length) result.reason = `Choose the observed planet; ${list(coincident)} may transit at the same time as ${chosen.name}.`;
    else {
      result.planet = chosen.name;
      result.reason = `Selected ${result.planet}: the only planet certain to transit during these frames, allowing for published timing uncertainty.`;
    }
  } else if (onlyTransiting) selectOnlyTransiting(possible.length ? "" : " Its predicted transits fall outside these frames.");
  // Every other planet's transit is ruled out, so only this one can dip.
  else if (names.length > 1 && possible.length === 1) {
    result.planet = possible[0].name;
    result.reason = `Selected ${result.planet}: the only planet that may transit during these frames.`;
  } else if (result.candidates.every(candidate => candidate.status === "outside")) result.reason = "No catalogued transit lines up with these frames. Review the target and observing date.";
  else if (matches.length > 1) result.reason = "More than one planet’s predicted transit overlaps these frames. Choose the intended planet.";
  else if (!matches.length && result.candidates.every(candidate => candidate.windows)) result.reason = "Choose the observed planet; no predicted transit is certain to fall within these frames.";
  return result;
}

// Frames during another catalogued planet's possible transit. EXOTIC fits one
// planet, so they can be cut only when that dip cannot overlap the chosen
// planet's transit, which must itself be certain to fall in the frames.
export function siblingTransits(match: TransitWindowMatch, planet: string, timed: { path: string; time: string }[]): SiblingTransits | null {
  const candidates = Array.isArray(match?.candidates) ? match.candidates : [];
  const chosen = candidates.find(candidate => planetCatalogKey(candidate.name) === planetCatalogKey(planet));
  if (!chosen) return null;
  const result: SiblingTransits = { frames: {}, coincident: [], unknown: [], separable: chosen.status === "overlap" };
  for (const other of candidates) {
    if (other === chosen) continue;
    if (!Array.isArray(other.windows)) { result.unknown.push(other.name); continue; }
    if (chosen.windows && intersects(chosen.windows, other.windows)) result.coincident.push(other.name);
    for (const frame of timed) {
      const day = julian(Date.parse(frame.time));
      if (other.windows.some(([a, b]) => day >= a && day <= b)) result.frames[frame.path] ??= other.name;
    }
  }
  result.separable &&= !result.coincident.length && Object.keys(result.frames).length < timed.length;
  return result;
}

export function siblingSummary(siblings: SiblingTransits, planet: string, excluded: string[]): string {
  const paths = Object.keys(siblings.frames), names = list([...new Set(Object.values(siblings.frames))]);
  const kept = paths.filter(path => !excluded.includes(path)).length, removed = paths.length - kept;
  return [
    siblings.coincident.length ? `${list(siblings.coincident)} may transit at the same time as ${planet}; one EXOTIC fit would combine both dips.` : "",
    removed ? `Excluded ${frameCount(removed)} when ${names} may be in transit.` : "",
    kept ? `${kept} kept ${kept === 1 ? "frame is" : "frames are"} flagged: ${names} may be in transit.` : "",
    siblings.unknown.length ? `Published transit times cannot rule out a dip from ${list(siblings.unknown)}.` : "",
  ].filter(Boolean).join(" ");
}

export function siblingWarning(name: string) {
  return `${name} may be in transit.`;
}

export type ExoticEphemeris = { period: number; tranmid: number; duration?: number | null };
// `partial`: the frames miss every predicted midpoint but overlap the end of the
// transit EXOTIC fits around ("egress") or the start of the next one ("ingress").
export type ExoticMidpoint = { inside: boolean; nearest: number; distance: number; after: boolean;
  before: number; next: number; partial: "egress" | "ingress" | null };

/** The period and mid-transit time EXOTIC 4.3.1 reads from NASA's PS table:
 * its default row, with each missing value taken from the newest publication.
 * The published duration (hours) only describes where the transit extends. */
export function exoticEphemeris(rows: TransitRow[], name: string): ExoticEphemeris | null {
  const records = rows.filter(row => row.pl_name === name && row.tran_flag === 1);
  const ordered = [...records.filter(row => row.default_flag === 1),
    ...records.filter(row => row.default_flag !== 1).sort((a, b) => String(b.pl_pubdate ?? "").localeCompare(String(a.pl_pubdate ?? "")))];
  const period = ordered.map(row => row.pl_orbper).find(positive);
  const tranmid = ordered.map(row => row.pl_tranmid).find((value): value is number => positive(value) && value > 2400000 && value < 2500000);
  const duration = ordered.map(row => row.pl_trandur).find(positive) ?? null;
  return period !== undefined && tranmid !== undefined ? { period, tranmid, duration } : null;
}

/** EXOTIC fits a transit near its linear-ephemeris prediction and reports an
 * error when no predicted midpoint lies between the first and last frame; it
 * then fits around the last predicted midpoint before the frames. Scheduling
 * aid only: UTC frame times get the same 20-minute allowance. Distances are
 * from the first or last frame, in days. */
export function exoticMidpoint(times: string[], ephemeris: ExoticEphemeris | null | undefined): ExoticMidpoint | null {
  const observed = coverage(times);
  if (!observed || !ephemeris || !positive(ephemeris.period) || !positive(ephemeris.tranmid)) return null;
  const { period, tranmid } = ephemeris;
  const first = observed.points[0], last = observed.points.at(-1)!;
  const start = first - CLOCK_ALLOWANCE_DAYS, end = last + CLOCK_ALLOWANCE_DAYS;
  const previous = tranmid + Math.floor((start - tranmid) / period) * period, upcoming = previous + period;
  const before = Math.max(0, first - previous), next = Math.max(0, upcoming - last);
  if (upcoming <= end) return { inside: true, nearest: upcoming, distance: 0, after: false, before, next, partial: null };
  const half = positive(ephemeris.duration) ? ephemeris.duration / 48 : null;
  const partial = half === null ? null : previous + half >= start ? "egress" : upcoming - half <= end ? "ingress" : null;
  const after = next < before;
  return { inside: false, nearest: after ? upcoming : previous, distance: after ? next : before, after, before, next, partial };
}

/** Minutes from the linear-ephemeris prediction nearest a published transit time to that time;
 * negative when the prediction is earlier. Null without a usable ephemeris or time. */
export function predictionOffsetMinutes(ephemeris: ExoticEphemeris | null | undefined, published: number | null | undefined): number | null {
  if (!ephemeris || !positive(ephemeris.period) || !positive(ephemeris.tranmid) || !positive(published)) return null;
  const predicted = ephemeris.tranmid + Math.round((published - ephemeris.tranmid) / ephemeris.period) * ephemeris.period;
  return (predicted - published) * 1440;
}

// Archive listings give only each observation's first and last frame time.
// `late-start`/`early-end`/`middle`: a predicted midpoint lies in the frames but
// the transit begins before them, ends after them, or both, leaving no baseline.
export type ArchiveTransitCoverage =
  | { kind: "full" | "midpoint-only" | "duration-unknown" }
  | { kind: "late-start" | "early-end"; missed: number }
  | { kind: "middle" }
  | { kind: "egress"; before: number }
  | { kind: "ingress"; after: number }
  | { kind: "none"; distance: number; after: boolean };
export type ArchiveTransitNote = { level: "note" | "warning"; text: string };

/** Where EXOTIC's predicted transit falls relative to an archive observation,
 * before its frames are downloaded. Same allowance and midpoint test as
 * `exoticMidpoint`; the published duration bounds the transit. */
export function archiveTransitCoverage(start: string, end: string, ephemeris: ExoticEphemeris | null | undefined): ArchiveTransitCoverage | null {
  // Only times that state their offset; never the server's local time zone.
  const zoned = (value: string) => /^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)$/.test(value);
  const first = zoned(start) ? julian(Date.parse(start)) : NaN, last = zoned(end) ? julian(Date.parse(end)) : NaN;
  if (!Number.isFinite(first) || !Number.isFinite(last) || last < first || last - first > 2
    || !ephemeris || !positive(ephemeris.period) || !positive(ephemeris.tranmid)) return null;
  const { period, tranmid } = ephemeris;
  const half = positive(ephemeris.duration) && ephemeris.duration / 24 < period / 2 ? ephemeris.duration / 48 : null;
  const previous = tranmid + Math.floor((first - CLOCK_ALLOWANCE_DAYS - tranmid) / period) * period, upcoming = previous + period;
  if (upcoming <= last + CLOCK_ALLOWANCE_DAYS) {
    if (half === null) return { kind: "midpoint-only" };
    const late = first - (upcoming - half), early = upcoming + half - last;
    if (late > CLOCK_ALLOWANCE_DAYS && early > CLOCK_ALLOWANCE_DAYS) return { kind: "middle" };
    if (late > CLOCK_ALLOWANCE_DAYS) return { kind: "late-start", missed: late };
    if (early > CLOCK_ALLOWANCE_DAYS) return { kind: "early-end", missed: early };
    return { kind: "full" };
  }
  const before = first - previous, next = upcoming - last;
  if (half === null) return { kind: "duration-unknown" };
  if (half !== null && previous + half >= first - CLOCK_ALLOWANCE_DAYS) return { kind: "egress", before };
  if (half !== null && upcoming - half <= last + CLOCK_ALLOWANCE_DAYS) return { kind: "ingress", after: next };
  return { kind: "none", distance: Math.min(before, next), after: next < before };
}

const archiveLabels: Record<Exclude<ArchiveTransitCoverage["kind"], "full">, ArchiveTransitNote> = {
  "midpoint-only": { level: "note", text: "Predicted midpoint near or inside the window. Transit duration unknown." },
  "duration-unknown": { level: "note", text: "Midpoint outside the window. Transit duration unknown." },
  "late-start": { level: "note", text: "No baseline before transit" },
  "early-end": { level: "note", text: "No baseline after transit" },
  middle: { level: "note", text: "No baseline before or after transit" },
  egress: { level: "warning", text: "Transit end only" },
  ingress: { level: "warning", text: "Transit start only" },
  none: { level: "warning", text: "No predicted transit" },
};

/** Row labels for one listed observation. A target naming a system prefixes
 * each label with the planet whose transit reaches the frames. */
export function archiveTransitNotes(planets: { name: string; coverage: ArchiveTransitCoverage | null }[]): ArchiveTransitNote[] {
  const known = planets.filter(planet => planet.coverage);
  const label = (coverage: ArchiveTransitCoverage | null): ArchiveTransitNote | null => !coverage ? null :
    coverage.kind === "full" ? { level: "note", text: "Window spans the nominal transit within the 20-minute clock allowance" } : archiveLabels[coverage.kind];
  if (known.length === 1) return [label(known[0].coverage)].filter(note => note !== null);
  const reaching = known.filter(planet => planet.coverage!.kind !== "none");
  if (known.length > 1 && !reaching.length) return [archiveLabels.none];
  return reaching.flatMap(planet => {
    const note = label(planet.coverage);
    return note ? [{ ...note, text: `${planet.name}: ${note.text[0].toLowerCase()}${note.text.slice(1)}` }] : [];
  });
}
