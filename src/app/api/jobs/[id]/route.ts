import { NextResponse } from "next/server";
import { rm } from "node:fs/promises";
import { join } from "node:path";
import { query } from "@/lib/db";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { cancelWorkerJob, getWorkerJob, removeWorkerUpload } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ id: string }> };

export async function GET(_request: Request, context: Context) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    const existing = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!existing.rows[0]) return NextResponse.json({ error: "Observation not found." }, { status: 404 });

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
           WHERE id = $1 AND state <> 'cancelled'`,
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
    return NextResponse.json({ job: { ...serializeJob(refreshed.rows[0]), logTail } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not load this observation." }, { status: 500 });
  }
}

export async function DELETE(request: Request, context: Context) {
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
    if (job.state === "succeeded" || job.progress >= 19 || job.submission) {
      return NextResponse.json({ error: "Only an upload that has not started EXOTIC can be removed." }, { status: 409 });
    }
    const status = await getWorkerJob(id);
    if (status && ["queued", "running"].includes(status.state)) {
      if (status.progress >= 19) return NextResponse.json({ error: "EXOTIC has started. Cancel the reduction instead." }, { status: 409 });
      await cancelWorkerJob(id);
    }
    await removeWorkerUpload(id);
    const directory = join(/* turbopackIgnore: true */ process.env.EXORELAY_DATA_ROOT ?? join(process.cwd(), "runtime", "data"), id);
    await rm(directory, { recursive: true, force: true });
    await query("DELETE FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    return NextResponse.json({ removed: true });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not remove this upload. Try again." }, { status: 502 });
  }
}
