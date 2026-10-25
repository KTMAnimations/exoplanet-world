// Scheduling aid only: these bounds must never replace EXOTIC's scientific
// timestamps or priors. UTC frame dates are compared with BJD_TDB predictions
// using a deliberately wide 20-minute allowance for light travel and time scale.
export const CLOCK_ALLOWANCE_DAYS = 20 / 1440;
export type TransitRow = Record<string, unknown>;
export type TransitWindowMatch = {
  planet: string | null;
  reason: string;
  candidates: { name: string; status: "overlap" | "outside" | "uncertain"; reason: string }[];
};
const finite = (x: unknown): x is number => typeof x === "number" && Number.isFinite(x);
const positive = (x: unknown): x is number => finite(x) && x > 0;
const error = (row: TransitRow, key: string) => {
  const a = row[`${key}err1`], b = row[`${key}err2`];
  return finite(a) && finite(b) && a !== 0 && b !== 0 ? Math.max(Math.abs(a), Math.abs(b)) : null;
};

export function observationWindows(times: string[]): [number, number][] {
  // Do not guess the time zone or turn an observation date into a full night.
  const dates = times.map(value => {
    if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)) return NaN;
    const [year, month, day] = value.slice(0, 10).split("-").map(Number);
    if (month < 1 || month > 12 || day < 1 || day > new Date(Date.UTC(year, month, 0)).getUTCDate()) return NaN;
    return Date.parse(value);
  });
  if (dates.some(value => !Number.isFinite(value))) return [];
  const points = [...new Set(dates)].sort((a, b) => a - b);
  if (points.length < 3 || points[0] < Date.UTC(1972, 0, 1) || points.at(-1)! > Date.UTC(2035, 0, 1)) return [];
  const gaps = points.slice(1).map((value, i) => value - points[i]).sort((a, b) => a - b);
  const cadence = gaps[Math.floor(gaps.length / 2)];
  if (cadence > 20 * 60_000 || points.at(-1)! - points[0] > 31 * 86400_000) return [];
  const split = Math.min(5 * cadence, 20 * 60_000);
  const groups: number[][] = [];
  for (const point of points) {
    const group = groups.at(-1);
    if (!group || point - group.at(-1)! > split) groups.push([point]); else group.push(point);
  }
  return groups.filter(group => group.length >= 3).map(group => [group[0] / 86400_000 + 2440587.5, group.at(-1)! / 86400_000 + 2440587.5]);
}

export function matchTransitWindow(names: string[], rows: TransitRow[], times: string[]): TransitWindowMatch {
  const windows = observationWindows(times);
  const result: TransitWindowMatch = { planet: null, reason: "Choose the observed planet; the timing data are incomplete.", candidates: [] };
  if (!windows.length) { result.reason = "Choose the observed planet; reliable UTC frame times are unavailable."; return result; }
  const start = windows[0][0], end = windows.at(-1)![1];
  for (const name of names) {
    const records = rows.filter(row => row.pl_name === name);
    let candidate: TransitWindowMatch["candidates"][number] = { name, status: "uncertain", reason: "Published transit timing, duration or uncertainties are incomplete." };
    if (records.some(row => row.ttv_flag === 1)) {
      candidate.reason = "Transit timing variations require review.";
      result.candidates.push(candidate); continue;
    }
    const assessments: { status: "overlap" | "outside" | "uncertain"; uncertainty: number }[] = [];
    for (const row of records) {
      const period = row.pl_orbper, epoch = row.pl_tranmid, duration = row.pl_trandur;
      const periodError = error(row, "pl_orbper"), epochError = error(row, "pl_tranmid"), durationError = error(row, "pl_trandur");
      // Each PS row is one publication. Never combine an epoch from one paper
      // with a period from another or interpret limits as measurements.
      if (row.tran_flag !== 1 || row.ttv_flag !== 0 || !/^BJD[ _-]TDB$/i.test(String(row.pl_tsystemref))
        || !positive(period) || !positive(epoch) || (epoch < 2400000 || epoch > 2500000) || !positive(duration)
        || periodError === null || epochError === null || durationError === null || 3 * durationError >= duration
        || ["pl_orbperlim", "pl_tranmidlim", "pl_trandurlim"].some(key => row[key] !== 0)
        || duration / 24 >= period / 2 || periodError >= period / 100) continue;
      const farCycle = Math.max(Math.abs((start - epoch) / period), Math.abs((end - epoch) / period)) + 2 + Math.ceil(CLOCK_ALLOWANCE_DAYS / period);
      // Linear uncertainty sum is conservative even when epoch/period covariance
      // is unknown. Three sigma is an inference policy, not an identity proof.
      const timing = 3 * (epochError + farCycle * periodError);
      if (timing >= duration / 24 / 2) continue;
      const radius = (duration + 3 * durationError) / 48 + timing + CLOCK_ALLOWANCE_DAYS;
      const first = Math.floor((start - epoch - radius) / period), last = Math.ceil((end - epoch + radius) / period);
      if (last - first > 10000) continue;
      let overlaps = false, centered = false;
      for (let cycle = first; cycle <= last; cycle++) {
        const mid = epoch + cycle * period;
        if (windows.some(([a, b]) => mid + radius >= a && mid - radius <= b)) overlaps = true;
        // Require the entire midpoint uncertainty/clock allowance inside real
        // coverage; a grazing padded overlap alone cannot auto-select a planet.
        if (windows.some(([a, b]) => mid - timing - CLOCK_ALLOWANCE_DAYS >= a && mid + timing + CLOCK_ALLOWANCE_DAYS <= b)) centered = true;
      }
      assessments.push({ status: overlaps ? centered ? "overlap" : "uncertain" : "outside", uncertainty: timing });
    }
    if (assessments.length) {
      // Complete published predictions must agree. Conflicting ephemerides
      // stay a manual decision rather than choosing the nicest prediction.
      const statuses = new Set(assessments.map(value => value.status));
      if (statuses.size === 1) candidate = { name, status: assessments[0].status,
        reason: assessments[0].status === "overlap" ? "Predicted transit overlaps the observed frames." : assessments[0].status === "outside" ? "Predicted transits fall outside the observed frames." : "Only a partial or uncertain timing overlap is available." };
      else candidate.reason = "Published transit predictions disagree for this observing window.";
    }
    result.candidates.push(candidate);
  }
  const matches = result.candidates.filter(candidate => candidate.status === "overlap");
  if (names.length > 1 && matches.length === 1 && result.candidates.every(candidate => candidate === matches[0] || candidate.status === "outside")) {
    result.planet = matches[0].name;
    result.reason = `Selected ${result.planet}: only its predicted transit overlaps the frames, allowing for published timing uncertainty.`;
  } else if (result.candidates.every(candidate => candidate.status === "outside")) result.reason = "No catalogued transit lines up with these frames. Review the target and observing date.";
  else if (matches.length > 1) result.reason = "More than one planet’s predicted transit overlaps these frames. Choose the intended planet.";
  return result;
}
