import { NextResponse } from "next/server";
import { aavsoShare } from "@/lib/aavso-share";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

//exoplanet world share of aavso records
export async function GET() {
  const share = await aavsoShare();
  return NextResponse.json(share ?? { error: "Share unavailable." }, {
    status: share ? 200 : 503,
    headers: {
      "Access-Control-Allow-Origin": "https://royvaid.com",
      "Cache-Control": share ? "public, max-age=300" : "no-store",
    },
  });
}
