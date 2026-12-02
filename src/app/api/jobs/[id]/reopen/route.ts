import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { workerAction } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ id: string }> };
const UNSENT = "(submission IS NULL OR submission->>'state' IN ('failed', 'removed'))";

/** Return a finished, unsubmitted observation to its review so it can run again at the same address. */
export async function POST(request: Request, context: Context) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const job = (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id])).rows[0];
    if (!job) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    if (job.state !== "succeeded") return NextResponse.json({ error: "Only a finished observation can be run again." }, { status: 409 });
    if (job.submission && !["failed", "removed"].includes(job.submission.state)) {
      return NextResponse.json({ error: "A submitted observation cannot be run again." }, { status: 409 });
    }
    if (job.source_name.toLowerCase().endsWith(".txt")) return NextResponse.json({ error: "This observation has no frames to run again." }, { status: 409 });
    // Claim first: a submission that starts now must not race the reopened review.
    const claim = await query<JobRow>(`UPDATE jobs SET state = 'ready', progress = 19, message = 'Ready to edit observation', error = NULL,
      artifacts = '[]'::jsonb, quality = NULL, submission = NULL, execution = NULL, updated_at = now()
      WHERE id = $1 AND user_id = $2 AND state = 'succeeded' AND ${UNSENT} RETURNING *`, [id, user.id]);
    if (!claim.rows[0]) return NextResponse.json({ error: "This observation changed. Refresh and try again." }, { status: 409 });
    try {
      await workerAction(id, "reopen", "POST", {});
    } catch (error) {
      await query(`UPDATE jobs SET state = 'succeeded', progress = $3, message = $4, artifacts = $5::jsonb, quality = $6::jsonb,
        submission = $7::jsonb, execution = $8::jsonb WHERE id = $1 AND user_id = $2 AND state = 'ready'`,
        [id, user.id, job.progress, job.message, JSON.stringify(job.artifacts ?? []), JSON.stringify(job.quality ?? null),
          JSON.stringify(job.submission ?? null), JSON.stringify(job.execution ?? null)]);
      throw error;
    }
    return NextResponse.json({ job: serializeJob(claim.rows[0]) });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: error instanceof Error && error.message ? error.message : "Could not reopen this observation." }, { status: 502 });
  }
}
