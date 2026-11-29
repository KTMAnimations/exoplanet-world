import { createHash, randomBytes, randomUUID } from "node:crypto";
import { chmod, mkdir, open, rename, rm } from "node:fs/promises";
import { join } from "node:path";
import { NextResponse } from "next/server";
import { query, transaction } from "@/lib/db";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { serializeJob, type JobRow } from "@/lib/jobs";
import type { LocalExecution } from "@/lib/local-execution";
import { requireStorageSpace } from "@/lib/storage";
import { browserPlateSolve, importLocalResult } from "@/lib/worker";
import { privateWorkspaceAccess, unlockPrivateWorkspace } from "@/lib/discovery-access";
import { verifyBrowserSourceReceipt } from "@/lib/browser-source";
import { catalogHost } from "@/lib/reference-aids";

const UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
const SHA = /^[a-f0-9]{64}$/;
const hash = (value: string) => createHash("sha256").update(value).digest("hex");
const noStore = { "Cache-Control": "private, no-store" };
const rates = new Map<string, { until: number; count: number }>();
type Device = { id: string; user_id: string | null; name: string; port: number; observer_code: string | null; expires_at: Date; revoked_at: Date | null; runtime?: "browser" };

function enabled() { return (process.env.EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED ?? process.env.EXORELAY_LOCAL_EXECUTION_ENABLED) === "true"; }
function fail(message: string, status = 422): never { throw new Response(message, { status }); }
function uuid(value: unknown): string { if (typeof value !== "string" || !UUID.test(value)) fail("Invalid observation or attempt."); return value; }
function text(value: unknown, max: number, fallback = ""): string {
  if (value === undefined || value === null) return fallback;
  if (typeof value !== "string" || value.length > max || /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(value)) fail("Invalid local job metadata.");
  return value;
}
export async function localJson(request: Request, max = 16_384): Promise<Record<string, unknown>> {
  if (!request.headers.get("content-type")?.includes("application/json")) fail("Use application/json.", 415);
  const reader = request.body?.getReader();
  if (!reader) fail("Request body is missing.");
  const chunks: Uint8Array[] = []; let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read(); if (done) break;
      size += value.byteLength; if (size > max) { await reader.cancel(); fail("Request is too large.", 413); }
      chunks.push(value);
    }
    const body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    if (!body || typeof body !== "object" || Array.isArray(body)) fail("Invalid request.");
    return body;
  } catch (error) { if (error instanceof Response) throw error; fail("Invalid JSON request."); }
}

function pairingRate(request: Request, account?: string) {
  const now = Date.now();
  for (const [key, value] of rates) if (value.until < now) rates.delete(key);
  const key = hash(account ? `account:${account}` : `ip:${request.headers.get("x-real-ip") ?? "direct"}`);
  const value = rates.get(key) ?? { count: 0, until: now + 600_000 };
  if (++value.count > (account ? 15 : 100) || rates.size > 10_000) fail("Too many connection attempts. Try again in ten minutes.", 429);
  rates.set(key, value);
}

export async function requireLocalDevice(request: Request, pending = false): Promise<Device> {
  const token = request.headers.get("authorization")?.match(/^Bearer ([A-Za-z0-9_-]{43})$/)?.[1];
  if (!token) fail("Local computer authentication required.", 401);
  const result = await query<Device>(`SELECT d.*, a.observer_code FROM local_devices d
    LEFT JOIN aavso_accounts a ON a.user_id = d.user_id
    WHERE d.token_hash = $1 AND d.revoked_at IS NULL AND d.expires_at > now()`, [hash(token)]);
  const device = result.rows[0];
  if (!device) fail("This computer's connection expired or was revoked. Connect it again.", 401);
  if (!pending && (!device.user_id || !device.observer_code)) fail("Approve this computer in account settings first.", 428);
  // Publication holds a shared lock on this device. Presence is best effort:
  // another slot's heartbeat must not wait for a streaming upload to finish.
  await query(`UPDATE local_devices SET last_seen_at = now() WHERE id IN (
    SELECT id FROM local_devices WHERE id = $1 FOR UPDATE SKIP LOCKED
  )`, [device.id]);
  return device;
}

async function devices(request: Request) {
  const user = await requireUser();
  if (request.method === "GET") {
    if (!enabled()) return NextResponse.json({ enabled: false, devices: [] }, { headers: noStore });
    const result = await query("SELECT id, name, port, created_at, last_seen_at, expires_at FROM local_devices WHERE user_id = $1 AND revoked_at IS NULL AND expires_at > now() AND token_hash NOT LIKE 'browser:%' ORDER BY created_at DESC", [user.id]);
    return NextResponse.json({ enabled: true, devices: result.rows }, { headers: noStore });
  }
  assertSameOrigin(request);
  const body = await localJson(request);
  if (request.method === "DELETE") {
    await query("UPDATE local_devices SET revoked_at = now(), code_hash = NULL WHERE id = $1 AND user_id = $2", [uuid(body.id), user.id]);
    return NextResponse.json({ revoked: true }, { headers: noStore });
  }
  pairingRate(request, user.id);
  const code = text(body.code, 20).replace(/[-–\s]/g, "").toUpperCase();
  if (!/^[A-F0-9]{10}$/.test(code) || !user.observerCode) fail("Enter the connection code shown in the local workspace.");
  const result = await query(`UPDATE local_devices SET user_id = $1, code_hash = NULL, expires_at = now() + interval '90 days'
    WHERE code_hash = $2 AND user_id IS NULL AND revoked_at IS NULL AND expires_at > now() RETURNING id, name`, [user.id, hash(code)]);
  if (!result.rows[0]) fail("That code expired or was already used. Request a new code from the local workspace.", 409);
  return NextResponse.json({ connected: true, device: result.rows[0] }, { headers: noStore });
}

async function pair(request: Request) {
  if (request.method === "GET") {
    const device = await requireLocalDevice(request, true);
    return NextResponse.json({ connected: Boolean(device.user_id), user: device.user_id ? { id: device.user_id, observerCode: device.observer_code } : null }, { headers: noStore });
  }
  pairingRate(request);
  const body = await localJson(request);
  const name = text(body.name, 80).trim(); const port = body.port;
  if (!name || !Number.isInteger(port) || Number(port) < 1024 || Number(port) > 65535) fail("Invalid computer details.");
  const id = randomUUID(), token = randomBytes(32).toString("base64url"), code = randomBytes(5).toString("hex").toUpperCase();
  await query("DELETE FROM local_devices WHERE user_id IS NULL AND expires_at < now()");
  const created = await query(`INSERT INTO local_devices (id, token_hash, code_hash, name, port, expires_at)
    SELECT $1, $2, $3, $4, $5, now() + interval '10 minutes'
    WHERE (SELECT count(*) FROM local_devices WHERE user_id IS NULL) < 1000 RETURNING id`, [id, hash(token), hash(code), name, port]);
  if (!created.rows.length) fail("Connection service is busy. Try again shortly.", 429);
  return NextResponse.json({ id, token, code, verificationUrl: `/settings?localCode=${code}#local-computers`, expiresIn: 600 }, { status: 201, headers: noStore });
}

async function ownedJob(device: Device, id: string) {
  const result = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, device.user_id]);
  const job = result.rows[0];
  if (!job || job.execution?.kind !== "local" || job.execution.deviceId !== device.id) fail("Local observation not found.", 404);
  return job;
}

async function privateAccess(request: Request, device: Device) {
  const session = `local-device:${device.id}`;
  if (request.method === "GET") {
    return NextResponse.json({ signed_in: true, ...privateWorkspaceAccess(device.user_id!, session,
      request.headers.get("x-private-workspace-token") ?? "") }, { headers: noStore });
  }
  if (request.method === "DELETE") return NextResponse.json({ unlocked: false }, { headers: noStore });
  const body = await localJson(request, 4096);
  if (typeof body.password !== "string") fail("Enter the password.", 400);
  const token = await unlockPrivateWorkspace(device.user_id!, session, body.password);
  return NextResponse.json({ unlocked: true, token }, { headers: noStore });
}

async function register(request: Request, device: Device) {
  const body = await localJson(request);
  const id = uuid(body.jobId), attempt = uuid(body.attempt);
  const previous = body.previousAttempt == null ? null : uuid(body.previousAttempt);
  const takeControl = body.takeControl === true && device.runtime === "browser";
  const recovery = text(body.recoveryKey, 43);
  if (!/^[A-Za-z0-9_-]{43}$/.test(recovery)) fail("Invalid local observation recovery key.");
  const name = text(body.sourceName, 180).trim(); const checksum = text(body.checksumSha256, 64);
  if (!name || !/\.(zip|txt)$/i.test(name) || !SHA.test(checksum)
    || !Number.isSafeInteger(body.sourceSize) || Number(body.sourceSize) < 1 || Number(body.sourceSize) > 100 * 1024**3) fail("Invalid observation source.");
  const execution: LocalExecution = { kind: "local", deviceId: device.id, deviceName: device.name, port: device.port,
    ...(device.runtime ? { runtime: device.runtime } : {}), attempt, sequence: -1, phase: "computing", lastSeenAt: new Date().toISOString(), recoveryHash: hash(recovery) };
  return transaction(async client => {
    if ((await client.query("SELECT job_id FROM local_job_tombstones WHERE job_id = $1", [id])).rows.length) fail("This synced observation was deleted. Choose the data as a new local observation.", 409);
    const inserted = await client.query<JobRow>(`INSERT INTO jobs (id, user_id, source_name, source_size, checksum_sha256, state, progress, message, execution)
      SELECT $1, $2, $3, $4, $5, 'queued', 0, 'Inspecting on your computer', $6::jsonb WHERE $7::uuid IS NULL AND NOT $8::boolean ON CONFLICT (id) DO NOTHING RETURNING *`,
      [id, device.user_id, name, body.sourceSize, checksum, JSON.stringify(execution), takeControl ? null : previous, Boolean(body.adoptReceipt)]);
    let job = inserted.rows[0];
    if (!job) {
      const existing = await client.query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2 FOR UPDATE", [id, device.user_id]);
      job = existing.rows[0];
      if (job && !job.execution && device.runtime === "browser" && body.adoptReceipt) {
        const source = verifyBrowserSourceReceipt(body.adoptReceipt, device.user_id!, id, (process.env.EXOPLANET_WORLD_SESSION_SECRET ?? process.env.EXORELAY_SESSION_SECRET) ?? "");
        if (!source || source.checksum !== checksum || source.size !== body.sourceSize || source.name !== name
            || !["ready", "failed", "cancelled"].includes(job.state) || job.submission && !["failed", "removed"].includes(job.submission.state)) fail("The observation changed or its browser transfer expired. Open it again from Observations.", 409);
        job = (await client.query<JobRow>(`UPDATE jobs SET execution = $2::jsonb, source_size = $3, checksum_sha256 = $4,
          state = 'ready', progress = 18, message = 'Ready for review in your browser', error = NULL, updated_at = now()
          WHERE id = $1 AND execution IS NULL AND state IN ('ready', 'failed', 'cancelled') RETURNING *`,
          [id, JSON.stringify(execution), source.size, source.checksum])).rows[0];
      }
      if (!job || job.execution?.kind !== "local" || job.checksum_sha256 !== checksum
          || job.execution.recoveryHash !== hash(recovery)) fail("This observation belongs to another execution.", 409);
      if (job.execution.deviceId !== device.id) {
        const rebound = { ...job.execution, deviceId: device.id, deviceName: device.name, port: device.port, runtime: device.runtime, lastSeenAt: new Date().toISOString() };
        job = (await client.query<JobRow>("UPDATE jobs SET execution = $2::jsonb WHERE id = $1 RETURNING *", [id, JSON.stringify(rebound)])).rows[0];
      }
      if (job.execution!.attempt !== attempt) {
        // Recovery must never reset a result that finished while its tab was
        // unresponsive. Keep the completed attempt and serve its saved artifacts.
        if (takeControl && (job.state === "succeeded" || job.execution!.phase === "complete")) {
          return NextResponse.json({ job: serializeJob(job), attempt: job.execution!.attempt, completed: true }, { status: 202, headers: noStore });
        }
        if ((!takeControl && job.execution!.attempt !== previous) || job.state === "deleting" || job.submission && !["failed", "removed"].includes(job.submission.state)) fail("The observation changed or has a protected AAVSO submission. Create a new local observation.", 409);
        const updated = await client.query<JobRow>(`UPDATE jobs SET execution = $2::jsonb, state = 'queued', progress = 0,
          message = 'Preparing a new local attempt', artifacts = '[]'::jsonb, quality = NULL, error = NULL,
          submission = NULL, updated_at = now() WHERE id = $1 RETURNING *`, [id, JSON.stringify(execution)]);
        job = updated.rows[0];
      } else if (job.execution!.port !== device.port) {
        job = (await client.query<JobRow>("UPDATE jobs SET execution = jsonb_set(execution, '{port}', $2::jsonb) WHERE id = $1 RETURNING *", [id, String(device.port)])).rows[0];
      }
    }
    return NextResponse.json({ job: serializeJob(job), attempt }, { status: 202, headers: noStore });
  });
}

async function status(request: Request, device: Device, id: string) {
  const body = await localJson(request);
  const attempt = uuid(body.attempt); const sequence = body.sequence;
  if (!Number.isSafeInteger(sequence) || Number(sequence) < 0 || !Number.isInteger(body.progress)
      || Number(body.progress) < 0 || Number(body.progress) > 100
      || !["ready", "queued", "running", "failed", "cancelled", "succeeded"].includes(String(body.state))) fail("Invalid local progress.");
  const job = await ownedJob(device, id);
  if (job.execution!.attempt !== attempt) fail("This attempt was superseded.", 409);
  if (["cancelled", "deleting", "uploading"].includes(job.state) || job.execution!.phase === "complete" || job.execution!.sequence >= Number(sequence)) return NextResponse.json({ accepted: false }, { headers: noStore });
  const syncing = body.state === "succeeded";
  const syncError = syncing ? job.execution!.syncError || text(body.syncError, 2000) : "";
  const execution = { ...job.execution, sequence, phase: syncing ? "syncing" : "computing", lastSeenAt: new Date().toISOString(),
    ...(syncError ? { syncError } : {}) };
  const frameCount = body.frameCount;
  if (frameCount != null && (!Number.isSafeInteger(frameCount) || Number(frameCount) < 0 || Number(frameCount) > 100000)) fail("Invalid frame count.");
  const result = await query(`UPDATE jobs SET state = $4, progress = $5, message = $6, target = $7, telescope = $8,
    observed_at = $9, frame_count = $10, error = $11, execution = $12::jsonb, updated_at = now()
    WHERE id = $1 AND user_id = $2 AND execution->>'attempt' = $3
      AND (execution->>'sequence')::bigint < $13 AND execution->>'phase' <> 'complete'
      AND execution->>'syncError' IS NOT DISTINCT FROM $14
      AND state NOT IN ('cancelled', 'deleting', 'uploading') RETURNING id`,
    [id, device.user_id, attempt, syncing ? syncError ? "failed" : "running" : body.state, syncing ? 98 : body.progress,
      syncing ? syncError ? "Local reduction complete; account save failed" : "Uploading results from your computer" : text(body.message, 500), text(body.target, 80) || null,
      text(body.telescope, 200) || null, body.observedAt == null ? null : text(body.observedAt, 40), frameCount ?? null,
      syncError || text(body.error, 2000) || null, JSON.stringify(execution), sequence, job.execution!.syncError ?? null]);
  return NextResponse.json({ accepted: result.rows.length > 0 }, { headers: noStore });
}

async function results(request: Request, device: Device, id: string) {
  const attempt = uuid(request.headers.get("x-local-attempt"));
  const job = await ownedJob(device, id);
  if (job.execution!.attempt !== attempt || ["cancelled", "deleting"].includes(job.state)) fail("This attempt is no longer accepting results.", 409);
  if (job.execution!.phase === "complete") return NextResponse.json({ job: serializeJob(job) }, { headers: noStore });
  if (request.headers.get("content-type") !== "application/zip") fail("Upload a result ZIP.", 415);
  const limit = 512 * 1024**2;
  const expectedHash = request.headers.get("x-content-sha256");
  if (!expectedHash || !SHA.test(expectedHash)) fail("The package checksum is missing.");
  const directory = join(/* turbopackIgnore: true */ (process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? join(process.cwd(), "runtime", "data"), id);
  await requireStorageSpace(directory);
  await mkdir(directory, { recursive: true });
  const partial = join(directory, `.local-${randomUUID()}.partial`);
  const destination = join(directory, `local-${attempt}.zip`);
  try {
    const file = await open(partial, "wx", 0o600); const digest = createHash("sha256"); let size = 0, checked = 0;
    try {
      const reader = request.body?.getReader(); if (!reader) fail("Empty result package.");
      while (true) {
        const { done, value } = await reader.read(); if (done) break;
        size += value.byteLength; if (size > limit) { await reader.cancel(); fail("Result package exceeds 512 MiB.", 413); }
        if (size - checked > 16 * 1024**2) { await requireStorageSpace(directory, value.byteLength); checked = size; }
        digest.update(value); await file.write(value);
      }
    } finally { await file.close(); }
    if (!size || digest.digest("hex") !== expectedHash) fail("Result package checksum mismatch.");
    // The worker imports verified archives under a separate service user.
    // Grant only the private service group read access, regardless of umask.
    await chmod(partial, 0o640);
    // Hold the job lock through publication so revocation, deletion and new attempts cannot race a late upload.
    return await transaction(async client => {
      const current = (await client.query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2 FOR UPDATE", [id, device.user_id])).rows[0];
      const connection = (await client.query("SELECT id FROM local_devices WHERE id = $1 AND revoked_at IS NULL AND expires_at > now() FOR SHARE", [device.id])).rows[0];
      if (!connection || current?.execution?.attempt !== attempt || ["cancelled", "deleting"].includes(current.state)) fail("This attempt is no longer accepting results.", 409);
      if (current.execution.phase === "complete") return NextResponse.json({ job: serializeJob(current) }, { headers: noStore });
      await rename(partial, destination);
      try {
        const result = await importLocalResult(id, attempt, current.checksum_sha256!, device.observer_code!);
        const execution = { ...current.execution, phase: "complete", lastSeenAt: new Date().toISOString() };
        delete execution.syncError;
        const saved = await client.query<JobRow>(`UPDATE jobs SET state = 'succeeded', progress = 100, message = 'Local reduction complete',
          target = $3, telescope = $4, observed_at = $5, frame_count = $6, artifacts = $7::jsonb, quality = $8::jsonb,
          execution = $9::jsonb, error = NULL, updated_at = now() WHERE id = $1 AND user_id = $2 RETURNING *`,
          [id, device.user_id, result.metadata.target, result.metadata.telescope, result.metadata.observed_at,
            result.metadata.frame_count, JSON.stringify(result.artifacts), JSON.stringify(result.quality), JSON.stringify(execution)]);
        return NextResponse.json({ job: serializeJob(saved.rows[0]) }, { headers: noStore });
      } catch (error) {
        const message = error instanceof Response ? (await error.clone().text()).slice(0, 2000)
          : "Could not save the completed results. Retry saving from the browser where it finished.";
        const execution = { ...current.execution, phase: "syncing", syncError: message };
        await client.query(`UPDATE jobs SET state = 'failed', message = 'Local reduction complete; account save failed',
          error = $3, execution = $4::jsonb, updated_at = now() WHERE id = $1 AND user_id = $2`,
          [id, device.user_id, message, JSON.stringify(execution)]);
        if (!(error instanceof Response)) console.error("Local result import failed", error instanceof Error ? error.message : "Unknown error");
        return NextResponse.json({ error: message }, { status: error instanceof Response ? error.status : 503, headers: noStore });
      } finally { await rm(destination, { force: true }); }
    });
  } finally { await rm(partial, { force: true }); }
}

export async function handleLocalRequest(request: Request, action: string[]) {
  try {
    if (action.join("/") === "devices" && request.method === "GET") return await devices(request);
    if (!enabled()) fail("Local execution has not been enabled on this server.", 503);
    if (action.join("/") === "devices" && ["POST", "DELETE"].includes(request.method)) return await devices(request);
    if (action.join("/") === "pair" && ["POST", "GET"].includes(request.method)) return await pair(request);
    const device = await requireLocalDevice(request);
    if (action.join("/") === "access" && ["GET", "POST", "DELETE"].includes(request.method)) return await privateAccess(request, device);
    if (action.join("/") === "jobs" && request.method === "POST") return await register(request, device);
    if (action.length === 3 && action[0] === "jobs" && request.method === "POST") {
      const id = uuid(action[1]);
      if (action[2] === "status") return await status(request, device, id);
      if (action[2] === "results") return await results(request, device, id);
    }
    fail("Local endpoint not found.", 404);
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers: noStore });
    console.error("Local execution request failed", error instanceof Error ? error.message : "Unknown error");
    return NextResponse.json({ error: "Could not synchronize this computer. Retry shortly." }, { status: 503, headers: noStore });
  }
}

/** Same-origin browser sessions use the website login, never helper bearer tokens. */
export async function handleBrowserRequest(request: Request, action: string[]) {
  try {
    if (request.method !== "GET") assertSameOrigin(request);
    const user = await requireUser();
    if (!enabled()) fail("Local execution has not been enabled on this server.", 503);
    if (!user.observerCode) fail("Connect your AAVSO observer code first.", 428);
    const id = uuid(request.headers.get("x-browser-device"));
    const marker = `browser:${hash(`${user.id}:${id}`)}`;
    if (action.join("/") === "session" && request.method === "POST") {
      await query(`INSERT INTO local_devices (id, token_hash, name, port, user_id, expires_at)
        VALUES ($1, $2, 'This browser', 8765, $3, now() + interval '90 days')
        ON CONFLICT (id) DO UPDATE SET expires_at = now() + interval '90 days', last_seen_at = now()
        WHERE local_devices.user_id = $3 AND local_devices.token_hash = $2 AND local_devices.revoked_at IS NULL`, [id, marker, user.id]);
    }
    const row = (await query<Device>(`SELECT d.*, a.observer_code FROM local_devices d
      JOIN aavso_accounts a ON a.user_id = d.user_id
      WHERE d.id = $1 AND d.user_id = $2 AND d.token_hash = $3 AND d.revoked_at IS NULL AND d.expires_at > now()`, [id, user.id, marker])).rows[0];
    if (!row) fail("This browser session expired. Reconnect the browser workspace.", 401);
    const device: Device = { ...row, runtime: "browser" };
    if (action.length === 3 && action[0] === "jobs" && action[2] === "solve") {
      const job = await ownedJob(device, uuid(action[1]));
      if (job.execution?.runtime !== "browser") fail("Browser observation not found.", 404);
      let context: Record<string, unknown>;
      try {
        const value = new URL(request.url).searchParams.get("context") ?? "";
        if (value.length > 4096) fail("Invalid plate-solving context.");
        context = JSON.parse(value);
        if (!context || Array.isArray(context) || typeof context !== "object") fail("Invalid plate-solving context.");
      } catch { fail("Invalid plate-solving context."); }
      if (uuid(context.attempt) !== job.execution.attempt) fail("This browser attempt was superseded.", 409);
      if (typeof context.reference_file !== "string" || !context.reference_file.length || context.reference_file.length > 260
        || typeof context.revision !== "string" || !SHA.test(context.revision)
        || typeof context.planet_name !== "string" || !catalogHost(context.planet_name)
        || typeof context.calibrated !== "boolean" || !["auto", "astap", "local-astrometry.net"].includes(String(context.solver))) fail("Choose a reference frame and full planet name.");
      // A stopped or failed reduction returns to review in the browser while the account still records how it ended.
      if (request.method === "POST" && !["ready", "failed", "cancelled"].includes(job.state)) fail("Plate solving is available before starting EXOTIC.", 409);
      let image: Uint8Array | undefined;
      if (request.method === "POST") {
        if (request.headers.get("content-type") !== "application/fits") fail("Send one reference FITS image.", 415);
        const reader = request.body?.getReader(); if (!reader) fail("Reference image is missing.");
        const chunks: Uint8Array[] = []; let size = 0;
        while (true) {
          const { done, value } = await reader.read(); if (done) break;
          size += value.byteLength;
          if (size > 68 * 1024**2) { await reader.cancel(); fail("The reference image exceeds the plate-solving limit.", 413); }
          chunks.push(value);
        }
        image = Buffer.concat(chunks);
      }
      const result = await browserPlateSolve(job.id, context, request.method, image);
      return NextResponse.json(result, { headers: noStore });
    }
    if (action.join("/") === "session") return NextResponse.json({ connected: true }, { headers: noStore });
    if (action.join("/") === "jobs" && request.method === "POST") return await register(request, device);
    if (action.length === 3 && action[0] === "jobs" && request.method === "POST") {
      if (action[2] === "status") return await status(request, device, uuid(action[1]));
      if (action[2] === "results") return await results(request, device, uuid(action[1]));
    }
    fail("Browser endpoint not found.", 404);
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers: noStore });
    console.error("Browser request failed", error instanceof Error ? error.message : "Unknown error");
    return NextResponse.json({ error: "Could not synchronize browser results. Your files remain in this browser." }, { status: 503, headers: noStore });
  }
}
