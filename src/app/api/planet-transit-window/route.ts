import { NextResponse } from "next/server";
import { requireUser, assertSameOrigin } from "@/lib/session";
import { planetIdentities } from "@/lib/planet-identity";
import { catalogHost } from "@/lib/reference-aids";
import { transitEphemerides } from "@/lib/transit-ephemerides";
import { matchTransitWindow } from "@/lib/transit-window";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function POST(request: Request) {
  try {
    await requireUser(); assertSameOrigin(request);
    if (Number(request.headers.get("content-length")) > 512_000) return NextResponse.json({ error: "Too many frame times." }, { status: 413 });
    const text = await request.text();
    if (text.length > 512_000) return NextResponse.json({ error: "Too many frame times." }, { status: 413 });
    const body = JSON.parse(text);
    if (typeof body.name !== "string" || !body.name.trim() || body.name.length > 80 || /[\u0000-\u001f\u007f/\\]/.test(body.name)
      || !Array.isArray(body.times) || body.times.length > 10000 || body.times.some((time: unknown) => typeof time !== "string" || time.length > 40)) {
      return NextResponse.json({ error: "Invalid observation timing." }, { status: 422 });
    }
    let names = (await planetIdentities(body.name)).map(planet => planet.name);
    // A named planet is compared with the rest of its system, whose dips could share the frames.
    const host = names.length === 1 ? catalogHost(names[0]) : null;
    if (host) names = [...new Set([...names, ...(await planetIdentities(host)).map(planet => planet.name)])];
    const match = matchTransitWindow(names, await transitEphemerides(names), body.times);
    return NextResponse.json(match, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ planet: null, reason: "Published transit predictions could not be checked. Choose the observed planet.", candidates: [] }, { status: 503, headers: { "Cache-Control": "private, no-store" } });
  }
}
