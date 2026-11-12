import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { startWorkerJob } from "@/lib/worker";
import type { ReductionSelection } from "@/lib/reduction-selection";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ id: string }> };

export async function POST(request: Request, context: Context) {
  let claimed: { id: string; owner: string } | null = null;
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    if (!user.observerCode) {
      return NextResponse.json({ error: "Connect AAVSO before starting EXOTIC." }, { status: 409 });
    }

    const existing = await query<JobRow>(
      "SELECT * FROM jobs WHERE id = $1 AND user_id = $2",
      [id, user.id],
    );
    const job = existing.rows[0];
    if (!job) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    if (job.execution?.kind === "local") return NextResponse.json({ error: "Start this observation in the browser where it runs." }, { status: 409 });
    if (job.state !== "ready") {
      return NextResponse.json({ error: "This observation is not waiting to run." }, { status: 409 });
    }

    const body = await request.json().catch(() => null) as { selection?: ReductionSelection } | null;
    if (!body?.selection) {
      return NextResponse.json({ error: "Select the target and comparison stars before starting EXOTIC." }, { status: 400 });
    }
    const claim = await query<JobRow>(`UPDATE jobs SET state = 'queued', progress = 19, message = 'Starting EXOTIC on the server', updated_at = now()
      WHERE id = $1 AND user_id = $2 AND state = 'ready' AND execution IS NULL RETURNING *`, [id, user.id]);
    if (!claim.rows[0]) throw new Response("The observation changed. Reload before starting EXOTIC.", { status: 409 });
    claimed = { id, owner: user.id };
    const status = await startWorkerJob(id, user.observerCode, body.selection);
    claimed = null;
    await query(
      `UPDATE jobs SET state = $2, progress = $3, message = $4, error = NULL, updated_at = now()
        WHERE id = $1 AND user_id = $5 AND state NOT IN ('cancelled', 'deleting')`,
      [id, status.state, status.progress, status.message, user.id],
    );
    const refreshed = await query<JobRow>(
      "SELECT * FROM jobs WHERE id = $1 AND user_id = $2",
      [id, user.id],
    );
    if (!refreshed.rows[0]) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    return NextResponse.json({ job: serializeJob(refreshed.rows[0]) }, { status: 202 });
  } catch (error) {
    if (claimed) await query(`UPDATE jobs SET state = 'ready', progress = 18, message = 'Ready for star review', updated_at = now()
      WHERE id = $1 AND user_id = $2 AND state = 'queued' AND progress = 19 AND execution IS NULL`, [claimed.id, claimed.owner]);
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    console.error("Could not start EXOTIC", error);
    return NextResponse.json(
      { error: "Could not start EXOTIC. Try again." },
      { status: 502 },
    );
  }
}
