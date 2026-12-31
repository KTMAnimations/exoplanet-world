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
import { pendingCorrections } from "@/lib/noirlab-delivery";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MAX_DEFAULT = 1024 * 1024 * 1024;

function dataRoot() {
  return process.env.EXOPLANET_WORLD_DATA_ROOT ?? join(process.cwd(), "runtime", "data");
}

function uploadName(request: Request) {
  const encoded = request.headers.get("x-file-name") ?? "observation.zip";
  let decoded = encoded;
  try {
    decoded = decodeURIComponent(encoded);
  } catch {
    //keep original value and sanitize below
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
    //open workspace without waiting on external services
    if (request && new URL(request.url).searchParams.get("snapshot") === "1") {
      const corrections = await pendingCorrections(user.id).catch(() => undefined);
      return NextResponse.json({ jobs: result.rows.map(serializeJob), owner: user.id, corrections }, { headers: { "Cache-Control": "private, no-store" } });
    }
    const jobs = await Promise.all(result.rows.map(async job => {
      const status = ["queued", "running", "uploading"].includes(job.state)
        ? await refreshWorkerJob(job) : null;
      const current = await reconcileAavsoSubmission(status?.job ?? job, user.id, undefined, user.observerCode);
      //poll must not replace active log
      return { ...serializeJob(await withImportQueuePosition(current)), ...(status ? { logTail: status.logTail } : {}) };
    }));
    //lost browser copies need archive availability
    const expiring = new Set(jobs.filter(job => showsInputExpiry(job)
      || job.execution?.runtime === "browser" && job.sourceName?.startsWith("LCO-") && !job.submission
        && job.reviewedBy !== "person" && (job.state === "ready" || job.state === "failed"))
      .map(job => job.id));
    //one bounded read per owner list
    const inputs: Record<string, ObservationInputs> = expiring.size
      ? await observationInputStatuses(Array.from(expiring)).catch(() => ({})) : {};
    //auto mode pauses during deployment
    const updating = await siteUpdating();
    return NextResponse.json({ jobs: jobs.map(job => expiring.has(job.id) ? { ...job, inputs: inputs[job.id] ?? null } : job), ...(updating ? { updating } : {}) }, { headers: { "Cache-Control": "private, no-store" } });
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

    const maxBytes = isReport ? 5_000_000 : Number(process.env.EXOPLANET_WORLD_MAX_UPLOAD_BYTES ?? MAX_DEFAULT);
    const limit = maxBytes % (1024 ** 3) === 0 ? `${maxBytes / (1024 ** 3)} GiB`
      : maxBytes % 1_000_000 === 0 ? `${maxBytes / 1_000_000} MB` : `${maxBytes.toLocaleString("en-US")} bytes`;
    const declaredSize = Number(request.headers.get("content-length") ?? 0);
    if (declaredSize > maxBytes) {
      return NextResponse.json({ error: `Upload exceeds the ${limit} limit.` }, { status: 413 });
    }

    //only frames count against allowance
    if (await siteUpdating()) return NextResponse.json({ error: SITE_UPDATING, updating: true }, { status: 503 });
    const over = isReport ? null : await sourceAllowanceRefusal(user.id);
    if (over) return NextResponse.json({ error: over, storageLimit: true }, { status: 409 });
    await requireStorageSpace(dataRoot(), declaredSize);
    const jobId = randomUUID();
    directory = join(/*stops turbopack tracing this path*/ dataRoot(), jobId);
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
