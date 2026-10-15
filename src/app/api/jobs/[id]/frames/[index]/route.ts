import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { requireUser } from "@/lib/session";
import { getWorkerFrame } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request, context: { params: Promise<{ id: string; index: string }> }) {
  try {
    const user = await requireUser();
    const { id, index } = await context.params;
    if (!/^\d{1,3}$/.test(index)) return NextResponse.json({ error: "Frame not found." }, { status: 404 });
    const owned = await query("SELECT id FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!owned.rows.length) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const view = new URL(request.url).searchParams.get("view") ?? "uploaded";
    if (view !== "uploaded" && view !== "calibrated") return NextResponse.json({ error: "Invalid frame view." }, { status: 422 });
    const resolution = new URL(request.url).searchParams.get("resolution") ?? "full";
    if (resolution !== "full" && resolution !== "preview") return NextResponse.json({ error: "Invalid frame resolution." }, { status: 422 });
    const response = await getWorkerFrame(id, Number(index), view, resolution);
    if (!response.ok) return NextResponse.json({ error: "This frame could not be previewed." }, { status: response.status });
    if (!response.headers.get("content-type")?.includes("application/json")) {
      return NextResponse.json({ error: "The image service returned an unexpected response. Try again." }, { status: 502 });
    }
    return new Response(response.body, { headers: { "Content-Type": "application/json", "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not preview this frame." }, { status: 502 });
  }
}
