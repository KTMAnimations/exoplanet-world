import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { requireUser } from "@/lib/session";
import { catalogHost } from "@/lib/reference-aids";
import { fetchFinderChart, finderChartImageUrl, finderChartPageUrl, FinderChartServiceError, FinderChartTargetError, nextFinderUrl, resolvePlanetCoordinates, skyViewFinderUrl, type FinderChartSequence } from "@/lib/finder-chart";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

// Public catalog data only. Coalesce requests without caching user/job details.
const charts = new Map<string, { expires: number; result: Promise<FinderChartSequence> }>();

export async function GET(request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    if (!/^[a-f0-9-]{36}$/i.test(id)) throw new Response("Observation not found.", { status: 404 });
    const owned = await query("SELECT id FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!owned.rows.length) throw new Response("Observation not found.", { status: 404 });
    const params = new URL(request.url).searchParams;
    const planet = params.get("planet_name") ?? "";
    const host = catalogHost(planet);
    if (!host || /[\u0000-\u001f\u007f]/.test(host)) throw new Response("Enter the full planet name to load its finder chart.", { status: 422 });
    // The backup must work even when the AAVSO response (including its backup
    // URL) was lost at a gateway, or the chart's image failed after a named lookup.
    const source = params.get("source");
    if (source === "skyview" || source === "aavso" || source === "nextfinder") {
      const coordinates = await resolvePlanetCoordinates(planet.trim(), fetch);
      // Use the verified canonical name even while VSP's API is unavailable.
      const canonicalHost = coordinates.host_name ?? catalogHost(coordinates.planet_name);
      if (!canonicalHost) throw new FinderChartTargetError("The catalog did not return a valid planet name.");
      const location = source === "aavso" ? finderChartPageUrl(canonicalHost)
        : source === "nextfinder" ? nextFinderUrl(canonicalHost, coordinates)
        : skyViewFinderUrl(coordinates);
      return new Response(null, { status: 303, headers: {
        Location: location, "Cache-Control": "private, no-store",
      } });
    }
    const key = planet.trim().toLowerCase();
    let cached = charts.get(key);
    if (!cached || cached.expires <= Date.now()) {
      if (charts.size >= 64) charts.delete(charts.keys().next().value!);
      const result = fetchFinderChart(host, fetch, planet.trim());
      cached = { expires: Date.now() + 60 * 60 * 1000, result };
      charts.set(key, cached);
      void result.catch(() => { if (charts.get(key)?.result === result) charts.delete(key); });
    }
    return NextResponse.json({ ...await cached.result, host, image_url: finderChartImageUrl(planet.trim()) }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    if (error instanceof FinderChartTargetError) return NextResponse.json({ error: error.message }, { status: 422 });
    if (error instanceof FinderChartServiceError) return NextResponse.json({
      error: error.message, code: `${error.service}_unavailable`, atlas_url: error.atlas_url, mast_url: error.mast_url,
    }, { status: 502, headers: { "Cache-Control": "private, no-store" } });
    return NextResponse.json({ error: "Finder chart unavailable. Retry or open AAVSO; you can still review your frames." }, { status: 502 });
  }
}
