import { query } from "@/lib/db";
import type { JobRow } from "@/lib/jobs";
import { requireUser } from "@/lib/session";
import { getWorkerBrowserSource } from "@/lib/worker";
import { browserSourceReceipt } from "@/lib/browser-source";
import { BROWSER_MAX_SOURCE_BYTES } from "@/lib/reduction-execution";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function GET(request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    if (!/^[a-f0-9-]{36}$/.test(id)) throw new Response("Observation not found.", { status: 404 });
    const job = (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id])).rows[0];
    if (!job) throw new Response("Observation not found.", { status: 404 });
    if (process.env.EXORELAY_LOCAL_EXECUTION_ENABLED !== "true") throw new Response("Browser account synchronization is unavailable. Choose On the server.", { status: 503 });
    const secret = process.env.EXORELAY_SESSION_SECRET ?? "";
    if (secret.length < 32) throw new Response("Browser transfer is unavailable. Choose On the server.", { status: 503 });
    if (job.state !== "ready" || job.execution || job.submission && !["failed", "removed"].includes(job.submission.state)) throw new Response("Only an observation waiting for review can move to this browser.", { status: 409 });
    const info = new URL(request.url).searchParams.get("info") === "true";
    const source = await getWorkerBrowserSource(id, info);
    if (info) return Response.json(await source.json(), { headers: { "Cache-Control": "private, no-store" } });
    const size = Number(source.headers.get("content-length"));
    const checksum = source.headers.get("x-browser-source-sha256") ?? "";
    if (!Number.isSafeInteger(size) || size <= 0 || size > BROWSER_MAX_SOURCE_BYTES || !/^[a-f0-9]{64}$/.test(checksum)) {
      await source.body?.cancel(); throw new Response("This observation needs server execution.", { status: 413 });
    }
    const name = job.source_name.trim();
    const receipt = browserSourceReceipt({ owner: user.id, jobId: id, checksum, size, name }, secret);
    return new Response(source.body, { headers: { "Content-Type": source.headers.get("content-type") ?? "application/zip", "Content-Length": String(size),
      "X-Observation-Name": encodeURIComponent(name), "X-Browser-Source-Receipt": receipt, "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" } });
  } catch (error) {
    if (error instanceof Response) return Response.json({ error: await error.text() }, { status: error.status, headers: { "Cache-Control": "private, no-store" } });
    return Response.json({ error: "Could not open this observation in the browser. Retry or choose On the server." }, { status: 502 });
  }
}
