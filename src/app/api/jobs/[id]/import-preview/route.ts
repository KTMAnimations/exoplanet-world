import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { requireUser } from "@/lib/session";
import { getWorkerImportPreview } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** The newest original frame of an archive import, while the browser is still downloading the night. */
export async function GET(request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    const frame = new URL(request.url).searchParams.get("frame") ?? "";
    if (!/^[a-f0-9-]{36}$/.test(id) || !/^\d{1,5}$/.test(frame)) return NextResponse.json({ error: "Frame not found." }, { status: 404 });
    const owned = await query("SELECT id FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!owned.rows.length) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const response = await getWorkerImportPreview(id, Number(frame));
    if (!response.ok || !response.headers.get("content-type")?.includes("application/json")) {
      return NextResponse.json({ error: "This frame could not be previewed." }, { status: response.ok ? 502 : response.status });
    }
    return new Response(response.body, { headers: { "Content-Type": "application/json", "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not preview this frame." }, { status: 502 });
  }
}
