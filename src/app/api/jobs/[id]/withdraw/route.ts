import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { receiptUrl } from "@/lib/aavso-submission-state";
import { aavsoSession } from "@/lib/aavso-session";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { withdrawAavso } from "@/lib/submission";
import { workerAction } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 180;

const headers = { "Cache-Control": "no-store, private" };
const STATUS = { missing: 200, withdrawn: 200, mismatch: 409, busy: 429, reconnect: 428, failed: 502, unconfirmed: 502 } as const;

/** Deletes this observation's record from AAVSO for its observer. The person confirms in the page before this is called. */
export async function POST(request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    if (Number(request.headers.get("content-length") ?? 0) > 1024) return NextResponse.json({ error: "Request is too large." }, { status: 413, headers });
    const body = await request.json().catch(() => null) as { confirm?: unknown } | null;
    if (body?.confirm !== true) return NextResponse.json({ error: "Confirm the withdrawal first." }, { status: 400, headers });
    const { id } = await context.params;
    const job = (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id])).rows[0];
    if (!job) return NextResponse.json({ error: "Observation not found." }, { status: 404, headers });
    const previous = job.submission;
    const receipt = previous?.state === "submitted" ? receiptUrl(previous.receiptUrl) : null;
    const record = Number(receipt && new URL(receipt).pathname.match(/\/(\d{1,10})\/?$/)?.[1]);
    const report = (job.artifacts ?? []).find(artifact => artifact.kind === "report");
    if (!previous || !record || !report) return NextResponse.json({ error: "This observation has no AAVSO record to withdraw." }, { status: 409, headers });
    if (!user.observerCode) return NextResponse.json({ error: "Connect AAVSO before withdrawing.", reconnect: true }, { status: 428, headers });
    const browserSession = await aavsoSession(user.id);
    if (!browserSession) return NextResponse.json({ error: "Sign in to AAVSO before withdrawing.", reconnect: true }, { status: 428, headers });
    // An accepted submission's results may be archived. The service compares the report file with AAVSO's copy.
    await workerAction(id, "submission-files", "POST", { receipt_check: true });
    const result = await withdrawAavso({ jobId: id, ownerId: user.id, browserSession, observerCode: user.observerCode, record, reportPath: report.path });
    if (result.status !== "withdrawn" && result.status !== "missing") {
      return NextResponse.json({ error: result.message, reconnect: result.status === "reconnect" }, { status: STATUS[result.status], headers });
    }
    const removed = { ...previous, state: "removed", removedAt: new Date().toISOString(), message: "Removed from AAVSO. Your reduction and downloads are still saved." };
    const saved = await query<JobRow>("UPDATE jobs SET submission = $3::jsonb, updated_at = now() WHERE id = $1 AND user_id = $2 AND submission = $4::jsonb RETURNING *",
      [id, user.id, JSON.stringify(removed), JSON.stringify(previous)]);
    const current = saved.rows[0] ?? (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id])).rows[0] ?? job;
    return NextResponse.json({ job: serializeJob(current) }, { headers });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers });
    return NextResponse.json({ error: "Could not reach AAVSO. Nothing was changed here; check your AAVSO records." }, { status: 502, headers });
  }
}
