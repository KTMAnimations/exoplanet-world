import { NextResponse } from "next/server";
import { aavsoShare } from "@/lib/aavso-share";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** Exoplanet World's part of the records AAVSO has received since our first submission. */
export async function GET() {
  const share = await aavsoShare();
  if (share) return NextResponse.json(share, { headers: { "Cache-Control": "public, max-age=300" } });
  return NextResponse.json({ error: "Share unavailable." }, { status: 503, headers: { "Cache-Control": "no-store" } });
}
