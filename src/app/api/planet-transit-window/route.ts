import { NextResponse } from "next/server";
import { requireUser, assertSameOrigin } from "@/lib/session";
import { planetIdentities } from "@/lib/planet-identity";
import { catalogHost } from "@/lib/reference-aids";
import { transitEphemerides } from "@/lib/transit-ephemerides";
import { exoticEphemeris, matchTransitWindow } from "@/lib/transit-window";
import { recommendPlanet, targetMetadataKeys } from "@/lib/planet-recommendation";
import { publishedTransitEvents } from "@/lib/published-transit-events";
import { requireLocalDevice } from "@/lib/local-runner-server";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function POST(request: Request) {
  try {
    if (request.headers.has("authorization")) await requireLocalDevice(request);
    else { await requireUser(); assertSameOrigin(request); }
    if (Number(request.headers.get("content-length")) > 512_000) return NextResponse.json({ error: "Too many frame times." }, { status: 413 });
    const text = await request.text();
    if (text.length > 512_000) return NextResponse.json({ error: "Too many frame times." }, { status: 413 });
    const body = JSON.parse(text);
    if (typeof body.name !== "string" || !body.name.trim() || body.name.length > 80 || /[\u0000-\u001f\u007f/\\]/.test(body.name)
      || !Array.isArray(body.times) || body.times.length > 10000 || body.times.some((time: unknown) => typeof time !== "string" || time.length > 40)) {
      return NextResponse.json({ error: "Invalid observation timing." }, { status: 422 });
    }
    const metadata = body.metadata ?? [];
    if (!Array.isArray(metadata) || metadata.length > 128 || metadata.some(entry => !entry
      || !targetMetadataKeys.has(entry.key) || typeof entry.value !== "string" || entry.value.length > 260
      || /[\u0000-\u001f\u007f]/.test(entry.value))) return NextResponse.json({ error: "Invalid target metadata." }, { status: 422 });
    let planets = await planetIdentities(body.name);
    // A named planet is compared with the rest of its system, whose dips could share the frames.
    const host = planets.length === 1 ? catalogHost(planets[0].name) : null;
    if (host) planets = [...new Map([...planets, ...(await planetIdentities(host))].map(planet => [planet.name, planet])).values()];
    const names = planets.map(planet => planet.name);
    // Identity evidence remains useful during an ephemeris-service outage.
    const rows = await transitEphemerides(names).catch(() => []);
    const match = matchTransitWindow(names, rows, body.times);
    const recommendation = recommendPlanet(planets, metadata, rows, body.times, match, publishedTransitEvents(names, body.times));
    // What EXOTIC will read for each planet, so the review can warn before a run.
    const ephemerides = Object.fromEntries(names.map(name => [name, exoticEphemeris(rows, name)]));
    return NextResponse.json({ ...match, planets, recommendation, ephemerides }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ planet: null, reason: "Published transit predictions could not be checked. Choose the observed planet.", candidates: [] }, { status: 503, headers: { "Cache-Control": "private, no-store" } });
  }
}
