import { query } from "@/lib/db";
import type { JobRow } from "@/lib/jobs";
import { isArchiveSource } from "@/lib/archive-providers";
import { requireUser } from "@/lib/session";
import { getWorkerBrowserSource } from "@/lib/worker";
import { browserSourceReceipt } from "@/lib/browser-source";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

function sourceMetadata(name: string, size: number, checksum: string, receipt: string) {
  return Response.json({ cached: true }, { headers: {
    "X-Observation-Name": encodeURIComponent(name), "X-Observation-Size": String(size),
    "X-Browser-Source-Sha256": checksum, "X-Browser-Source-Receipt": receipt,
    "X-Browser-Source-Cached": "true", "Cache-Control": "private, no-store",
  } });
}

export async function GET(request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    if (!/^[a-f0-9-]{36}$/.test(id)) throw new Response("Observation not found.", { status: 404 });
    const job = (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id])).rows[0];
    if (!job) throw new Response("Observation not found.", { status: 404 });
    if ((process.env.EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED ?? process.env.EXORELAY_LOCAL_EXECUTION_ENABLED) !== "true") throw new Response("Browser account synchronization is unavailable. Choose On the server.", { status: 503 });
    const secret = (process.env.EXOPLANET_WORLD_SESSION_SECRET ?? process.env.EXORELAY_SESSION_SECRET) ?? "";
    if (secret.length < 32) throw new Response("Browser transfer is unavailable. Choose On the server.", { status: 503 });
    const params = new URL(request.url).searchParams;
    const prepare = params.get("prepare") === "true";
    const disk = params.get("disk") === "true";
    const metadata = params.get("metadata") === "true" && !params.has("frame");
    const submissionProtected = job.submission && !["failed", "removed"].includes(job.submission.state);
    // Older tabs renew the original receipt before registering a new attempt,
    // even after adoption. The account already holds the verified source identity.
    if (disk && metadata && !prepare && !params.has("cached") && job.execution?.kind === "local"
        && job.execution.runtime === "browser" && job.state !== "deleting" && !submissionProtected) {
      const name = job.source_name.trim(), size = Number(job.source_size), checksum = job.checksum_sha256;
      if (!checksum || !/^[a-f0-9]{64}$/.test(checksum) || !Number.isSafeInteger(size) || size <= 0)
        throw new Response("The account has no verified source for this observation.", { status: 409 });
      return sourceMetadata(name, size, checksum, browserSourceReceipt({ owner: user.id, jobId: id, name, size, checksum }, secret));
    }
    const importing = prepare && ["queued","running"].includes(job.state) && job.progress < 19 && isArchiveSource(job.source_name);
    if ((!importing && !["ready", "failed", "cancelled"].includes(job.state)) || job.execution || submissionProtected) throw new Response("Only an observation waiting for review can move to this browser.", { status: 409 });
    const frame = params.has("frame") ? Number(params.get("frame")) : undefined;
    if (frame !== undefined && (!disk || !Number.isInteger(frame) || frame < 0 || frame >= 10_000 || !/^[a-f0-9]{64}$/.test(params.get("source") ?? ""))) {
      throw new Response("Invalid original frame request.", { status: 400 });
    }
    if (params.has('cached')) {
      const checksum = params.get('cached') ?? '', size = Number(params.get('size'));
      if (frame !== undefined || !/^[a-f0-9]{64}$/.test(checksum) || !Number.isSafeInteger(size) || size <= 0) throw new Response('Invalid cached original reference.', { status: 400 });
      if (checksum !== job.checksum_sha256 || size !== Number(job.source_size)) return Response.json({ cacheMiss: true }, { status: 409, headers: { 'Cache-Control': 'private, no-store' } });
      const name = job.source_name.trim();
      return sourceMetadata(name, size, checksum, browserSourceReceipt({ owner: user.id, jobId: id, checksum, size, name }, secret));
    }
    const source = await getWorkerBrowserSource(id, { disk, frame, metadata, prepare, source: params.get("source") ?? undefined, signal: request.signal });
    if (frame !== undefined && (!Number.isSafeInteger(Number(source.headers.get("content-length")))
      || Number(source.headers.get("content-length")) <= 0 || !/^[a-f0-9]{64}$/.test(source.headers.get("x-browser-source-sha256") ?? ""))) {
      await source.body?.cancel(); throw new Response("The original frame transfer could not be verified.", { status: 502 });
    }
    if (frame !== undefined) return new Response(source.body, { headers: { "Content-Type": "application/fits",
      "Content-Length": source.headers.get("content-length")!, "X-Browser-Source-Sha256": source.headers.get("x-browser-source-sha256")!,
      "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" } });
    const size = Number(source.headers.get("x-browser-source-size") ?? source.headers.get("content-length"));
    const checksum = source.headers.get("x-browser-source-sha256") ?? "";
    if (!Number.isSafeInteger(size) || size <= 0 || !/^[a-f0-9]{64}$/.test(checksum)) {
      await source.body?.cancel(); throw new Response("The observation transfer could not be verified.", { status: 502 });
    }
    const name = job.source_name.trim();
    const receipt = browserSourceReceipt({ owner: user.id, jobId: id, checksum, size, name }, secret);
    if (metadata) {
      await source.body?.cancel();
      return sourceMetadata(name, size, checksum, receipt);
    }
    return new Response(source.body, { headers: { "Content-Type": source.headers.get("content-type") ?? "application/zip", "Content-Length": source.headers.get("content-length")!, "X-Observation-Size": String(size),
      "X-Observation-Name": encodeURIComponent(name), ...(job.target ? { "X-Observation-Target": encodeURIComponent(job.target) } : {}), "X-Browser-Source-Receipt": receipt, "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" } });
  } catch (error) {
    if (error instanceof Response) return Response.json({ error: await error.text() }, { status: error.status, headers: { "Cache-Control": "private, no-store" } });
    return Response.json({ error: "Could not open this observation in the browser. Retry or choose On the server." }, { status: 502 });
  }
}
