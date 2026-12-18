import { NextResponse } from "next/server";
import { rm } from "node:fs/promises";
import { join } from "node:path";
import { reconcileAavsoSubmission } from "@/lib/aavso-submission-state";
import { query } from "@/lib/db";
import { refreshWorkerJob } from "@/lib/job-status";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { withImportQueuePosition } from "@/lib/import-queue";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { cancelWorkerJob, getWorkerJob, observationInputStatuses, removeWorkerUpload } from "@/lib/worker";
import { showsInputExpiry } from "@/lib/observation-inputs";
import { flagArchiveDataset, forgetArchiveImport, importedArchiveDataset } from "@/lib/archive-flags";
import { isArchiveSource } from "@/lib/archive-providers";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ id: string }> };

export async function GET(_request: Request, context: Context) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    const existing = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!existing.rows[0]) return NextResponse.json({ error: "Observation not found." }, { status: 404 });

    if (existing.rows[0].state === "deleting") return NextResponse.json({ error: "This run is being deleted." }, { status: 409 });

    const { job: updated, logTail, refreshed } = await refreshWorkerJob(existing.rows[0]);
    // UPDATE ... RETURNING already read this owned row. Without a successful
    // write, recheck for actions (including deletion) during the worker call.
    const current = refreshed ? updated : (await query<JobRow>(
      "SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id])).rows[0];
    if (!current) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const job = await reconcileAavsoSubmission(current, user.id, undefined, user.observerCode);
    const serialized = serializeJob(await withImportQueuePosition(job));
    // Opening/polling a run replaces its list entry. Return the same read-only
    // expiry status so that replacement cannot discard a valid countdown.
    const inputs = showsInputExpiry(serialized)
      ? { inputs: await observationInputStatuses([id]).then(items => items[id] ?? null, () => null) } : {};
    return NextResponse.json({ job: { ...serialized, ...inputs, logTail } }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not load this observation." }, { status: 500 });
  }
}

/** Remove the account's side of a claimed observation once the worker holds nothing of it. */
async function finishDeletion(job: JobRow, owner: string) {
  const directory = join(/* turbopackIgnore: true */ (process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? join(process.cwd(), "runtime", "data"), job.id);
  await rm(directory, { recursive: true, force: true });
  if (job.execution?.kind === "local") {
    await query(`WITH tombstone AS (INSERT INTO local_job_tombstones (job_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING)
      DELETE FROM jobs WHERE id = $1 AND user_id = $2 AND state = 'deleting'`, [job.id, owner]);
  } else {
    await query("DELETE FROM jobs WHERE id = $1 AND user_id = $2 AND state = 'deleting'", [job.id, owner]);
  }
  await forgetArchiveImport(owner, job.id).catch(() => { /* Deletion is complete; a stale import receipt is harmless. */ });
}

export async function DELETE(request: Request, context: Context) {
  let claimed: JobRow | undefined;
  let ownerId = "";
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) {
      return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    }
    const existing = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    const job = existing.rows[0];
    if (!job) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const markBadData = new URL(request.url).searchParams.get("badData") === "true";
    if (markBadData && !isArchiveSource(job.source_name)) {
      return NextResponse.json({ error: "Only archive imports can be marked as bad here." }, { status: 422 });
    }
    if (job.state === "deleting") return NextResponse.json({ error: "This run is already being deleted." }, { status: 409 });
    if (job.submission && !["failed", "removed"].includes(job.submission.state)) {
      return NextResponse.json({ error: "Submitted, pending, or unconfirmed AAVSO submissions cannot be deleted here." }, { status: 409 });
    }
    if (["queued", "running", "uploading"].includes(job.state) && job.progress >= 19) {
      return NextResponse.json({ error: "Cancel the reduction before deleting it." }, { status: 409 });
    }
    // Claim the run before touching files. Submission/start claims cannot win
    // after this update, and status polling cannot resurrect it during deletion.
    const claim = await query<JobRow>(
      `UPDATE jobs SET state = 'deleting', updated_at = now()
       WHERE id = $1 AND user_id = $2 AND state = $3
         AND (submission IS NULL OR submission->>'state' IN ('failed', 'removed')) RETURNING *`,
      [id, user.id, job.state],
    );
    if (!claim.rows[0]) return NextResponse.json({ error: "This run changed. Refresh and try again." }, { status: 409 });
    claimed = job;
    ownerId = user.id;
    const status = job.execution?.kind === "local" ? null : await getWorkerJob(id);
    if (status && ["queued", "running"].includes(status.state)) {
      if (status.progress >= 19) throw new Response("Cancel the reduction before deleting it.", { status: 409 });
      await cancelWorkerJob(id);
    }
    if (markBadData) {
      const dataset = await importedArchiveDataset(user.id, id);
      if (!dataset) throw new Response("Could not identify this archive dataset. Uncheck the bad-data option to delete this run without flagging it.", { status: 422 });
      await flagArchiveDataset(user.id, dataset, true);
    }
    await removeWorkerUpload(id);
    await finishDeletion(job, user.id);
    claimed = undefined;
    return NextResponse.json({ removed: true });
  } catch (error) {
    // No answer from the worker says nothing about whether it deleted the files. If it holds no record of the
    // observation any more, they are gone: finish the deletion instead of keeping a record whose results cannot open.
    if (claimed && !(error instanceof Response) && await getWorkerJob(claimed.id).then(status => status === null, () => false)) {
      try { await finishDeletion(claimed, ownerId); return NextResponse.json({ removed: true }); } catch { /* Restored below. */ }
    }
    if (claimed) await query("UPDATE jobs SET state = $3 WHERE id = $1 AND user_id = $2 AND state = 'deleting'", [claimed.id, ownerId, claimed.state]);
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not delete this run. Try again." }, { status: 502 });
  }
}
