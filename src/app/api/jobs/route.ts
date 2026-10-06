import { createHash, randomUUID } from "node:crypto";
import { basename, join } from "node:path";
import { mkdir, open, rename, rm } from "node:fs/promises";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { createWorkerJob } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MAX_DEFAULT = 1024 * 1024 * 1024;

function dataRoot() {
  return process.env.EXORELAY_DATA_ROOT ?? join(process.cwd(), "runtime", "data");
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

export async function GET() {
  try {
    const user = await requireUser();
    const result = await query<JobRow>(
      `SELECT * FROM jobs WHERE user_id = $1 ORDER BY created_at DESC LIMIT 100`,
      [user.id],
    );
    return NextResponse.json({ jobs: result.rows.map(serializeJob) });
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

    const maxBytes = isReport ? 5_000_000 : Number(process.env.EXORELAY_MAX_UPLOAD_BYTES ?? MAX_DEFAULT);
    const declaredSize = Number(request.headers.get("content-length") ?? 0);
    if (declaredSize > maxBytes) {
      return NextResponse.json({ error: "That upload is larger than this server allows." }, { status: 413 });
    }

    const jobId = randomUUID();
    directory = join(/* turbopackIgnore: true */ dataRoot(), jobId);
    await mkdir(directory, { recursive: true });
    const temporary = join(directory, ".uploading");
    const destination = join(directory, isReport ? "input.txt" : "input.zip");
    const file = await open(temporary, "wx");
    const digest = createHash("sha256");
    let size = 0;
    try {
      const reader = request.body.getReader();
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > maxBytes) throw new Response("Upload is too large.", { status: 413 });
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
        observerCode: user.observerCode,
        inspectOnly: true,
      });
      await query(
        `UPDATE jobs SET state = $2, progress = $3, message = $4, updated_at = now() WHERE id = $1 AND state <> 'cancelled'`,
        [jobId, status.state, status.progress, status.message],
      );
    } catch (error) {
      await query(
        `UPDATE jobs SET state = 'failed', message = 'Worker unavailable', error = $2, updated_at = now()
          WHERE id = $1 AND state <> 'cancelled'`,
        [jobId, error instanceof Error ? error.message : "Could not reach the worker."],
      );
    }

    const result = await query<JobRow>("SELECT * FROM jobs WHERE id = $1", [jobId]);
    return NextResponse.json({ job: serializeJob(result.rows[0]) }, { status: 202 });
  } catch (error) {
    if (directory) await rm(directory, { recursive: true, force: true }).catch(() => undefined);
    if (error instanceof Response) return error;
    return NextResponse.json(
      { error: error instanceof Error ? error.message : "Could not accept this observation." },
      { status: 500 },
    );
  }
}
