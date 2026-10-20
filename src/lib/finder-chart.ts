export type FinderChart = {
  host: string;
  chart_id: string;
  image_url: string;
  chart_url: string;
};

type SkyCoordinates = { ra: number; dec: number };
type CatalogCoordinates = SkyCoordinates & { planet_name: string };

// Ignore formatting only, retaining digits, component letters, planet suffixes,
// decimal points and coordinate signs. A unique catalog match is still required.
export function planetCatalogKey(name: string): string {
  return name.trim().toLowerCase().replace(/[\u2010-\u2015]/g, "-")
    .replace(/([jb]\d{4,}(?:\.\d+)?)-(?=\d)/g, "$1−")
    .replace(/^(bd|cd|cpd)\s*-\s*(?=\d)/, "$1−")
    .replace(/[\s_\-]/g, "");
}

export class FinderChartTargetError extends Error {}

const chartParameters = (host: string) => new URLSearchParams({
  star: host, scale: "D", orientation: "CCD", fov: "56.44", maglimit: "15",
  resolution: "150", north: "down", east: "left",
});

export function finderChartPageUrl(host: string): string {
  return `https://apps.aavso.org/vsp/?${chartParameters(host)}`;
}

export function coordinateString(degrees: number, rightAscension = false): string {
  if (!Number.isFinite(degrees) || (rightAscension ? degrees < 0 || degrees >= 360 : Math.abs(degrees) > 90)) {
    throw new Error("The catalog returned invalid sky coordinates.");
  }
  let ticks = Math.round(Math.abs(degrees) * (rightAscension ? 240 : 3600) * 100);
  if (rightAscension) ticks %= 24 * 3600 * 100;
  const major = Math.floor(ticks / 360000);
  const minute = Math.floor(ticks % 360000 / 6000);
  const second = (ticks % 6000 / 100).toFixed(2).padStart(5, "0");
  return `${rightAscension ? "" : degrees < 0 ? "-" : "+"}${String(major).padStart(2, "0")}:${String(minute).padStart(2, "0")}:${second}`;
}

export function finderChartApiUrl(host: string, coordinates?: SkyCoordinates): string {
  const params = chartParameters(host);
  if (coordinates) {
    params.delete("star");
    params.set("ra", coordinateString(coordinates.ra, true));
    params.set("dec", coordinateString(coordinates.dec));
    params.set("title", host);
  }
  params.set("format", "json");
  return `https://apps.aavso.org/vsp/api/chart/?${params}`;
}

export function normalizeFinderChart(payload: unknown, host: string): FinderChart {
  if (!payload || typeof payload !== "object") throw new Error("AAVSO did not return a finder chart.");
  const chart = payload as { image_uri?: unknown; chartid?: unknown };
  if (typeof chart.image_uri !== "string" || typeof chart.chartid !== "string" || !/^[A-Za-z0-9-]{1,40}$/.test(chart.chartid)) {
    throw new Error("AAVSO did not return a finder chart for this target.");
  }
  const image = new URL(chart.image_uri);
  if (image.protocol !== "https:" || image.hostname !== "apps.aavso.org" || image.port || image.username || image.password
    || !/^\/vsp\/chart\/[A-Za-z0-9-]+\.png$/.test(image.pathname)) {
    throw new Error("AAVSO returned an unsupported chart image.");
  }
  return { host, chart_id: chart.chartid, image_url: image.href, chart_url: image.href };
}

export function planetCoordinatesUrl(planetName: string): string {
  const url = new URL("https://exoplanetarchive.ipac.caltech.edu/TAP/sync");
  // TAP's broad formatting search is checked against the stricter key above,
  // so dropping a coordinate's minus sign can never identify a different star.
  const name = planetCatalogKey(planetName).replaceAll("−", "").replaceAll("'", "''");
  url.search = new URLSearchParams({ query: `select pl_name,ra,dec from pscomppars where lower(replace(replace(replace(pl_name,'-',''),' ',''),'_','')) = '${name}'`, format: "json" }).toString();
  return url.href;
}

export async function resolvePlanetCoordinates(planetName: string, fetcher: typeof fetch = fetch, signal = AbortSignal.timeout(20_000)): Promise<CatalogCoordinates> {
  const unavailable = () => new Error("Could not load the target coordinates from NASA. Retry or open AAVSO.");
  const missing = () => new FinderChartTargetError("No unique catalog coordinates found. Check the full planet name, including its spelling and planet suffix, or open AAVSO.");
  async function request(url: string) {
    const response = await fetcher(url, { cache: "no-store", signal });
    if (!response.ok) throw unavailable();
    return response.json();
  }
  async function coordinates(name: string) {
    const rows = await request(planetCoordinatesUrl(name));
    if (!Array.isArray(rows)) throw unavailable();
    if (!rows.length) return null;
    if (rows.length !== 1) throw missing();
    const row = rows[0];
    if (!row || typeof row.pl_name !== "string" || planetCatalogKey(row.pl_name) !== planetCatalogKey(name)
      || !Number.isFinite(row.ra) || row.ra < 0 || row.ra >= 360 || !Number.isFinite(row.dec) || Math.abs(row.dec) > 90) throw unavailable();
    return { ra: row.ra as number, dec: row.dec as number, planet_name: row.pl_name as string };
  }
  const direct = await coordinates(planetName);
  if (direct) return direct;
  const aliasUrl = new URL("https://exoplanetarchive.ipac.caltech.edu/cgi-bin/Lookup/nph-aliaslookup.py");
  aliasUrl.searchParams.set("objname", planetName.trim());
  const aliases = await request(aliasUrl.href);
  if (aliases?.manifest?.lookup_status === "System Not Found") throw missing();
  const planets = aliases?.system?.objects?.planet_set?.planets;
  if (aliases?.manifest?.lookup_status !== "OK" || !planets || typeof planets !== "object" || Array.isArray(planets)) throw unavailable();
  // Accept only an alias explicitly attached to one planet, never a system's
  // first planet or a guessed suffix (including in multi-planet systems).
  const matches = Object.values(planets).filter((planet): planet is { alias_set: { default_name: string; aliases: string[] } } => {
    if (!planet || typeof planet !== "object" || !("alias_set" in planet)) return false;
    const set = planet.alias_set as { default_name?: unknown; aliases?: unknown } | null;
    return !!set && typeof set.default_name === "string" && Array.isArray(set.aliases)
      && set.aliases.some(alias => typeof alias === "string" && planetCatalogKey(alias) === planetCatalogKey(planetName));
  });
  if (matches.length !== 1) throw missing();
  const resolved = await coordinates(matches[0].alias_set.default_name);
  if (!resolved) throw missing();
  return resolved;
}

export async function fetchFinderChart(host: string, fetcher: typeof fetch = fetch, planetName?: string): Promise<FinderChart> {
  const signal = AbortSignal.timeout(30_000);
  let response = await fetcher(finderChartApiUrl(host), { cache: "no-store", signal });
  // Some real exoplanet hosts (e.g. K2-31) are absent from VSX. Resolve the
  // chosen planet in NASA's catalog, never a guessed suffix or FITS pointing.
  if (response.status === 400 && planetName) {
    const coordinates = await resolvePlanetCoordinates(planetName, fetcher, signal);
    const canonicalHost = coordinates.planet_name.replace(/ [b-z]$/, "");
    // Named charts may already exist at AAVSO even when generating a new
    // coordinate chart is slow. Use only the host verified by NASA's planet row.
    if (canonicalHost !== coordinates.planet_name && canonicalHost !== host) {
      response = await fetcher(finderChartApiUrl(canonicalHost), { cache: "no-store", signal });
    }
    if (!response.ok) response = await fetcher(finderChartApiUrl(host, coordinates), { cache: "no-store", signal });
  }
  if (!response.ok) throw new Error("AAVSO could not load this finder chart. Try again or open AAVSO.");
  return normalizeFinderChart(await response.json(), host);
}
