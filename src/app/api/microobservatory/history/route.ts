import { NextResponse } from "next/server";
import { requireUser } from "@/lib/session";
import { aavsoObservations, aavsoSearchUrl } from "@/lib/aavso-observations";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const user = await requireUser();
    const observations = await aavsoObservations(user.observerCode, 15_000);
    return NextResponse.json({ observations, searchUrl: aavsoSearchUrl(user.observerCode!) },
      { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not check your submitted observations." }, { status: 502 });
  }
}
