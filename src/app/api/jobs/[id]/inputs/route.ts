import { isArchiveSource } from "@/lib/archive-providers";
import { reclaimForAutoRetry, sourceAllowanceRefusal } from "@/lib/source-allowance";
import { createHash, randomUUID } from "node:crypto";
import { join } from "node:path";
import { lstat, mkdir, open, rename, rm } from "node:fs/promises";
import { query, transaction } from "@/lib/db";
import { serializeJob, type JobRow } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { requireStorageSpace } from "@/lib/storage";
import { observationInputs, restoreObservationInputs } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
type Context = { params: Promise<{ id: string }> };
const validId = (id: string) => /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(id);
const busy = (job: JobRow) => ["queued", "running", "uploading", "deleting"].includes(job.state)
  || job.submission?.state === "submitting";
const headers = { "Cache-Control": "private, no-store" };

async function owned(id: string, owner: string) {
  if (!validId(id)) throw new Response("Observation not found.", { status: 404 });
  const job = (await query<JobRow>("SELECT * FROM jobs WHERE id=$1 AND user_id=$2", [id, owner])).rows[0];
  if (!job) throw new Response("Observation not found.", { status: 404 });
  return job;
}

async function restored(id: string, owner: string, observerCode: string | null) {
  const status = await restoreObservationInputs(id, observerCode, owner);
  const job = (await query<JobRow>(`UPDATE jobs SET execution=NULL,state=$3,progress=$4,message=$5,error=NULL,updated_at=now()
    WHERE id=$1 AND user_id=$2 RETURNING *`, [id, owner, status.state, status.progress, status.message])).rows[0];
  return Response.json({ job: serializeJob(job) }, { status: 202, headers });
}

function failure(error: unknown) {
  if (error instanceof Response) return Response.json({ error: error.statusText || "Could not restore inputs." }, { status: error.status, headers });
  return Response.json({ error: "Could not restore inputs. Your saved observation is preserved." }, { status: 502, headers });
}
async function errorResponse(error: unknown) {
  if (error instanceof Response) return Response.json({ error: await error.text() }, { status: error.status, headers });
  return failure(error);
}

export async function GET(_request: Request, context: Context) {
  try {
    const user = await requireUser(), { id } = await context.params;
    await owned(id, user.id);
    return Response.json(await observationInputs(id), { headers });
  } catch (error) { return errorResponse(error); }
}

export async function POST(request: Request, context: Context) {
  let previous: JobRow | undefined;
  try {
    assertSameOrigin(request);
    const user = await requireUser(), { id } = await context.params;
    const job = await owned(id, user.id);
    const raw = await request.text();
    if (raw.length > 4 * 1024 ** 2 + 4096) throw new Response("The workspace transfer is too large.", { status: 413 });
    const body = JSON.parse(raw);
    if (body?.action === "offload") return await transaction(async client => {
      const current = (await client.query<JobRow>("SELECT * FROM jobs WHERE id=$1 AND user_id=$2 FOR UPDATE", [id, user.id])).rows[0];
      if (!current || current.state !== "ready" || current.submission || !isArchiveSource(current.source_name)
        || (current.execution ? current.execution.runtime !== "browser" || !body.attempt || current.execution.attempt !== body.attempt || !body.workspace
          : body.attempt || body.workspace)) throw new Response("Only an idle archive observation can release its inputs.", { status: 409 });
      const inputs = await observationInputs(id, "offload", body.workspace);
      if (!inputs.expired || inputs.restore !== "archive") throw new Response("Archive inputs are still in use.", { status: 409 });
      const saved = current.execution ? (await client.query<JobRow>("UPDATE jobs SET execution=NULL,updated_at=now() WHERE id=$1 RETURNING *", [id])).rows[0] : current;
      return Response.json({ job: { ...serializeJob(saved), inputs } }, { headers });
    });
    if (body?.action === "touch") return Response.json(await observationInputs(id, "touch"), { headers });
    if (body?.action !== "restore") throw new Response("Choose a valid input action.", { status: 400 });
    if (busy(job)) throw new Response("Wait for the active operation to finish.", { status: 409 });
    const over = await sourceAllowanceRefusal(user.id, body.auto === true);
    if (over) return Response.json({ error: over, storageLimit: true }, { status: 409, headers });
    if (body.auto === true) await reclaimForAutoRetry(user.id, job).catch(() => {});
    previous = await transaction(async client => {
      const current = (await client.query<JobRow>("SELECT * FROM jobs WHERE id=$1 AND user_id=$2 FOR UPDATE", [id, user.id])).rows[0];
      if (!current || busy(current)) throw new Response("The observation changed. Reload it before restoring inputs.", { status: 409 });
      await client.query("UPDATE jobs SET state='uploading',message='Restoring observation inputs',updated_at=now() WHERE id=$1", [id]);
      return current;
    });
    const response = await restored(id, user.id, user.observerCode);
    previous = undefined;
    return response;
  } catch (error) {
    if (previous) await query("UPDATE jobs SET state=$2,message=$3 WHERE id=$1 AND state='uploading'", [previous.id, previous.state, previous.message]);
    return errorResponse(error);
  }
}

//reattach same file to existing observation
export async function PUT(request: Request, context: Context) {
  let temporary = "", previous: JobRow | undefined;
  try {
    assertSameOrigin(request);
    const user = await requireUser(), { id } = await context.params;
    const job = await owned(id, user.id);
    if (busy(job) || !request.body) throw new Response("Wait for the active operation to finish.", { status: 409 });
    const inputs = await observationInputs(id);
    if (!inputs.expired || inputs.restore !== "upload") throw new Response("This observation does not need an uploaded input.", { status: 409 });
    const over = job.source_name.toLowerCase().endsWith(".txt") ? null : await sourceAllowanceRefusal(user.id);
    if (over) return Response.json({ error: over, storageLimit: true }, { status: 409, headers });
    const size = Number(job.source_size), report = job.source_name.toLowerCase().endsWith(".txt");
    const maximum = report ? 5_000_000 : Number(process.env.EXOPLANET_WORLD_MAX_UPLOAD_BYTES ?? 1024 ** 3);
    if (!Number.isSafeInteger(size) || size < 1 || size > maximum || !/^[a-f0-9]{64}$/.test(job.checksum_sha256 ?? "")) {
      throw new Response("The original input cannot be verified. Open this file as a new observation.", { status: 422 });
    }
    const root = process.env.EXOPLANET_WORLD_DATA_ROOT ?? join(process.cwd(), "runtime", "data");
    await requireStorageSpace(root, size);
    previous = await transaction(async client => {
      const current = (await client.query<JobRow>("SELECT * FROM jobs WHERE id=$1 AND user_id=$2 FOR UPDATE", [id, user.id])).rows[0];
      if (!current || busy(current)) throw new Response("The observation changed. Reload it before uploading inputs.", { status: 409 });
      await client.query("UPDATE jobs SET state='uploading',message='Verifying original input',updated_at=now() WHERE id=$1", [id]);
      return current;
    });
    const directory = join(/*stops turbopack tracing this path*/ root, id);
    await mkdir(directory, { recursive: true });
    const info = await lstat(directory);
    if (!info.isDirectory() || info.isSymbolicLink()) throw new Response("Invalid observation input directory.", { status: 409 });
    temporary = join(/*stops turbopack tracing this path*/ directory, `.input-restore-${randomUUID()}.tmp`);
    const file = await open(/*stops turbopack tracing this path*/ temporary, "wx"), hash = createHash("sha256");
    let received = 0, checked = 0;
    try {
      const reader = request.body.getReader();
      for (;;) {
        const next = await reader.read(); if (next.done) break;
        received += next.value.byteLength;
        if (received > size) throw new Response("Choose the original file for this observation.", { status: 422 });
        if (received - checked >= 16 * 1024 ** 2) { await requireStorageSpace(directory, next.value.byteLength); checked = received; }
        hash.update(next.value); await file.writeFile(next.value);
      }
    } finally { await file.close(); }
    if (received !== size || hash.digest("hex") !== job.checksum_sha256) throw new Response("This file differs from the original. Your saved selections were preserved.", { status: 422 });
    const destination = join(/*stops turbopack tracing this path*/ directory, report ? "input.txt" : "input.zip");
    if ((await lstat(destination).catch(() => null))?.isSymbolicLink()) throw new Response("Invalid observation input path.", { status: 409 });
    await rename(temporary, destination); temporary = "";
    const response = await restored(id, user.id, user.observerCode);
    previous = undefined;
    return response;
  } catch (error) {
    if (previous) await query("UPDATE jobs SET state=$2,message=$3 WHERE id=$1 AND state='uploading'", [previous.id, previous.state, previous.message]);
    return errorResponse(error);
  } finally { if (temporary) await rm(temporary, { force: true }).catch(() => {}); }
}
