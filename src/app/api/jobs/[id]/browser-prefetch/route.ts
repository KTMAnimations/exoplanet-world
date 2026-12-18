import { query } from "@/lib/db";
import type { JobRow } from "@/lib/jobs";
import { isArchiveSource } from "@/lib/archive-providers";
import { requireUser } from "@/lib/session";
import { getWorkerBrowserPrefetch } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request, context: {params: Promise<{id: string}>}) {
  try {
    const user = await requireUser(), {id} = await context.params;
    if (!/^[a-f0-9-]{36}$/.test(id)) throw new Response("Observation not found.", {status:404});
    const job = (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id,user.id])).rows[0];
    if (!job) throw new Response("Observation not found.", {status:404});
    if ((process.env.EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED ?? process.env.EXORELAY_LOCAL_EXECUTION_ENABLED) !== "true") throw new Response("Local execution unavailable.", {status:503});
    if (job.execution || job.progress >= 19 || !["queued","running","ready","failed","cancelled"].includes(job.state)
      || !isArchiveSource(job.source_name)
      || job.submission && !["failed","removed"].includes(job.submission.state)) throw new Response("Only an archive import can be copied while downloading.", {status:409});
    const params = new URL(request.url).searchParams;
    if ([...params.keys()].some(key => !["frame","selection","token"].includes(key))
      || params.has("token") && (!/^[a-f0-9-]{36}$/.test(params.get("token")!) || params.has("frame"))
      || params.has("frame") && (!/^\d{1,5}$/.test(params.get("frame")!) || Number(params.get("frame")) >= 10_000 || !/^[a-f0-9]{64}$/.test(params.get("selection") ?? ""))) {
      throw new Response("Invalid archive input request.", {status:400});
    }
    const source = await getWorkerBrowserPrefetch(id, params, request.signal);
    const headers = new Headers({"Content-Type":source.headers.get("content-type") ?? "application/json",
      "Cache-Control":"private, no-store", "X-Content-Type-Options":"nosniff", "X-Accel-Buffering":"no"});
    for (const key of ["content-length","x-browser-source-sha256"]) if (source.headers.has(key)) headers.set(key,source.headers.get(key)!);
    return new Response(source.body, {status:source.status,headers});
  } catch (error) {
    return Response.json({error:error instanceof Response ? await error.text() : "Could not copy archive inputs."},
      {status:error instanceof Response ? error.status : 502, headers:{"Cache-Control":"private, no-store"}});
  }
}
