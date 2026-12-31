import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { getWorkerReview, saveWorkerExclusions } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    const owned = await query("SELECT id FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!owned.rows.length) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const params = new URL(request.url).searchParams;
    const prepare = params.get("prepare") !== "false";
    const handoff = !prepare && params.get("handoff") === "true";
    return NextResponse.json(await getWorkerReview(id, handoff ? "handoff" : prepare), { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not load the observation for review." }, { status: 502 });
  }
}

export async function PATCH(request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    const owned = await query("SELECT id FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!owned.rows.length) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const body = await request.json().catch(() => null);
    if (!body || typeof body.revision !== "string" || !/^[a-f0-9]{64}$/.test(body.revision)
      || !Array.isArray(body.excluded_frames) || body.excluded_frames.length > 10000
      || body.excluded_frames.some((path: unknown) => typeof path !== "string" || !path.length || path.length > 260)) {
      return NextResponse.json({ error: "Invalid frame exclusions." }, { status: 400 });
    }
    return NextResponse.json(await saveWorkerExclusions(id, { revision: body.revision, excluded_frames: body.excluded_frames }),
      { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not save frame exclusions." }, { status: 502 });
  }
}
