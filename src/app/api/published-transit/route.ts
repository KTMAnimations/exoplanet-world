import { NextResponse } from "next/server";
import table from "@/data/published-transit-events.json";
import { requireUser } from "@/lib/session";
import { transitEphemerides } from "@/lib/transit-ephemerides";
import { exoticEphemeris, publishedTransit } from "@/lib/transit-window";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

//published transit times for one planet
export async function GET(request: Request) {
  try {
    await requireUser();
    const params = new URL(request.url).searchParams;
    const planet = params.get("planet") ?? "", start = Number(params.get("start")), end = Number(params.get("end"));
    if (!planet || planet.length > 80 || /[\u0000-\u001f\u007f]/.test(planet) || !Number.isFinite(start) || !Number.isFinite(end) || start < 2400000 || end > 2500000 || !(end > start) || end - start > 2) {
      return NextResponse.json({ error: "Invalid light-curve range." }, { status: 422 });
    }
    const events = ((table.planets as Record<string, number[][]>)[planet] ?? [])
      .map(([midpoint, uncertainty]) => ({ midpoint: midpoint + table.offset, uncertainty }))
      .filter(event => event.midpoint >= start && event.midpoint <= end);
    //prefer event forecast over nasa rows
    const rows = events.length ? [] : await transitEphemerides([planet]).catch(() => []);
    const ephemeris = exoticEphemeris(rows, planet), transit = publishedTransit(ephemeris, start, end);
    const paired = transit?.missed ? { midpoint: transit.mid, uncertainty: transit.uncertainty, inside: transit.inside, searched: transit.searched,
      period: transit.published.period, periodUncertainty: transit.published.periodError, reference: transit.published.reference,
      url: transit.published.url ?? null, periodReference: ephemeris!.periodReference ?? null, tranmidReference: ephemeris!.tranmidReference ?? null } : null;
    const verifiedEphemeris = ephemeris?.published === undefined ? ephemeris : null;
    return NextResponse.json({ events, source: table.source, paired, verifiedEphemeris }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not read published transit times." }, { status: 502 });
  }
}
