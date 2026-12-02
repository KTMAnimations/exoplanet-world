import { NextResponse } from "next/server";
import table from "@/data/published-transit-events.json";
import { requireUser } from "@/lib/session";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** Published per-transit forecasts for one planet that fall inside a light curve (BJD_TDB). */
export async function GET(request: Request) {
  try {
    await requireUser();
    const params = new URL(request.url).searchParams;
    const planet = params.get("planet") ?? "", start = Number(params.get("start")), end = Number(params.get("end"));
    if (!planet || planet.length > 80 || !Number.isFinite(start) || !Number.isFinite(end) || start < 2400000 || end > 2500000 || !(end > start) || end - start > 2) {
      return NextResponse.json({ error: "Invalid light-curve range." }, { status: 422 });
    }
    const events = ((table.planets as Record<string, number[][]>)[planet] ?? [])
      .map(([midpoint, uncertainty]) => ({ midpoint: midpoint + table.offset, uncertainty }))
      .filter(event => event.midpoint >= start && event.midpoint <= end);
    return NextResponse.json({ events, source: table.source }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not read published transit times." }, { status: 502 });
  }
}
