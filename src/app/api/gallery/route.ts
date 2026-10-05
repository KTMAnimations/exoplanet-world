import { NextResponse } from "next/server";
import { verifiedGallery } from "@/lib/gallery-server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  try {
    return NextResponse.json({ contributions: await verifiedGallery() }, { headers: { "Cache-Control": "no-store" } });
  } catch {
    return NextResponse.json({ error: "Could not load the public archive." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
