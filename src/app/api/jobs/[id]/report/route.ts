import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { requireUser } from "@/lib/session";
import { workerAction } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(_request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    const owned = await query("SELECT id FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!owned.rows.length) throw new Response("Observation not found.", { status: 404 });
    return NextResponse.json(await workerAction(id, "report", "GET"), { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not load this report." }, { status: 502 });
  }
}
