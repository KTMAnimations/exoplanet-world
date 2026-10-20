import { planetCatalogKey } from "@/lib/finder-chart";
import { catalogHost } from "@/lib/reference-aids";
import catalogSnapshot from "@/data/nasa-planet-names.json";

export type PlanetIdentity = { name: string; aliases: string[]; hosts: string[] };
const cache = new Map<string, { expires: number; value: PlanetIdentity[] }>();
const pending = new Map<string, Promise<PlanetIdentity[]>>();
let activeRequests = 0;
const waiting: (() => void)[] = [];
async function acquire() {
  if (activeRequests >= 4) await new Promise<void>(resolve => waiting.push(resolve));
  else activeRequests++;
}
function release() {
  const next = waiting.shift();
  if (next) next(); else activeRequests--;
}

function snapshotIdentities(name: string): PlanetIdentity[] {
  const age = Date.now() - Date.parse(catalogSnapshot.retrieved);
  if (!Number.isFinite(age) || age < 0 || age > 30 * 86_400_000) throw new Error("Saved NASA catalog is too old");
  const fullPlanet = Boolean(catalogHost(name));
  const matches = catalogSnapshot.planets.filter(([planet, host]) => planetCatalogKey(fullPlanet ? planet : host) === planetCatalogKey(name));
  if (!matches.length || fullPlanet && matches.length !== 1) throw new Error("Target identity is missing or ambiguous");
  // A host may have several planets; return every one for the user to choose.
  return matches.map(([planet, host]) => ({ name: planet, aliases: [planet], hosts: [host] }));
}

// Formatting is not identity. Every returned alias must belong to exactly one
// planet in NASA's response; never adopt the first planet of a matched system.
export async function planetIdentities(name: string): Promise<PlanetIdentity[]> {
  const key = `${catalogHost(name) ? "planet" : "host"}:${planetCatalogKey(name)}`;
  const saved = cache.get(key);
  if (saved && saved.expires > Date.now()) return saved.value;
  const active = pending.get(key);
  if (active) return active;
  const request = (async () => {
    await acquire();
    try {
      const url = new URL("https://exoplanetarchive.ipac.caltech.edu/cgi-bin/Lookup/nph-aliaslookup.py");
      url.searchParams.set("objname", name.trim().replace(/^hat[\s_-]*p[\s_-]*(?=\d)/i, "HAT-P-"));
      let data;
      try {
        const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(10_000) });
        if (!response.ok) throw new Error("NASA alias lookup unavailable");
        data = await response.json();
      } catch {
        const identities = snapshotIdentities(name);
        if (cache.size >= 512) cache.delete(cache.keys().next().value!);
        cache.set(key, { expires: Date.now() + 300_000, value: identities });
        return identities;
      }
      const entries = data?.system?.objects?.planet_set?.planets;
      if (data?.manifest?.lookup_status !== "OK" || !entries || typeof entries !== "object" || Array.isArray(entries)) throw new Error("NASA did not verify the target identity");
      const fullPlanet = Boolean(catalogHost(name));
      const identities: PlanetIdentity[] = Object.values(entries).flatMap(entry => {
        const set = (entry as { alias_set?: { default_name?: unknown; aliases?: unknown } })?.alias_set;
        if (typeof set?.default_name !== "string" || !Array.isArray(set.aliases) || !set.aliases.every(alias => typeof alias === "string")) return [];
        const aliases = [...new Set([set.default_name, ...set.aliases])];
        const hosts = [...new Set(aliases.map(catalogHost).filter((host): host is string => Boolean(host)))];
        const candidates = fullPlanet ? aliases : hosts;
        return candidates.some(alias => planetCatalogKey(alias) === planetCatalogKey(name)) ? [{ name: set.default_name, aliases, hosts }] : [];
      });
      if (!identities.length || fullPlanet && identities.length !== 1) throw new Error("Target identity is missing or ambiguous");
      // A formatting collision across different planets is never a verified alias.
      const owners = new Map<string, string>();
      for (const identity of identities) for (const alias of identity.aliases) {
        const aliasKey = planetCatalogKey(alias);
        if (owners.has(aliasKey) && owners.get(aliasKey) !== identity.name) throw new Error("Ambiguous planet alias");
        owners.set(aliasKey, identity.name);
      }
      if (cache.size >= 512) cache.delete(cache.keys().next().value!);
      cache.set(key, { expires: Date.now() + 86_400_000, value: identities });
      return identities;
    } finally { release(); }
  })();
  pending.set(key, request);
  try { return await request; } finally { pending.delete(key); }
}
