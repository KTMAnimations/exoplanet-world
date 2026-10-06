export type FinderChart = {
  host: string;
  chart_id: string;
  image_url: string;
  chart_url: string;
};

type SkyCoordinates = { ra: number; dec: number };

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
  const name = planetName.trim().toLowerCase().replaceAll("'", "''");
  url.search = new URLSearchParams({ query: `select ra,dec from pscomppars where lower(pl_name) = '${name}'`, format: "json" }).toString();
  return url.href;
}

export async function fetchFinderChart(host: string, fetcher: typeof fetch = fetch, planetName?: string): Promise<FinderChart> {
  const signal = AbortSignal.timeout(30_000);
  let response = await fetcher(finderChartApiUrl(host), { cache: "no-store", signal });
  // Some real exoplanet hosts (e.g. K2-31) are absent from VSX. Resolve the
  // chosen planet in NASA's catalog, never a guessed suffix or FITS pointing.
  if (response.status === 400 && planetName) {
    const catalog = await fetcher(planetCoordinatesUrl(planetName), { cache: "no-store", signal });
    if (!catalog.ok) throw new Error("Could not load the target coordinates from NASA. Retry or open AAVSO.");
    const rows = await catalog.json() as SkyCoordinates[];
    const coordinates = Array.isArray(rows) ? rows[0] : null;
    if (!coordinates || !Number.isFinite(coordinates.ra) || !Number.isFinite(coordinates.dec)) {
      throw new Error("No catalog coordinates found. Check the full planet name or open AAVSO.");
    }
    response = await fetcher(finderChartApiUrl(host, coordinates), { cache: "no-store", signal });
  }
  if (!response.ok) throw new Error("AAVSO could not load this finder chart. Try again or open AAVSO.");
  return normalizeFinderChart(await response.json(), host);
}
