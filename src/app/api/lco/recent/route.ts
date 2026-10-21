import { NextResponse } from "next/server";
import { requireDiscovery } from "@/lib/discovery-access";
import { browseRecentLco } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const headers = { "Cache-Control": "private, no-store" };

export async function GET() {
  try {
    await requireDiscovery("LCO");
    return NextResponse.json(await browseRecentLco(), { headers });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers });
    return NextResponse.json({ error: "Could not load recent LCO hosts. You can still search by name." }, { status: 502, headers });
  }
}
