import { NextResponse } from "next/server";
import { planetIdentities } from "@/lib/planet-identity";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  const name = new URL(request.url).searchParams.get("name")?.trim() ?? "";
  if (!name || name.length > 80 || /[\u0000-\u001f\u007f/\\]/.test(name)) {
    return NextResponse.json({ error: "Enter a planet or host name." }, { status: 422 });
  }
  try {
    const planets = await planetIdentities(name);
    return NextResponse.json({ planets }, { headers: { "Cache-Control": "public, max-age=300" } });
  } catch {
    return NextResponse.json({ planets: [], error: "The target's aliases could not be verified." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
