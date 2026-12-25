export type FinderChart = {
  host: string;
  chart_id: string;
  image_url: string;
  atlas_url?: string;
  mast_url?: string;
};

type SkyCoordinates = { ra: number; dec: number };
type CatalogCoordinates = SkyCoordinates & { planet_name: string; host_name?: string };

//ignore formatting when matching catalog names
export function planetCatalogKey(name: string): string {
  return name.trim().toLowerCase().replace(/[\u2010-\u2015]/g, "-")
    .replace(/([jb]\d{4,}(?:\.\d+)?)-(?=\d)/g, "$1−")
    .replace(/^(bd|cd|cpd)\s*-\s*(?=\d)/, "$1−")
    .replace(/[\s_\-]/g, "");
}

export class FinderChartTargetError extends Error {}

export class FinderChartServiceError extends Error {
  service: "aavso" | "nasa";
  atlas_url?: string;
  mast_url?: string;

  constructor(service: "aavso" | "nasa") {
    super(service === "aavso"
      ? "AAVSO finder chart unavailable. Try again."
      : "NASA target coordinates unavailable. Try again.");
    this.service = service;
  }
}

export function finderChartBackupUrl(jobId: string, planetName: string): string {
  return `/api/jobs/${encodeURIComponent(jobId)}/chart?${new URLSearchParams({ planet_name: planetName, source: "skyview" })}`;
}

//draw chart from sequence over dss2
export function finderChartImageUrl(planetName: string): string {
  return `/api/finder-chart?${new URLSearchParams({ planet_name: planetName })}`;
}

export function finderChartOpenUrl(jobId: string, planetName: string): string {
  return `/api/jobs/${encodeURIComponent(jobId)}/chart?${new URLSearchParams({ planet_name: planetName, source: "aavso" })}`;
}

export function nextFinderOpenUrl(jobId: string, planetName: string): string {
  return `/api/jobs/${encodeURIComponent(jobId)}/chart?${new URLSearchParams({ planet_name: planetName, source: "nextfinder" })}`;
}

//nextfinder opens same field and magnitude
export function nextFinderUrl(host: string, coordinates?: SkyCoordinates): string {
  const params = new URLSearchParams({ target: host.trim(), fov: (56.44 / 60).toFixed(6), mag: "15" });
  if (coordinates) {
    coordinateString(coordinates.ra, true);
    coordinateString(coordinates.dec);
    const ra = coordinates.ra.toFixed(6), dec = coordinates.dec.toFixed(6);
    for (const [key, value] of [["ra", ra], ["dec", dec], ["target_ra", ra], ["target_dec", dec]]) params.set(key, value);
  }
  return `https://arbiter.nextastro.org/toolkit/star-chart?${params}`;
}

export async function readFinderChartPayload(response: Response): Promise<FinderChart & { error?: string; code?: string }> {
  const unavailable = new FinderChartServiceError("aavso").message;
  const fallback = response.status === 401 ? "Sign in to load the finder chart."
    : response.status === 403 ? "Finder chart access denied." : unavailable;
  let payload;
  try {
    payload = await response.json();
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) throw new Error("Invalid chart response");
  } catch {
    //gateways may return html errors
    throw new Error(fallback);
  }
  if (response.status >= 500) {
    payload.error = payload.code === "nasa_unavailable" ? new FinderChartServiceError("nasa").message : unavailable;
  }
  return payload;
}

const chartParameters = (host: string) => new URLSearchParams({
  star: host, scale: "D", orientation: "CCD", fov: "56.44", maglimit: "15",
  resolution: "150", north: "down", east: "left",
});

export function finderChartPageUrl(host: string): string {
  return `https://apps.aavso.org/vsp/?${chartParameters(host)}`;
}

//direct portal link survives chart failures
export function mastFinderUrl(host: string, coordinates?: SkyCoordinates): string {
  if (coordinates) {
    coordinateString(coordinates.ra, true);
    coordinateString(coordinates.dec);
  }
  const inputText = coordinates ? `${coordinates.ra} ${coordinates.dec} r=1m` : `${host.trim()} r=1m`;
  return `https://mast.stsci.edu/portal/Mashup/Clients/Mast/Portal.html?${new URLSearchParams({
    searchQuery: JSON.stringify({ service: "CAOMDB", inputText }),
  })}`;
}

//dss image centered on verified coordinates
export function skyViewFinderUrl(coordinates: SkyCoordinates): string {
  const position = `${coordinateString(coordinates.ra, true)},${coordinateString(coordinates.dec)}`;
  return `https://skyview.gsfc.nasa.gov/cgi-bin/images?${new URLSearchParams({
    Survey: "DSS2 Red", Position: position, Coordinates: "J2000",
    Size: (56.44 / 60).toFixed(6), Pixels: "900", Scaling: "Log", Return: "GIF",
    Draw: "color yellow,thick 2,circle 0 0 18",
  })}`;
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

export type FinderChartSequence = Omit<FinderChart, "image_url">;

export function normalizeFinderChart(payload: unknown, host: string): FinderChartSequence {
  if (!payload || typeof payload !== "object") throw new Error("AAVSO did not return a finder chart.");
  const chart = payload as { chartid?: unknown };
  if (typeof chart.chartid !== "string" || !/^[A-Za-z0-9-]{1,40}$/.test(chart.chartid)) {
    throw new Error("AAVSO did not return a finder chart for this target.");
  }
  return { host, chart_id: chart.chartid };
}

//tap condition matching any name spacing
export function planetNameCondition(planetName: string): string {
  //strict key check keeps stars distinct
  const name = planetCatalogKey(planetName).replaceAll("−", "").replaceAll("'", "''");
  return `lower(replace(replace(replace(pl_name,'-',''),' ',''),'_','')) = '${name}'`;
}

export function planetCoordinatesUrl(planetName: string): string {
  const url = new URL("https://exoplanetarchive.ipac.caltech.edu/TAP/sync");
  url.search = new URLSearchParams({ query: `select pl_name,hostname,ra,dec from pscomppars where ${planetNameCondition(planetName)}`, format: "json" }).toString();
  return url.href;
}

export async function resolvePlanetCoordinates(planetName: string, fetcher: typeof fetch = fetch, signal = AbortSignal.timeout(20_000)): Promise<CatalogCoordinates> {
  const unavailable = () => new FinderChartServiceError("nasa");
  const missing = () => new FinderChartTargetError("No unique catalog coordinates found. Check the planet name.");
  async function request(url: string) {
    try {
      const response = await fetcher(url, { cache: "no-store", signal });
      if (!response.ok) throw unavailable();
      return await response.json();
    } catch {
      throw unavailable();
    }
  }
  async function coordinates(name: string) {
    const rows = await request(planetCoordinatesUrl(name));
    if (!Array.isArray(rows)) throw unavailable();
    if (!rows.length) return null;
    if (rows.length !== 1) throw missing();
    const row = rows[0];
    if (!row || typeof row.pl_name !== "string" || planetCatalogKey(row.pl_name) !== planetCatalogKey(name)
      || !Number.isFinite(row.ra) || row.ra < 0 || row.ra >= 360 || !Number.isFinite(row.dec) || Math.abs(row.dec) > 90) throw unavailable();
    return { ra: row.ra as number, dec: row.dec as number, planet_name: row.pl_name as string, ...(typeof row.hostname === "string" && row.hostname.trim() ? { host_name: row.hostname } : {}) };
  }
  const direct = await coordinates(planetName);
  if (direct) return direct;
  const aliasUrl = new URL("https://exoplanetarchive.ipac.caltech.edu/cgi-bin/Lookup/nph-aliaslookup.py");
  //nasa alias lookup rejects compact hatp prefix
  const aliasName = planetName.trim().replace(/^hat[\s_-]*p[\s_-]*(?=\d)/i, "HAT-P-");
  aliasUrl.searchParams.set("objname", aliasName);
  const aliases = await request(aliasUrl.href);
  if (aliases?.manifest?.lookup_status === "System Not Found") throw missing();
  const planets = aliases?.system?.objects?.planet_set?.planets;
  if (aliases?.manifest?.lookup_status !== "OK" || !planets || typeof planets !== "object" || Array.isArray(planets)) throw unavailable();
  //accept only aliases tied to one planet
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

//cache public chart lookups, retry outages immediately
const chartsByFetcher = new WeakMap<typeof fetch, Map<string, { expires: number; result: Promise<FinderChartSequence> }>>();
export function cachedFinderChart(host: string, fetcher: typeof fetch, planet: string) {
  const charts = chartsByFetcher.get(fetcher) ?? new Map<string, { expires: number; result: Promise<FinderChartSequence> }>();
  chartsByFetcher.set(fetcher, charts);
  const key = planet.toLowerCase();
  const cached = charts.get(key);
  if (cached && cached.expires > Date.now()) return cached.result;
  if (charts.size >= 64) charts.delete(charts.keys().next().value!);
  const result = fetchFinderChart(host, fetcher, planet);
  charts.set(key, { expires: Date.now() + 60 * 60 * 1000, result });
  void result.catch(() => { if (charts.get(key)?.result === result) charts.delete(key); });
  return result;
}

export async function fetchFinderChart(host: string, fetcher: typeof fetch = fetch, planetName?: string): Promise<FinderChartSequence> {
  const signal = AbortSignal.timeout(30_000);
  let coordinates: CatalogCoordinates | null = null;
  async function request(url: string) {
    try { return await fetcher(url, { cache: "no-store", signal }); }
    catch { throw new FinderChartServiceError("aavso"); }
  }
  try {
    let response = await request(finderChartApiUrl(host));
    //some hosts like k2-31 missing from vsx
    if (response.status === 400 && planetName) {
      coordinates = await resolvePlanetCoordinates(planetName, fetcher, signal);
      const canonicalHost = coordinates.host_name ?? coordinates.planet_name.replace(/ [b-z]$/, "").replace(/\.\d{2}$/, "");
      //named charts may already exist at aavso
      if (canonicalHost !== coordinates.planet_name && canonicalHost !== host) {
        response = await request(finderChartApiUrl(canonicalHost));
      }
      if (!response.ok) response = await request(finderChartApiUrl(host, coordinates));
    }
    if (!response.ok) throw new FinderChartServiceError("aavso");
    let chart: FinderChartSequence;
    try { chart = normalizeFinderChart(await response.json(), host); }
    catch { throw new FinderChartServiceError("aavso"); }
    return coordinates ? { ...chart, atlas_url: skyViewFinderUrl(coordinates), mast_url: mastFinderUrl(host, coordinates) } : chart;
  } catch (error) {
    if (error instanceof FinderChartServiceError && error.service === "aavso") {
      //give fallback lookup its own budget
      if (!coordinates && planetName) {
        coordinates = await resolvePlanetCoordinates(planetName, fetcher, AbortSignal.timeout(5_000)).catch(() => null);
      }
      if (coordinates) {
        error.atlas_url = skyViewFinderUrl(coordinates);
        error.mast_url = mastFinderUrl(host, coordinates);
      }
    }
    throw error;
  }
}
