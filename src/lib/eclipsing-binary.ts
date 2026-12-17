import { catalogHost } from "./reference-aids.ts";

/** A planet host that AAVSO's Variable Star Index (VSX) records as an eclipsing binary. */
export type EclipsingBinary = { host: string; type: string; periodDays: number | null; url: string | null };

// VSX eclipsing classes. "EP" is a planet's own transit and "ELL" an
// ellipsoidal binary without eclipses, so neither marks a stellar eclipse.
const ECLIPSING = new Set(["E", "EA", "EB", "EW", "EC", "ED", "ESD"]);

/** Reads one VSX `api.object` record. VSX joins a star's types with "+", adds a
 * subtype after "/", and marks doubt with ":" or "|" alternatives; a doubtful
 * type never counts, because "EA|EP" is a dip VSX could not tell from a transit. */
export function eclipsingBinary(host: string, record: unknown): EclipsingBinary | null {
  if (!record || typeof record !== "object" || Array.isArray(record)) return null;
  const { VariabilityType: type, Period: period, OID: oid } = record as Record<string, unknown>;
  if (typeof type !== "string" || type.length > 60) return null;
  const types = type.split("+").map(part => part.trim());
  const eclipsing = types.map(part => !/[|:]/.test(part) && ECLIPSING.has(part.split("/")[0].trim().toUpperCase()));
  if (!eclipsing.includes(true)) return null;
  // VSX gives one period, for the type it lists first.
  const days = typeof period === "string" || typeof period === "number" ? Number(period) : NaN;
  return {
    host, type: type.trim(), periodDays: eclipsing[0] && Number.isFinite(days) && days > 0 ? days : null,
    url: typeof oid === "string" && /^\d{1,12}$/.test(oid) ? `https://vsx.aavso.org/index.php?view=detail.top&oid=${oid}` : null,
  };
}

/** The sentence the results card shows for a host with stellar eclipses. */
export function eclipsingBinaryNote(binary: EclipsingBinary): string {
  const days = binary.periodDays;
  const every = !days ? "" : days < 2 ? ` every ${(days * 24).toFixed(1)} hours` : ` every ${days.toFixed(2)} days`;
  return `${binary.host} is an eclipsing binary: its two stars pass in front of each other${every}, so a dip here may be a stellar eclipse, which EXOTIC does not fit.`;
}

const cache = new Map<string, { expires: number; value: EclipsingBinary | null }>();
const pending = new Map<string, Promise<EclipsingBinary | null>>();

/** Looks up a planet's host star in VSX. Throws when VSX cannot be read, so an outage is never cached as "not a binary". */
export async function hostEclipsingBinary(planetName: string): Promise<EclipsingBinary | null> {
  const host = catalogHost(planetName);
  if (!host) return null;
  const key = host.toLowerCase().replace(/[\s_-]+/g, "");
  const saved = cache.get(key);
  if (saved && saved.expires > Date.now()) return saved.value;
  const active = pending.get(key);
  if (active) return active;
  const request = (async () => {
    const url = new URL("https://vsx.aavso.org/index.php");
    url.searchParams.set("view", "api.object"); url.searchParams.set("ident", host); url.searchParams.set("format", "json");
    const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(10_000) });
    if (!response.ok) throw new Error("AAVSO's variable star index is unavailable");
    const body: unknown = await response.json();
    // A star VSX does not hold comes back as an empty record.
    if (!body || typeof body !== "object" || !("VSXObject" in body)) throw new Error("Unexpected variable star index reply");
    const value = eclipsingBinary(host, body.VSXObject);
    if (cache.size >= 512) cache.delete(cache.keys().next().value!);
    cache.set(key, { expires: Date.now() + 86_400_000, value });
    return value;
  })();
  pending.set(key, request);
  try { return await request; } finally { pending.delete(key); }
}
