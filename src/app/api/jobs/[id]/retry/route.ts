import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { browseMicroObservatory, createWorkerJob } from "@/lib/worker";
import { archiveDatasetKey, unstartedArchiveImport } from "@/lib/archive-flags";
import { reclaimForAutoRetry } from "@/lib/source-allowance";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ id: string }> };

export async function POST(request: Request, context: Context) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    const existing = await query<JobRow>(
      "SELECT * FROM jobs WHERE id = $1 AND user_id = $2",
      [id, user.id],
    );
    const job = existing.rows[0];
    if (!job) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    if (job.execution?.kind === "local") return NextResponse.json({ error: "Retry this observation in the browser where it runs." }, { status: 409 });
    if (job.state !== "failed") {
      return NextResponse.json({ error: "Only a stopped observation can be retried." }, { status: 409 });
    }

    //unreceived import asks for night again
    const unstarted = await unstartedArchiveImport(user.id, id);
    let microObservatoryRun: string | undefined;
    if (unstarted) {
      if (unstarted.provider) return NextResponse.json({ error: "This import never started. Remove this observation and import the night again." }, { status: 409 });
      const listing = await browseMicroObservatory();
      if (listing.available === false) return NextResponse.json({ error: "MicroObservatory is unavailable. Try again later." }, { status: 503 });
      microObservatoryRun = listing.runs.find(run => archiveDatasetKey(run) === archiveDatasetKey(unstarted))?.id;
      if (!microObservatoryRun) return NextResponse.json({ error: "This night is no longer in the MicroObservatory archive. Remove this observation." }, { status: 409 });
    }
    if (request.headers.get("x-auto-queue") === "1") await reclaimForAutoRetry(user.id, job).catch(() => {});
    const status = await createWorkerJob({
      jobId: id,
      archivePath: `${id}/${job.source_name.toLowerCase().endsWith(".txt") ? "input.txt" : "input.zip"}`,
      observerCode: user.observerCode, account: user.id,
      inspectOnly: true,
      ...(microObservatoryRun ? { microObservatoryRun } : {}),
    });
    await query(
      `UPDATE jobs SET state = $2, progress = $3, message = $4, error = NULL, updated_at = now()
        WHERE id = $1 AND user_id = $5 AND state NOT IN ('cancelled', 'deleting')`,
      [id, status.state, status.progress, status.message, user.id],
    );
    const refreshed = await query<JobRow>(
      "SELECT * FROM jobs WHERE id = $1 AND user_id = $2",
      [id, user.id],
    );
    return NextResponse.json({ job: serializeJob(refreshed.rows[0]) }, { status: 202 });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    console.error("Could not retry this observation", error);
    return NextResponse.json(
      { error: "Could not retry this observation. Try again." },
      { status: 502 },
    );
  }
}
