import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { workerFramePreparation } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

async function handle(request: Request, context: { params: Promise<{ id: string }> }, retry: boolean) {
  try {
    if (retry) assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    const owned = await query("SELECT id FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!owned.rows.length) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const revision = new URL(request.url).searchParams.get("revision") ?? "";
    if (!/^[a-f0-9]{64}$/.test(revision)) return NextResponse.json({ error: "Invalid observation revision." }, { status: 422 });
    return NextResponse.json(await workerFramePreparation(id, revision, retry), { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not check frame preparation. Try again." }, { status: 502 });
  }
}

export const GET = (request: Request, context: { params: Promise<{ id: string }> }) => handle(request, context, false);
export const POST = (request: Request, context: { params: Promise<{ id: string }> }) => handle(request, context, true);
