import { NextResponse } from "next/server";
import { requireUser } from "@/lib/session";
import { savedNasaCatalog } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

// Public NASA rows saved by the worker. Browser reductions read this only after
// NASA's own catalog service and table download have both failed.
export async function GET() {
  try {
    await requireUser();
    const saved = await savedNasaCatalog();
    return new Response(saved.body, { headers: {
      "Content-Type": "text/csv; charset=utf-8", "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
      "X-Exoplanet-World-Retrieved-At": saved.headers.get("x-exoplanet-world-retrieved-at")!,
      "X-Exoplanet-World-Sha256": saved.headers.get("x-exoplanet-world-sha256")!,
    } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers: { "Cache-Control": "private, no-store" } });
    return NextResponse.json({ error: "No saved NASA catalog is available." }, { status: 502, headers: { "Cache-Control": "private, no-store" } });
  }
}
