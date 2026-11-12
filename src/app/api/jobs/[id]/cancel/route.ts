import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { cancelWorkerJob } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ id: string }> };

export async function POST(request: Request, context: Context) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const existing = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    const job = existing.rows[0];
    if (!job) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    if (job.execution?.kind === "local") return NextResponse.json({ error: "Stop this observation in the browser where it runs." }, { status: 409 });
    if (!["queued", "running", "ready", "cancelled"].includes(job.state) || job.submission) {
      return NextResponse.json({ error: "This reduction has already finished." }, { status: 409 });
    }
    const status = await cancelWorkerJob(id, true);
    if (!status || status.state !== "ready") return NextResponse.json({ error: "Could not return to observation review." }, { status: 502 });
    await query(
      `UPDATE jobs SET state = 'ready', message = 'Ready to edit observation',
              progress = $3, artifacts = '[]'::jsonb, quality = NULL,
              error = NULL, updated_at = now()
        WHERE id = $1 AND user_id = $2 AND state IN ('queued','running','ready','cancelled')`,
      [id, user.id, status?.progress ?? 19],
    );
    const refreshed = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!refreshed.rows[0]) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    return NextResponse.json({ job: serializeJob(refreshed.rows[0]) });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not stop EXOTIC. Try again." }, { status: 502 });
  }
}
