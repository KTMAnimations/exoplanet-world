import { NextResponse } from "next/server";
import { rm } from "node:fs/promises";
import { join } from "node:path";
import { reconcileAavsoSubmission } from "@/lib/aavso-submission-state";
import { query } from "@/lib/db";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { cancelWorkerJob, getWorkerJob, removeWorkerUpload } from "@/lib/worker";
import { flagArchiveDataset, forgetArchiveImport, importedArchiveDataset } from "@/lib/archive-flags";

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

    let logTail = "";
    try {
      const status = await getWorkerJob(id);
      if (status) {
        logTail = status.log_tail ?? "";
        await query(
          `UPDATE jobs SET
             state = $2, progress = $3, message = $4, target = $5, telescope = $6,
             observed_at = $7, frame_count = $8, artifacts = $9::jsonb, quality = $10::jsonb,
             error = $11,
             updated_at = now()
           WHERE id = $1 AND state NOT IN ('cancelled', 'deleting')`,
          [
            id,
            status.state,
            status.progress,
            status.message,
            status.target ?? null,
            status.telescope ?? null,
            status.observed_at ?? null,
            status.frame_count ?? null,
            JSON.stringify(status.artifacts ?? []),
            status.quality ? JSON.stringify(status.quality) : null,
            status.error ?? null,
          ],
        );
      }
    } catch {
      // Return the last durable status when the internal worker is restarting.
    }

    const refreshed = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!refreshed.rows[0]) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const job = await reconcileAavsoSubmission(refreshed.rows[0], user.id);
    return NextResponse.json({ job: { ...serializeJob(job), logTail } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not load this observation." }, { status: 500 });
  }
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
    if (markBadData && !/^(MicroObservatory|LCO)-/.test(job.source_name ?? "")) {
      return NextResponse.json({ error: "Only archive imports can be marked as bad here." }, { status: 422 });
    }
    if (job.state === "deleting") return NextResponse.json({ error: "This run is already being deleted." }, { status: 409 });
    if (job.submission && job.submission.state !== "failed") {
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
         AND (submission IS NULL OR submission->>'state' = 'failed') RETURNING *`,
      [id, user.id, job.state],
    );
    if (!claim.rows[0]) return NextResponse.json({ error: "This run changed. Refresh and try again." }, { status: 409 });
    claimed = job;
    ownerId = user.id;
    const status = await getWorkerJob(id);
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
    const directory = join(/* turbopackIgnore: true */ process.env.EXORELAY_DATA_ROOT ?? join(process.cwd(), "runtime", "data"), id);
    await rm(directory, { recursive: true, force: true });
    await query("DELETE FROM jobs WHERE id = $1 AND user_id = $2 AND state = 'deleting'", [id, user.id]);
    claimed = undefined;
    await forgetArchiveImport(user.id, id).catch(() => { /* Deletion is complete; a stale import receipt is harmless. */ });
    return NextResponse.json({ removed: true });
  } catch (error) {
    if (claimed) await query("UPDATE jobs SET state = $3 WHERE id = $1 AND user_id = $2 AND state = 'deleting'", [claimed.id, ownerId, claimed.state]);
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not delete this run. Try again." }, { status: 502 });
  }
}
