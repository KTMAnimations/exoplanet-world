import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { requireUser } from "@/lib/session";
import { getWorkerReview } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(_request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    const owned = await query("SELECT id FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!owned.rows.length) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    return NextResponse.json(await getWorkerReview(id), { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not load the observation for review." }, { status: 502 });
  }
}
