import { query } from "@/lib/db";
import { serializeJob, type JobRow } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { getWorkerReview, workerAction } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** Release an idle browser review back to its original server dataset. */
export async function POST(request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    const body = await request.json().catch(() => null);
    if (!/^[a-f0-9-]{36}$/.test(id) || body?.execution !== "server" || typeof body.attempt !== "string") {
      throw new Response("Invalid execution choice.", { status: 400 });
    }
    const job = (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id])).rows[0];
    if (!job) throw new Response("Observation not found.", { status: 404 });
    if (job.state !== "ready" || job.submission && !["failed", "removed"].includes(job.submission.state)
      || job.execution && (job.execution.runtime !== "browser" || job.execution.attempt !== body.attempt)) {
      throw new Response("Only an observation waiting for review can switch execution.", { status: 409 });
    }
    // The browser may be the only place with the input. Never release its
    // execution unless the original server review is still available.
    if (job.source_name.toLowerCase().endsWith(".txt")) await workerAction(id, "report", "GET");
    else await getWorkerReview(id);
    const updated = await query<JobRow>(`UPDATE jobs SET execution = NULL, message = 'Ready for review on the server',
      progress = 18, error = NULL, updated_at = now() WHERE id = $1 AND user_id = $2 AND state = 'ready'
      AND (execution IS NULL OR execution->>'attempt' = $3)
      AND (submission IS NULL OR submission->>'state' IN ('failed', 'removed')) RETURNING *`, [id, user.id, body.attempt]);
    if (!updated.rows[0]) throw new Response("The observation changed. Reload before switching execution.", { status: 409 });
    return Response.json({ job: serializeJob(updated.rows[0]) }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return Response.json({ error: await error.text() }, { status: error.status });
    return Response.json({ error: "Could not reopen the original server data. Your browser review is preserved." }, { status: 502 });
  }
}
