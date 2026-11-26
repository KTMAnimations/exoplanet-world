import "server-only";
import { planetCatalogKey, planetNameCondition } from "./finder-chart.ts";
import { planetIdentities } from "./planet-identity";
import { nasaPlanetId, nasaPlanetLinks, PLANET_FACT_COLUMNS, planetFactsFromRow, type PlanetFacts } from "./planet-fact-text.ts";

const ARCHIVE = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync";
const NASA_CATALOG = "https://science.nasa.gov/wp-json/wp/v2/exoplanet";
const WAIT = 4000, LINKS_WAIT = 2500, MAX_BYTES = 65_536;
const DAY = 86_400_000;
const cache = new Map<string, { expires: number; value: PlanetFacts | null }>();
const pending = new Map<string, Promise<PlanetFacts | null>>();

/** JSON from a public catalog, refused when it is slow or larger than a planet's row could be. */
export async function catalogJson(url: URL, wait: number): Promise<unknown> {
  const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(wait) });
  if (!response.ok || !response.body) throw new Error("Catalog unavailable");
  if (Number(response.headers.get("content-length") ?? 0) > MAX_BYTES) throw new Error("Catalog reply too large");
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let text = "", size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MAX_BYTES) { void reader.cancel().catch(() => {}); throw new Error("Catalog reply too large"); }
    text += decoder.decode(value, { stream: true });
  }
  return JSON.parse(text + decoder.decode());
}

/** The one composite row whose name is `expected` under the catalog key, or null when the archive has none. */
async function archiveRow(condition: string, expected: string): Promise<PlanetFacts | null> {
  const url = new URL(ARCHIVE);
  url.search = new URLSearchParams({ query: `select ${PLANET_FACT_COLUMNS.join(",")} from pscomppars where ${condition}`, format: "json" }).toString();
  const rows = await catalogJson(url, WAIT);
  if (!Array.isArray(rows)) throw new Error("Unexpected catalog reply");
  if (rows.length !== 1) return null;
  const facts = planetFactsFromRow(rows[0]);
  return facts && planetCatalogKey(facts.name) === planetCatalogKey(expected) ? facts : null;
}

async function lookup(name: string): Promise<{ value: PlanetFacts | null; keep: number }> {
  let facts = await archiveRow(planetNameCondition(name), name);
  if (!facts) {
    // The gallery may hold a TOI or host-star name. NASA's alias service names the planet; a host with several planets names none.
    let identities;
    try { identities = await planetIdentities(name); } catch { return { value: null, keep: DAY / 24 }; }
    if (identities.length !== 1 || planetCatalogKey(identities[0].name) === planetCatalogKey(name)) return { value: null, keep: DAY / 24 };
    facts = await archiveRow(`pl_name = '${identities[0].name.replace(/'/g, "''")}'`, identities[0].name);
    if (!facts) return { value: null, keep: DAY / 24 };
  }
  // NASA's catalog and Eyes links are added only when NASA lists the planet. Without them the facts still show.
  try {
    const url = new URL(NASA_CATALOG);
    url.search = new URLSearchParams({ exo_id: nasaPlanetId(facts.name), _fields: "link,acf.exo_id" }).toString();
    return { value: { ...facts, ...nasaPlanetLinks(facts.name, await catalogJson(url, LINKS_WAIT)) }, keep: DAY };
  } catch {
    return { value: facts, keep: DAY / 24 };
  }
}

/**
 * Facts about a planet from the NASA Exoplanet Archive composite table, or null when
 * the archive does not know the name, is slow or fails. Never throws. A reply that
 * arrives after the wait is still saved for the next request.
 */
export async function planetFacts(name: string): Promise<PlanetFacts | null> {
  try {
    if (typeof name !== "string" || !name.trim() || name.length > 80 || /[\u0000-\u001f\u007f/\\]/.test(name)) return null;
    const key = planetCatalogKey(name.normalize("NFKC"));
    const saved = cache.get(key);
    if (saved && saved.expires > Date.now()) return saved.value;
    let request = pending.get(key);
    if (!request) {
      request = lookup(name.normalize("NFKC").trim()).catch(() => ({ value: null, keep: 300_000 })).then(({ value, keep }) => {
        if (cache.size >= 512) cache.delete(cache.keys().next().value!);
        cache.set(key, { expires: Date.now() + keep, value });
        return value;
      }).finally(() => { pending.delete(key); });
      pending.set(key, request);
    }
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      return await Promise.race([request, new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), WAIT); })]);
    } finally { clearTimeout(timer); }
  } catch {
    return null;
  }
}
