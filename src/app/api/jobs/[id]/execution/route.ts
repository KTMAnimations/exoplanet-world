import { query } from "@/lib/db";
import { serializeJob, type JobRow } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { isArchiveSource } from "@/lib/archive-providers";
import { sourceAllowanceRefusal } from "@/lib/source-allowance";
import { observationInputs, workerWorkspace } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
//same silence as the auto queue
const RUNNING_SILENT_MS = 30 * 60_000;
//browser closed partway through run
const abandoned = (job: JobRow) => ["queued", "running"].includes(job.state) && job.execution?.runtime === "browser"
  && Date.now() - Date.parse(job.execution.lastSeenAt ?? "") >= RUNNING_SILENT_MS;
const idle = (job: JobRow) => (["ready", "failed", "cancelled"].includes(job.state) || abandoned(job))
  && (!job.submission || ["failed", "removed"].includes(job.submission.state));

export async function GET(_request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireUser(), { id } = await context.params;
    if (!/^[a-f0-9-]{36}$/.test(id)) throw new Response("Observation not found.", { status: 404 });
    const job = (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id])).rows[0];
    if (!job) throw new Response("Observation not found.", { status: 404 });
    return Response.json(await workerWorkspace(id), { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return Response.json({ error: await error.text() }, { status: error.status });
    return Response.json({ error: "Could not check this observation’s workspace." }, { status: 502 });
  }
}

//move idle observation to next location
export async function POST(request: Request, context: { params: Promise<{ id: string }> }) {
  let claimed: { job: JobRow; owner: string } | null = null;
  try {
    assertSameOrigin(request);
    const user = await requireUser(), { id } = await context.params;
    const text = await request.text();
    if (text.length > 4 * 1024 ** 2 + 4096) throw new Response("The workspace transfer is too large.", { status: 413 });
    const body = JSON.parse(text);
    const recovering = body?.execution === "restore-archive";
    if (!/^[a-f0-9-]{36}$/.test(id) || (!recovering && body?.execution !== "server") || typeof body.attempt !== "string") throw new Response("Invalid execution choice.", { status: 400 });
    const job = (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id])).rows[0];
    if (!job) throw new Response("Observation not found.", { status: 404 });
    if (!idle(job) || job.execution && (job.execution.runtime !== "browser" || job.execution.attempt !== body.attempt)) throw new Response("Wait for the active operation to finish before switching execution.", { status: 409 });
    if (recovering) {
      //only the failed browser may release
      if (body.owner !== user.id || body.workspace != null || !isArchiveSource(job.source_name) || body.sourceName !== job.source_name
          || job.submission || job.artifacts?.length || !body.attempt || !body.deviceId || (job.execution
            ? job.state !== "failed" || job.execution.phase !== "computing" || job.execution.deviceId !== body.deviceId
              || !job.checksum_sha256 || job.checksum_sha256 !== body.checksum
            : job.state !== "ready")) throw new Response("The observation changed. Reopen it before restoring the originals.", { status: 409 });
      const inputs = await observationInputs(id);
      if (inputs.restore !== "archive") throw new Response("Reconnect the original input to restore this observation.", { status: 409 });
      //unassigned originals can reopen directly
      if (!job.execution) return Response.json({ job: { ...serializeJob(job), inputs } }, { headers: { "Cache-Control": "private, no-store" } });
      if (inputs.expired) {
        const over = await sourceAllowanceRefusal(user.id);
        if (over) return Response.json({ error: over, storageLimit: true }, { status: 409 });
      }
    }
    const remote = await workerWorkspace(id);
    if (remote.busy) throw new Response("Wait for the active operation to finish before switching execution.", { status: 409 });
    if (!remote.source_available && remote.source_restore !== 'archive') return Response.json({ sourceRequired: true }, { status: 409 });
    const claim = await query(`UPDATE jobs SET state = 'uploading', message = 'Switching execution to the server', updated_at = now()
      WHERE id = $1 AND user_id = $2 AND state = $3 AND (execution IS NULL OR execution->>'attempt' = $4)
      AND (submission IS NULL OR submission->>'state' IN ('failed', 'removed'))
      AND ($5::text IS NULL OR (execution->>'deviceId' = $5 AND execution->>'phase' = 'computing'
        AND submission IS NULL AND checksum_sha256 = $6)) RETURNING id`,
    [id, user.id, job.state, body.attempt, recovering ? body.deviceId : null, recovering ? body.checksum : null]);
    if (!claim.rows.length) throw new Response("The observation changed. Retry switching execution.", { status: 409 });
    claimed = { job, owner: user.id };
    const transferred = await workerWorkspace(id, { workspace: body.workspace ?? null, observer_code: user.observerCode ?? "UNSET", account: user.id });
    const state = transferred.status;
    if (!state) throw new Response("The server did not accept this workspace.", { status: 502 });
    const updated = await query<JobRow>(`UPDATE jobs SET execution = NULL, state = $3, progress = $4, message = $5,
      error = NULL, updated_at = now() WHERE id = $1 AND user_id = $2 AND state = 'uploading'
      AND (execution IS NULL OR execution->>'attempt' = $6) RETURNING *`, [id, user.id, state.state, state.progress,
      state.state === "ready" ? "Ready for review on the server" : state.message, body.attempt]);
    if (!updated.rows[0]) throw new Response("The observation changed. Reload its workspace.", { status: 409 });
    claimed = null;
    return Response.json({ job: serializeJob(updated.rows[0]) }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return Response.json({ error: await error.text() }, { status: error.status });
    if (error instanceof SyntaxError) return Response.json({ error: "Invalid execution choice." }, { status: 400 });
    return Response.json({ error: "Could not transfer this workspace. Your browser review is preserved." }, { status: 502 });
  } finally {
    if (claimed) await query(`UPDATE jobs SET state = $3, message = $4, updated_at = now() WHERE id = $1 AND user_id = $2 AND state = 'uploading'
      AND (execution IS NULL OR execution->>'attempt' = $5)`, [claimed.job.id, claimed.owner, claimed.job.state, claimed.job.message, claimed.job.execution?.attempt ?? ""]);
  }
}
