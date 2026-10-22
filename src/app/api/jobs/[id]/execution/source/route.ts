import { createReadStream } from "node:fs";
import { createHash, randomUUID } from "node:crypto";
import { join } from "node:path";
import { mkdir, open, link, rm, lstat } from "node:fs/promises";
import { query } from "@/lib/db";
import type { JobRow } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { requireStorageSpace } from "@/lib/storage";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** Explicit Server selection transfers browser-only input without creating a new observation. */
export async function PUT(request: Request, context: { params: Promise<{ id: string }> }) {
  let temporary = "", claimed: { id: string; owner: string; attempt: string; state: string } | null = null;
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    const attempt = request.headers.get("x-browser-attempt");
    if (!/^[a-f0-9-]{36}$/.test(id) || !attempt || !request.body) throw new Response("Invalid observation transfer.", { status: 400 });
    const job = (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id])).rows[0];
    if (!job) throw new Response("Observation not found.", { status: 404 });
    if (job.execution?.runtime !== "browser" || job.execution.attempt !== attempt
      || !["ready", "failed", "cancelled"].includes(job.state) || job.submission && !["failed", "removed"].includes(job.submission.state)) {
      throw new Response("Wait for the active operation to finish before switching execution.", { status: 409 });
    }
    const report = job.source_name.toLowerCase().endsWith(".txt");
    const maximum = report ? 5_000_000 : Number((process.env.EXOPLANET_WORLD_MAX_UPLOAD_BYTES ?? process.env.EXORELAY_MAX_UPLOAD_BYTES) ?? 1024 ** 3);
    const expected = Number(job.source_size);
    if (!Number.isSafeInteger(expected) || expected < 1 || expected > maximum) throw new Response("This input exceeds the server upload limit.", { status: 413 });
    const root = (process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? join(process.cwd(), "runtime", "data");
    await requireStorageSpace(root, expected);
    const claim = await query(`UPDATE jobs SET state = 'uploading', message = 'Transferring original input to the server', updated_at = now()
      WHERE id = $1 AND user_id = $2 AND state = $3 AND execution->>'attempt' = $4
      AND (submission IS NULL OR submission->>'state' IN ('failed', 'removed')) RETURNING id`, [id, user.id, job.state, attempt]);
    if (!claim.rows.length) throw new Response("The observation changed. Retry the transfer.", { status: 409 });
    claimed = { id, owner: user.id, attempt, state: job.state };
    const directory = join(/* turbopackIgnore: true */ root, id);
    await mkdir(directory, { recursive: true });
    temporary = join(directory, `.browser-transfer-${randomUUID()}.tmp`);
    const file = await open(temporary, "wx"), hash = createHash("sha256");
    let size = 0, checked = 0;
    try {
      const reader = request.body.getReader();
      for (;;) {
        const next = await reader.read(); if (next.done) break;
        size += next.value.byteLength;
        if (size > expected || size > maximum) throw new Response("The original input size changed.", { status: 413 });
        if (size - checked >= 16 * 1024 ** 2) { await requireStorageSpace(directory, next.value.byteLength); checked = size; }
        hash.update(next.value); await file.writeFile(next.value);
      }
    } finally { await file.close(); }
    if (size !== expected || hash.digest("hex") !== job.checksum_sha256) throw new Response("The input does not match this observation. Your browser files are preserved.", { status: 422 });
    // Never replace an existing original archive. A concurrent identical transfer can reuse it.
    try { await link(temporary, join(directory, report ? "input.txt" : "input.zip")); }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
      const destination = join(directory, report ? "input.txt" : "input.zip");
      if (!(await lstat(destination)).isFile()) throw new Response("The server input is unavailable.", { status: 409 });
      const existing = createHash("sha256");
      for await (const chunk of createReadStream(destination)) existing.update(chunk);
      if (existing.digest("hex") !== job.checksum_sha256) throw new Response("The server input differs from this observation. Your original files were preserved.", { status: 409 });
    }
    return Response.json({ transferred: true });
  } catch (error) {
    if (error instanceof Response) return Response.json({ error: await error.text() }, { status: error.status });
    return Response.json({ error: "Could not transfer the original input. Your browser review is preserved." }, { status: 502 });
  } finally {
    if (temporary) await rm(temporary, { force: true }).catch(() => {});
    if (claimed) await query(`UPDATE jobs SET state = $3, message = 'Ready to switch execution', updated_at = now()
      WHERE id = $1 AND user_id = $2 AND state = 'uploading' AND execution->>'attempt' = $4`, [claimed.id, claimed.owner, claimed.state, claimed.attempt]);
  }
}
