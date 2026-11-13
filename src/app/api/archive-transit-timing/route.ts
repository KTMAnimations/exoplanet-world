import { NextResponse } from "next/server";
import { requireUser, assertSameOrigin } from "@/lib/session";
import { planetIdentities } from "@/lib/planet-identity";
import { transitEphemerides } from "@/lib/transit-ephemerides";
import { archiveTransitCoverage, archiveTransitNotes, exoticEphemeris, type ArchiveTransitNote, type ExoticEphemeris } from "@/lib/transit-window";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Run = { id: string; target: string; host?: string; start: string; end: string };
type Planet = { name: string; ephemeris: ExoticEphemeris };
const text = (value: unknown, max: number): value is string =>
  typeof value === "string" && value.trim().length > 0 && value.length <= max && !/[\u0000-\u001f\u007f]/.test(value);

// The transits EXOTIC would predict for a listed target: one planet, or each
// transiting planet of a named host.
async function transitingPlanets(target: string): Promise<Planet[]> {
  const names = (await planetIdentities(target)).map(planet => planet.name).slice(0, 12);
  if (!names.length) return [];
  const rows = await transitEphemerides(names);
  return names.flatMap(name => { const ephemeris = exoticEphemeris(rows, name); return ephemeris ? [{ name, ephemeris }] : []; });
}

export async function POST(request: Request) {
  try {
    await requireUser(); assertSameOrigin(request);
    const body = await request.text();
    if (body.length > 64_000) return NextResponse.json({ error: "Too many observations." }, { status: 413 });
    let runs: unknown;
    try { runs = JSON.parse(body)?.runs; } catch { runs = null; }
    if (!Array.isArray(runs) || runs.length > 60 || !runs.every(run => run && text(run.id, 200) && text(run.target, 80)
      && (run.host === undefined || run.host === null || text(run.host, 80)) && text(run.start, 40) && text(run.end, 40))) {
      return NextResponse.json({ error: "Invalid observations." }, { status: 422 });
    }
    const listed = runs as Run[];
    const names = [...new Set(listed.flatMap(run => [run.target.trim(), run.host?.trim()].filter((name): name is string => Boolean(name))))];
    if (names.length > 40) return NextResponse.json({ error: "Too many targets." }, { status: 422 });
    // A lookup failure leaves that target without notes rather than failing the listing.
    const planets = new Map(await Promise.all(names.map(async name => [name, await transitingPlanets(name).catch(() => [])] as const)));
    const notes: Record<string, ArchiveTransitNote[]> = {};
    for (const run of listed) {
      const target = run.target.trim(), host = run.host?.trim();
      const [name, found] = planets.get(target)?.length || !host ? [target, planets.get(target) ?? []] : [host, planets.get(host) ?? []];
      if (!found.length) continue;
      notes[run.id] = archiveTransitNotes(name, found.map(planet => ({ name: planet.name, coverage: archiveTransitCoverage(run.start, run.end, planet.ephemeris) })));
    }
    return NextResponse.json({ notes }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ notes: {} }, { status: 503, headers: { "Cache-Control": "private, no-store" } });
  }
}
