import { planetCatalogKey } from "@/lib/finder-chart";
import { catalogHost } from "@/lib/reference-aids";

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
      const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(10_000) });
      if (!response.ok) throw new Error("NASA alias lookup unavailable");
      const data = await response.json();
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
