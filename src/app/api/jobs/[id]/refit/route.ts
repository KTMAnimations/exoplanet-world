import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { workerAction, type WorkerStatus } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(request: Request, context: { params: Promise<{ id: string }> }) {
  let claimed: { id: string; owner: string } | null = null;
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    if (!user.observerCode) throw new Response("Sign into AAVSO before refitting.", { status: 409 });
    const existing = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!existing.rows[0]) throw new Response("Observation not found.", { status: 404 });
    if (existing.rows[0].execution?.kind === "local") throw new Response("Refit this report in the browser where it runs.", { status: 409 });
    if (existing.rows[0].state !== "ready" || !existing.rows[0].source_name.toLowerCase().endsWith(".txt")) throw new Response("This report is not waiting to run.", { status: 409 });
    if (Number(request.headers.get("content-length") ?? 0) > 12000) throw new Response("Request too large.", { status: 413 });
    const raw = await request.text();
    if (raw.length > 12000) throw new Response("Request too large.", { status: 413 });
    let body;
    try { body = JSON.parse(raw); } catch { throw new Response("Invalid report settings.", { status: 422 }); }
    if (!body || typeof body !== "object" || !body.settings || typeof body.settings !== "object") throw new Response("Invalid report settings.", { status: 422 });
    const claim = await query<JobRow>(`UPDATE jobs SET state = 'queued', progress = 19, message = 'Starting report refit on the server', updated_at = now()
      WHERE id = $1 AND user_id = $2 AND state = 'ready' AND execution IS NULL RETURNING *`, [id, user.id]);
    if (!claim.rows[0]) throw new Response("The observation changed. Reload before refitting.", { status: 409 });
    claimed = { id, owner: user.id };
    const status = await workerAction(id, "refit", "POST", { observer_code: user.observerCode, settings: body.settings }) as WorkerStatus;
    claimed = null;
    await query("UPDATE jobs SET state=$2, progress=$3, message=$4, error=NULL, updated_at=now() WHERE id=$1 AND user_id=$5 AND state NOT IN ('cancelled','deleting')", [id, status.state, status.progress, status.message, user.id]);
    const refreshed = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!refreshed.rows[0]) throw new Response("Observation not found.", { status: 404 });
    return NextResponse.json({ job: serializeJob(refreshed.rows[0]) }, { status: 202 });
  } catch (error) {
    if (claimed) await query(`UPDATE jobs SET state = 'ready', progress = 18, message = 'Ready for report review', updated_at = now()
      WHERE id = $1 AND user_id = $2 AND state = 'queued' AND progress = 19 AND execution IS NULL`, [claimed.id, claimed.owner]);
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not start the report refit." }, { status: 502 });
  }
}
