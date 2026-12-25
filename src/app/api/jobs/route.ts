import { sourceAllowanceRefusal } from "@/lib/source-allowance";
import { SITE_UPDATING, siteUpdating } from "@/lib/site-update";
import { createHash, randomUUID } from "node:crypto";
import { basename, join } from "node:path";
import { mkdir, open, rename, rm } from "node:fs/promises";
import { NextResponse } from "next/server";
import { reconcileAavsoSubmission } from "@/lib/aavso-submission-state";
import { query } from "@/lib/db";
import { refreshWorkerJob } from "@/lib/job-status";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { withImportQueuePosition } from "@/lib/import-queue";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { createWorkerJob, observationInputStatuses } from "@/lib/worker";
import { showsInputExpiry } from "@/lib/observation-inputs";
import type { ObservationInputs } from "@/lib/observation-inputs";
import { requireStorageSpace } from "@/lib/storage";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MAX_DEFAULT = 1024 * 1024 * 1024;

function dataRoot() {
  return (process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? join(process.cwd(), "runtime", "data");
}

function uploadName(request: Request) {
  const encoded = request.headers.get("x-file-name") ?? "observation.zip";
  let decoded = encoded;
  try {
    decoded = decodeURIComponent(encoded);
  } catch {
    // Keep the original value and sanitize it below.
  }
  const name = basename(decoded).replace(/[^a-zA-Z0-9._ -]/g, "_").slice(0, 180);
  return name || "observation.zip";
}

export async function GET(request?: Request) {
  try {
    const user = await requireUser();
    const result = await query<JobRow>(
      `SELECT * FROM jobs WHERE user_id = $1 ORDER BY created_at DESC, id DESC LIMIT 1000`,
      [user.id],
    );
    // Open the saved workspace without waiting for external submission services.
    // Regular list polling and individual-job reads still reconcile live state.
    if (request && new URL(request.url).searchParams.get("snapshot") === "1") {
      return NextResponse.json({ jobs: result.rows.map(serializeJob) }, { headers: { "Cache-Control": "private, no-store" } });
    }
    const jobs = await Promise.all(result.rows.map(async job => {
      const status = ["queued", "running", "uploading"].includes(job.state)
        ? await refreshWorkerJob(job) : null;
      const current = await reconcileAavsoSubmission(status?.job ?? job, user.id, undefined, user.observerCode);
      // List polling also refreshes the selected run. Keep its live output so
      // that poll cannot replace an active log with “Waiting for EXOTIC”.
      return { ...serializeJob(await withImportQueuePosition(current)), ...(status ? { logTail: status.logTail } : {}) };
    }));
    const expiring = jobs.filter(showsInputExpiry);
    // One bounded read for this owner's list. Browsing never touches last-used time.
    const inputs: Record<string, ObservationInputs> = expiring.length
      ? await observationInputStatuses(expiring.map(job => job.id)).catch(() => ({})) : {};
    // Auto mode starts nothing new while a deployment waits for running work to finish.
    const updating = await siteUpdating();
    return NextResponse.json({ jobs: jobs.map(job => showsInputExpiry(job) ? { ...job, inputs: inputs[job.id] ?? null } : job), ...(updating ? { updating } : {}) }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not load observations." }, { status: 500 });
  }
}

export async function POST(request: Request) {
  let directory = "";
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const filename = uploadName(request);
    const isReport = filename.toLowerCase().endsWith(".txt");
    if (!isReport && !filename.toLowerCase().endsWith(".zip")) {
      return NextResponse.json({ error: "Upload a NASA ZIP or an EXOTIC AAVSO report (.txt)." }, { status: 400 });
    }
    if (!request.body) return NextResponse.json({ error: "The upload was empty." }, { status: 400 });

    const maxBytes = isReport ? 5_000_000 : Number((process.env.EXOPLANET_WORLD_MAX_UPLOAD_BYTES ?? process.env.EXORELAY_MAX_UPLOAD_BYTES) ?? MAX_DEFAULT);
    const limit = maxBytes % (1024 ** 3) === 0 ? `${maxBytes / (1024 ** 3)} GiB`
      : maxBytes % 1_000_000 === 0 ? `${maxBytes / 1_000_000} MB` : `${maxBytes.toLocaleString("en-US")} bytes`;
    const declaredSize = Number(request.headers.get("content-length") ?? 0);
    if (declaredSize > maxBytes) {
      return NextResponse.json({ error: `Upload exceeds the ${limit} limit.` }, { status: 413 });
    }

    // A report is a few kilobytes; only frames count against the account's allowance.
    if (await siteUpdating()) return NextResponse.json({ error: SITE_UPDATING, updating: true }, { status: 503 });
    const over = isReport ? null : await sourceAllowanceRefusal(user.id);
    if (over) return NextResponse.json({ error: over, storageLimit: true }, { status: 409 });
    await requireStorageSpace(dataRoot(), declaredSize);
    const jobId = randomUUID();
    directory = join(/* turbopackIgnore: true */ dataRoot(), jobId);
    await mkdir(directory, { recursive: true });
    const temporary = join(directory, ".uploading");
    const destination = join(directory, isReport ? "input.txt" : "input.zip");
    const file = await open(temporary, "wx");
    const digest = createHash("sha256");
    let size = 0;
    let lastSpaceCheck = 0;
    try {
      const reader = request.body.getReader();
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > maxBytes) throw new Response(`Upload exceeds the ${limit} limit.`, { status: 413 });
        if (!lastSpaceCheck || size - lastSpaceCheck >= 16 * 1024 ** 2) {
          await requireStorageSpace(directory, value.byteLength);
          lastSpaceCheck = size;
        }
        digest.update(value);
        await file.write(value);
      }
    } finally {
      await file.close();
    }
    if (!size) throw new Response("The upload was empty.", { status: 400 });
    await rename(temporary, destination);

    await query(
      `INSERT INTO jobs
        (id, user_id, source_name, source_size, checksum_sha256, state, progress, message)
       VALUES ($1, $2, $3, $4, $5, 'queued', 1, 'Waiting for EXOTIC worker')`,
      [jobId, user.id, filename, size, digest.digest("hex")],
    );

    try {
      const status = await createWorkerJob({
        jobId,
        archivePath: `${jobId}/${isReport ? "input.txt" : "input.zip"}`,
        observerCode: user.observerCode, account: user.id,
        inspectOnly: true,
      });
      await query(
        `UPDATE jobs SET state = $2, progress = $3, message = $4, updated_at = now() WHERE id = $1 AND state <> 'cancelled'`,
        [jobId, status.state, status.progress, status.message],
      );
    } catch (error) {
      console.error("Could not inspect the uploaded observation", error);
      await query(
        `UPDATE jobs SET state = 'failed', message = 'Worker unavailable', error = $2, updated_at = now()
          WHERE id = $1 AND state <> 'cancelled'`,
        [jobId, "The inspection service is unavailable. Retry this upload."],
      );
    }

    const result = await query<JobRow>("SELECT * FROM jobs WHERE id = $1", [jobId]);
    return NextResponse.json({ job: serializeJob(result.rows[0]) }, { status: 202 });
  } catch (error) {
    if (directory) await rm(directory, { recursive: true, force: true }).catch(() => undefined);
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    console.error("Could not accept the uploaded observation", error);
    return NextResponse.json(
      { error: "Could not accept this upload. Try again." },
      { status: 500 },
    );
  }
}
