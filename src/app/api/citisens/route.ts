import { NextResponse } from "next/server";
import { citisensSnapshot } from "@/lib/citisens-cache";
import { citisensRecordId, lookupCitisens } from "@/lib/citisens";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  const records = new URL(request.url).searchParams.get("records") ?? "";
  const ids = records.split(",");
  if (records.length > 2400 || ids.length > 200 || ids.some(id => !citisensRecordId(id))) {
    return NextResponse.json({ error: "Provide up to 200 AAVSO record IDs." }, { status: 400 });
  }
  const snapshot = await citisensSnapshot();
  if (!snapshot) return NextResponse.json({ error: "CITISENS results are temporarily unavailable." }, { status: 503 });
  return NextResponse.json(lookupCitisens(snapshot.index, snapshot.checkedAt, ids), { headers: { "Cache-Control": "no-store" } });
}
