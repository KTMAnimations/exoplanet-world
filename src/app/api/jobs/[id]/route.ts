import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { requireUser } from "@/lib/session";
import { getWorkerJob } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ id: string }> };

export async function GET(_request: Request, context: Context) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    const existing = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!existing.rows[0]) return NextResponse.json({ error: "Observation not found." }, { status: 404 });

    let logTail = "";
    try {
      const status = await getWorkerJob(id);
      if (status) {
        logTail = status.log_tail ?? "";
        await query(
          `UPDATE jobs SET
             state = $2, progress = $3, message = $4, target = $5, telescope = $6,
             observed_at = $7, frame_count = $8, artifacts = $9::jsonb, quality = $10::jsonb,
             error = $11,
             updated_at = now()
           WHERE id = $1`,
          [
            id,
            status.state,
            status.progress,
            status.message,
            status.target ?? null,
            status.telescope ?? null,
            status.observed_at ?? null,
            status.frame_count ?? null,
            JSON.stringify(status.artifacts ?? []),
            status.quality ? JSON.stringify(status.quality) : null,
            status.error ?? null,
          ],
        );
      }
    } catch {
      // Return the last durable status when the internal worker is restarting.
    }

    const refreshed = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    return NextResponse.json({ job: { ...serializeJob(refreshed.rows[0]), logTail } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not load this observation." }, { status: 500 });
  }
}
