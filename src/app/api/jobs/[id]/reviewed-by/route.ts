import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { reviewedBy } from "@/lib/reviewed-by";
import { assertSameOrigin, requireUser } from "@/lib/session";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ id: string }> };

/** Record who made the review choices for the run that just started: auto mode or the person. Kept for statistics. */
export async function POST(request: Request, context: Context) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    const by = reviewedBy((await request.json().catch(() => null) as { by?: unknown } | null)?.by);
    if (!by || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) return NextResponse.json({ error: "Not recorded." }, { status: 400 });
    // updated_at is left alone: it orders the Observations list and times source expiry.
    const saved = await query("UPDATE jobs SET reviewed_by = $3 WHERE id = $1 AND user_id = $2", [id, user.id, by]);
    return saved.rowCount ? new NextResponse(null, { status: 204 }) : NextResponse.json({ error: "Observation not found." }, { status: 404 });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    console.error("Could not record who reviewed an observation", error);
    return NextResponse.json({ error: "Not recorded." }, { status: 500 });
  }
}
