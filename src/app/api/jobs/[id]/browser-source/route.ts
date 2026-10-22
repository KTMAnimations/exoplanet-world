import { query } from "@/lib/db";
import type { JobRow } from "@/lib/jobs";
import { requireUser } from "@/lib/session";
import { getWorkerBrowserSource } from "@/lib/worker";
import { browserSourceReceipt } from "@/lib/browser-source";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function GET(_request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    if (!/^[a-f0-9-]{36}$/.test(id)) throw new Response("Observation not found.", { status: 404 });
    const job = (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id])).rows[0];
    if (!job) throw new Response("Observation not found.", { status: 404 });
    if ((process.env.EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED ?? process.env.EXORELAY_LOCAL_EXECUTION_ENABLED) !== "true") throw new Response("Browser account synchronization is unavailable. Choose On the server.", { status: 503 });
    const secret = (process.env.EXOPLANET_WORLD_SESSION_SECRET ?? process.env.EXORELAY_SESSION_SECRET) ?? "";
    if (secret.length < 32) throw new Response("Browser transfer is unavailable. Choose On the server.", { status: 503 });
    if (!["ready", "failed", "cancelled"].includes(job.state) || job.execution || job.submission && !["failed", "removed"].includes(job.submission.state)) throw new Response("Only an observation waiting for review can move to this browser.", { status: 409 });
    const source = await getWorkerBrowserSource(id);
    const size = Number(source.headers.get("content-length"));
    const checksum = source.headers.get("x-browser-source-sha256") ?? "";
    if (!Number.isSafeInteger(size) || size <= 0 || !/^[a-f0-9]{64}$/.test(checksum)) {
      await source.body?.cancel(); throw new Response("The observation transfer could not be verified.", { status: 502 });
    }
    const name = job.source_name.trim();
    const receipt = browserSourceReceipt({ owner: user.id, jobId: id, checksum, size, name }, secret);
    return new Response(source.body, { headers: { "Content-Type": source.headers.get("content-type") ?? "application/zip", "Content-Length": String(size),
      "X-Observation-Name": encodeURIComponent(name), ...(job.target ? { "X-Observation-Target": encodeURIComponent(job.target) } : {}), "X-Browser-Source-Receipt": receipt, "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" } });
  } catch (error) {
    if (error instanceof Response) return Response.json({ error: await error.text() }, { status: error.status, headers: { "Cache-Control": "private, no-store" } });
    return Response.json({ error: "Could not open this observation in the browser. Retry or choose On the server." }, { status: 502 });
  }
}
