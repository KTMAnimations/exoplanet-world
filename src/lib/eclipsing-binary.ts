import { catalogHost } from "./reference-aids.ts";

/** A planet host whose two stars eclipse each other. `type` is the class in
 * AAVSO's Variable Star Index (VSX); it is null when VSX records no stellar
 * eclipse and NASA's Exoplanet Archive lists the transiting planet as orbiting
 * both stars, in which case `host` is the planet's name. */
export type EclipsingBinary = {
  host: string; type: string | null; periodDays: number | null;
  /** A primary mid-eclipse (HJD), and half the last printed digit of the period: its drift per orbit. */
  epoch: number | null; periodError: number | null;
  url: string | null;
};
/** VSX's primary mid-eclipse nearest the frames: within them, or up to six hours before they begin or after they end. */
export type EclipsePrediction = { mid: number; position: "during" | "before" | "after"; hours: number };

// VSX eclipsing classes. "EP" is a planet's own transit and "ELL" an
// ellipsoidal binary without eclipses, so neither marks a stellar eclipse.
const ECLIPSING = new Set(["E", "EA", "EB", "EW", "EC", "ED", "ESD"]);

/** Reads one VSX record. VSX joins a star's types with "+", adds a subtype
 * after "/", and marks doubt with ":" or "|" alternatives; a doubtful type
 * never counts, because "EA|EP" is a dip VSX could not tell from a transit. */
export function eclipsingBinary(host: string, record: unknown): EclipsingBinary | null {
  if (!record || typeof record !== "object" || Array.isArray(record)) return null;
  const { VariabilityType: type, Period: period, Epoch: epoch, OID: oid } = record as Record<string, unknown>;
  if (typeof type !== "string" || type.length > 60) return null;
  const types = type.split("+").map(part => part.trim());
  const eclipsing = types.map(part => !/[|:]/.test(part) && ECLIPSING.has(part.split("/")[0].trim().toUpperCase()));
  if (!eclipsing.includes(true)) return null;
  // VSX gives one period and epoch, for the type it lists first.
  const text = eclipsing[0] && typeof period === "string" && /^\d{1,5}(\.\d{1,15})?$/.test(period.trim()) ? period.trim() : "";
  const days = Number(text), minimum = typeof epoch === "string" ? Number(epoch) : NaN;
  const timed = days > 0;
  return {
    host, type: type.trim(), periodDays: timed ? days : null,
    epoch: timed && minimum > 2400000 && minimum < 2500000 ? minimum : null,
    periodError: timed ? 0.5 * 10 ** -(text.split(".")[1]?.length ?? 0) : null,
    url: typeof oid === "string" && /^\d{1,12}$/.test(oid) ? `https://vsx.aavso.org/index.php?view=detail.top&oid=${oid}` : null,
  };
}

/** Places VSX's primary eclipse against frames spanning `start` to `end` (JD).
 * HJD, BJD and UTC agree within nine minutes, which the wording allows for. A
 * period too coarse to carry the epoch to these frames within 30 minutes
 * predicts nothing. */
export function nearestEclipse(binary: EclipsingBinary, start: number, end: number): EclipsePrediction | null {
  const { periodDays: period, epoch, periodError } = binary;
  if (!period || !epoch || periodError === null || !(start > 2400000) || !(end >= start) || end - start > 31) return null;
  const upcoming = epoch + Math.ceil((start - epoch) / period) * period;
  const previous = upcoming - period;
  const before = start - previous, after = upcoming - end;
  const prediction: EclipsePrediction = upcoming <= end ? { mid: upcoming, position: "during", hours: 0 }
    : after <= before ? { mid: upcoming, position: "after", hours: after * 24 } : { mid: previous, position: "before", hours: before * 24 };
  if (prediction.hours > 6 || Math.abs((prediction.mid - epoch) / period) * periodError > 30 / 1440) return null;
  return prediction;
}

/** A predicted mid-eclipse as "YYYY-MM-DD HH:MM" UTC, to ten minutes: the catalogue time is heliocentric and its period is rounded. */
export function eclipseTime(mid: number): string {
  return new Date(Math.round((mid - 2440587.5) * 144) * 600_000).toISOString().slice(0, 16).replace("T", " ");
}

/** First and last time (BJD) in an EXOTIC AAVSO report. */
export function reportSpan(report: string): [number, number] | null {
  let start = Infinity, end = -Infinity;
  for (const line of report.split("\n")) {
    if (!/^\d{7}\.\d/.test(line)) continue;
    const time = Number(line.slice(0, line.indexOf(",")));
    if (time > 2400000 && time < 2500000) { start = Math.min(start, time); end = Math.max(end, time); }
  }
  return end >= start ? [start, end] : null;
}

/** The sentence shown for a host with stellar eclipses, before a run and on its result. */
export function eclipsingBinaryNote(binary: EclipsingBinary, prediction?: EclipsePrediction | null): string {
  const unfitted = "so a dip here may be a stellar eclipse, which EXOTIC does not fit.";
  if (binary.type === null) return `${binary.host} orbits a pair of stars that can pass in front of each other, ${unfitted}`;
  const days = binary.periodDays;
  const every = !days ? "" : days < 2 ? ` every ${(days * 24).toFixed(1)} hours` : ` every ${days.toFixed(2)} days`;
  const stars = `${binary.host} is an eclipsing binary: its two stars pass in front of each other${every}`;
  if (!prediction) return `${stars}, ${unfitted}`;
  if (prediction.position === "during") {
    return `${stars}. A stellar eclipse is predicted to be deepest at about ${eclipseTime(prediction.mid).slice(11)} UTC, during these frames, and EXOTIC does not fit it.`;
  }
  const gap = prediction.hours < 1 ? "less than an hour" : `about ${prediction.hours.toFixed(1)} hours`;
  return prediction.position === "after"
    ? `${stars}. A stellar eclipse is predicted to be deepest ${gap} after these frames end, so a dip here may be its start, which EXOTIC does not fit.`
    : `${stars}. A stellar eclipse is predicted to be deepest ${gap} before these frames begin, so a dip here may be its end, which EXOTIC does not fit.`;
}

const cache = new Map<string, { expires: number; value: EclipsingBinary | null }>();
const pending = new Map<string, Promise<EclipsingBinary | null>>();

async function catalog(url: URL, failure: string): Promise<unknown> {
  const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(10_000) });
  if (!response.ok) throw new Error(failure);
  return response.json();
}
async function vsx(parameters: Record<string, string>, key: "VSXObject" | "VSXObjects"): Promise<unknown> {
  const url = new URL("https://vsx.aavso.org/index.php");
  for (const [name, value] of Object.entries({ ...parameters, format: "json" })) url.searchParams.set(name, value);
  const body = await catalog(url, "AAVSO's variable star index is unavailable");
  if (!body || typeof body !== "object" || !(key in body)) throw new Error("Unexpected variable star index reply");
  return (body as Record<string, unknown>)[key];
}

/** Looks up a planet's host star. VSX is asked by host name; a host it does not
 * hold under that name is found by NASA's coordinates for the planet. Throws
 * when a catalogue cannot be read, so an outage is never cached as "not a binary". */
export async function hostEclipsingBinary(planetName: string): Promise<EclipsingBinary | null> {
  const planet = planetName.trim().replace(/\s+/g, " "), host = catalogHost(planet);
  if (!host) return null;
  const key = planet.toLowerCase().replace(/[\s_-]+/g, "");
  const saved = cache.get(key);
  if (saved && saved.expires > Date.now()) return saved.value;
  const active = pending.get(key);
  if (active) return active;
  const request = (async () => {
    // A star VSX does not hold comes back as an empty list.
    const named = await vsx({ view: "api.object", ident: host }, "VSXObject");
    let value = eclipsingBinary(host, named);
    if (!value) {
      const url = new URL("https://exoplanetarchive.ipac.caltech.edu/TAP/sync");
      url.searchParams.set("query", `select top 2 ra,dec,cb_flag,tran_flag from ps where pl_name='${planet.replace(/'/g, "''")}' and default_flag=1`);
      url.searchParams.set("format", "json");
      const rows = await catalog(url, "NASA's Exoplanet Archive is unavailable");
      if (!Array.isArray(rows)) throw new Error("Unexpected Exoplanet Archive reply");
      const row = rows.length === 1 && rows[0] && typeof rows[0] === "object" ? rows[0] as Record<string, unknown> : null;
      if (row && Array.isArray(named) && typeof row.ra === "number" && typeof row.dec === "number") {
        // 3.6 arcseconds: the same star, not a neighbour in the aperture.
        const nearby = await vsx({ view: "api.list", ra: String(row.ra), dec: String(row.dec), radius: "0.001" }, "VSXObjects");
        const records = nearby && typeof nearby === "object" && "VSXObject" in nearby ? nearby.VSXObject : [];
        for (const record of Array.isArray(records) ? records : [records]) value ??= eclipsingBinary(host, record);
      }
      // A transiting planet around both stars has them close to edge-on.
      if (!value && row?.cb_flag === 1 && row.tran_flag === 1) value = { host: planet, type: null, periodDays: null, epoch: null, periodError: null, url: null };
    }
    if (cache.size >= 512) cache.delete(cache.keys().next().value!);
    cache.set(key, { expires: Date.now() + 86_400_000, value });
    return value;
  })();
  pending.set(key, request);
  try { return await request; } finally { pending.delete(key); }
}
