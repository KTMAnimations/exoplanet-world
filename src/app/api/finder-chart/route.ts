import { NextResponse } from "next/server";
import { requireUser } from "@/lib/session";
import { catalogHost } from "@/lib/reference-aids";
import { cachedFinderChart, finderChartImageUrl, FinderChartServiceError, FinderChartTargetError } from "@/lib/finder-chart";
import { finderChartImage } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

// A rendered chart of public catalog data. It is not tied to an observation so
// browser-run reviews, whose observations stay on the device, can show it too.
export async function GET(request: Request) {
  try {
    await requireUser();
    const params = new URL(request.url).searchParams;
    const planet = (params.get("planet_name") ?? "").trim();
    const host = catalogHost(planet);
    if (!host) {
      throw new Response("Enter the full planet name to load its finder chart.", { status: 422 });
    }
    if (params.get("format") === "metadata") {
      return NextResponse.json({ ...await cachedFinderChart(host, fetch, planet), host, image_url: finderChartImageUrl(planet) },
        { headers: { "Cache-Control": "private, max-age=3600" } });
    }
    const image = await finderChartImage(planet, params.get("orientation"), params.get("field"));
    return new Response(image, { headers: {
      "Content-Type": "image/png", "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
    } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers: { "Cache-Control": "private, no-store" } });
    if (error instanceof FinderChartTargetError) return NextResponse.json({ error: error.message }, { status: 422 });
    if (error instanceof FinderChartServiceError) return NextResponse.json({
      error: error.message, code: `${error.service}_unavailable`, atlas_url: error.atlas_url, mast_url: error.mast_url,
    }, { status: 502, headers: { "Cache-Control": "private, no-store" } });
    return NextResponse.json({ error: "Finder chart unavailable. Try again." }, { status: 502, headers: { "Cache-Control": "private, no-store" } });
  }
}
