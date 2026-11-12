import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { workerAction, type WorkerStatus } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
type Context = { params: Promise<{ id: string }> };

async function ownedResult(context: Context) {
  const user = await requireUser();
  const { id } = await context.params;
  const result = await query<JobRow>("SELECT * FROM jobs WHERE id=$1 AND user_id=$2", [id, user.id]);
  const job = result.rows[0];
  if (!job) throw new Response("Observation not found.", { status: 404 });
  if (job.execution?.kind === "local") throw new Response("Refit this observation in the browser where it runs.", { status: 409 });
  if (!user.observerCode) throw new Response("Sign into AAVSO before refitting.", { status: 409 });
  if (job.state !== "succeeded") throw new Response("Finish the current reduction first.", { status: 409 });
  if (job.submission && !["failed", "removed"].includes(job.submission.state)) {
    throw new Response("Check the existing AAVSO submission before changing this result.", { status: 409 });
  }
  return { user, job };
}

async function failure(error: unknown) {
  if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
  return NextResponse.json({ error: "Could not prepare the filter refit. Reload and try again." }, { status: 502 });
}

export async function GET(_request: Request, context: Context) {
  try {
    const { user, job } = await ownedResult(context);
    const review = await workerAction(job.id, "refit-filter", "GET", { observer_code: user.observerCode });
    return NextResponse.json(review, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) { return failure(error); }
}

export async function POST(request: Request, context: Context) {
  let claimed: JobRow | undefined;
  try {
    assertSameOrigin(request);
    const { user, job } = await ownedResult(context);
    if (Number(request.headers.get("content-length") ?? 0) > 2048) throw new Response("Request too large.", { status: 413 });
    const text = await request.text();
    if (text.length > 2048) throw new Response("Request too large.", { status: 413 });
    let body;
    try { body = JSON.parse(text); } catch { throw new Response("Reload this observation before refitting.", { status: 422 }); }
    if (!body || typeof body.revision !== "string" || !/^[a-f0-9]{64}$/.test(body.revision)) {
      throw new Response("Reload this observation before refitting.", { status: 422 });
    }
    const claim = await query<JobRow>(`UPDATE jobs SET state='queued', progress=19, message='Queued for filter refit', error=NULL, updated_at=now()
      WHERE id=$1 AND user_id=$2 AND state='succeeded'
      AND (submission IS NULL OR submission->>'state' IN ('failed','removed')) RETURNING *`, [job.id, user.id]);
    if (!claim.rows[0]) throw new Response("This result changed. Reload before refitting.", { status: 409 });
    claimed = job;
    const status = await workerAction(job.id, "refit-filter", "POST", { observer_code: user.observerCode, revision: body.revision }) as WorkerStatus;
    await query(`UPDATE jobs SET state=$2, progress=$3, message=$4, submission=NULL, error=NULL, updated_at=now()
      WHERE id=$1 AND user_id=$5 AND state='queued' AND message='Queued for filter refit'`, [job.id, status.state, status.progress, status.message, user.id]);
    const updated = await query<JobRow>("SELECT * FROM jobs WHERE id=$1 AND user_id=$2", [job.id, user.id]);
    return NextResponse.json({ job: serializeJob(updated.rows[0]) }, { status: 202 });
  } catch (error) {
    // A definite worker rejection has not started a fit. Preserve the old result
    // and its submission message; transport failures are reconciled by polling.
    if (claimed && error instanceof Response) {
      await query(`UPDATE jobs SET state='succeeded', progress=100, message=$2, updated_at=now()
        WHERE id=$1 AND state='queued' AND message='Queued for filter refit'`, [claimed.id, claimed.message]);
    }
    return failure(error);
  }
}
