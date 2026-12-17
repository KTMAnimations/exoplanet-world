import { NextResponse } from "next/server";
import { hostEclipsingBinary } from "@/lib/eclipsing-binary";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  const planet = new URL(request.url).searchParams.get("planet")?.trim() ?? "";
  if (!planet || planet.length > 80 || /[\u0000-\u001f\u007f/\\]/.test(planet)) {
    return NextResponse.json({ error: "Enter a planet name." }, { status: 422 });
  }
  try {
    return NextResponse.json({ binary: await hostEclipsingBinary(planet) }, { headers: { "Cache-Control": "public, max-age=3600" } });
  } catch {
    return NextResponse.json({ binary: null, error: "The host star's variable star record could not be read." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
