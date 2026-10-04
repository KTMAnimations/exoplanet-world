import { randomUUID } from "node:crypto";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { submissionAttemptExpired, type Artifact, type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { submissionProgress, submitAavso, type SubmissionServiceResult } from "@/lib/submission";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 180;

type Context = { params: Promise<{ id: string }> };
type SubmitBody = { username?: unknown; password?: unknown; consent?: unknown };

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function preferredEquipment(profile: unknown, telescope: string | null) {
  if (!profile || typeof profile !== "object") return null;
  const root = (profile as { equipment?: unknown }).equipment;
  const matches: Array<{ id: string; name: string }> = [];
  const visit = (value: unknown, depth = 0) => {
    if (!value || depth > 5) return;
    if (Array.isArray(value)) {
      value.forEach((item) => visit(item, depth + 1));
      return;
    }
    if (typeof value !== "object") return;
    const item = value as Record<string, unknown>;
    const rawId = item.id ?? item.pk ?? item.equipment_id ?? item.equipmentId;
    const rawName = item.name ?? item.equipment_name ?? item.label ?? item.title;
    if ((typeof rawId === "number" || typeof rawId === "string") && typeof rawName === "string") {
      matches.push({ id: String(rawId), name: rawName });
    }
    Object.values(item).forEach((nested) => visit(nested, depth + 1));
  };
  visit(root);
  if (matches.length === 1) return matches[0];
  const needle = (telescope ?? "").toLowerCase();
  return matches.find((item) => needle && item.name.toLowerCase().includes(needle)) ?? null;
}

function submissionArtifacts(artifacts: Artifact[]) {
  const report = artifacts.find((artifact) => artifact.kind === "report");
  const images = artifacts
    .filter((artifact) => artifact.kind === "plot" || artifact.kind === "image")
    .slice(0, 3);
  return { report, images };
}

function publicResult(result: SubmissionServiceResult) {
  const receipt = result.receipt_url;
  if (!receipt) return null;
  try {
    const url = new URL(receipt);
    return url.protocol === "https:" && ["apps.aavso.org", "app.aavso.org"].includes(url.hostname)
      ? url.toString()
      : null;
  } catch {
    return null;
  }
}

function responseStatus(result: SubmissionServiceResult) {
  if (result.status === "submitted") return 200;
  if (result.status === "invalid_credentials") return 401;
  if (result.status === "interaction_required") return 428;
  if (result.status === "setup_mismatch") return 409;
  if (result.status === "rejected") return 422;
  return 409;
}

export async function GET(_request: Request, context: Context) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    const existing = await query<{ id: string }>(
      "SELECT id FROM jobs WHERE id = $1 AND user_id = $2",
      [id, user.id],
    );
    if (!existing.rows[0]) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const progress = await submissionProgress(id);
    return NextResponse.json({ progress }, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ progress: null }, { headers: { "Cache-Control": "no-store" } });
  }
}

export async function POST(request: Request, context: Context) {
  let attemptId = "";
  let jobId = "";
  let userId = "";
  let requestStarted = false;
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    userId = user.id;
    const contentLength = Number(request.headers.get("content-length") ?? 0);
    if (contentLength > 8_192) {
      return NextResponse.json({ error: "Submission request is too large." }, { status: 413 });
    }
    const body = (await request.json()) as SubmitBody;
    const username = typeof body.username === "string" ? body.username.trim().toLowerCase() : "";
    const password = typeof body.password === "string" ? body.password : "";
    if (!EMAIL.test(username) || username.length > 254) {
      return NextResponse.json({ error: "Enter the email address for your AAVSO account." }, { status: 400 });
    }
    if (!password || password.length > 512) {
      return NextResponse.json({ error: "Enter your AAVSO password." }, { status: 400 });
    }
    if (body.consent !== true) {
      return NextResponse.json({ error: "Accept the AAVSO data-sharing terms before submitting." }, { status: 400 });
    }

    ({ id: jobId } = await context.params);
    const existing = await query<JobRow>(
      "SELECT * FROM jobs WHERE id = $1 AND user_id = $2",
      [jobId, user.id],
    );
    const job = existing.rows[0];
    if (!job) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    if (job.state !== "succeeded" || !job.quality) {
      return NextResponse.json({ error: "Finish and review the reduction before submitting." }, { status: 409 });
    }
    if (!user.observerCode) {
      return NextResponse.json({ error: "Connect AAVSO before submitting." }, { status: 409 });
    }
    if (job.submission?.state === "submitted") {
      return NextResponse.json({ error: "This observation was already submitted to AAVSO." }, { status: 409 });
    }
    if (job.submission?.state === "uncertain") {
      return NextResponse.json(
        { error: "A previous attempt has no receipt. Check AAVSO before trying again." },
        { status: 409 },
      );
    }
    if (job.submission?.state === "submitting") {
      if (submissionAttemptExpired(job.submission)) {
        const uncertain = {
          ...job.submission,
          state: "uncertain",
          message: "The submission connection ended before AAVSO returned a receipt.",
        };
        const recovered = await query<JobRow>(
          `UPDATE jobs SET submission = $3::jsonb, updated_at = now()
            WHERE id = $1 AND user_id = $2
            RETURNING *`,
          [jobId, user.id, JSON.stringify(uncertain)],
        );
        await query(
          `UPDATE submission_attempts SET result = 'uncertain', updated_at = now()
            WHERE job_id = $1 AND result = 'started'`,
          [jobId],
        );
        return NextResponse.json(
          {
            job: serializeJob(recovered.rows[0]),
            error: "The previous attempt lost its AAVSO receipt. Check AAVSO before trying again.",
          },
          { status: 409, headers: { "Cache-Control": "no-store" } },
        );
      }
      return NextResponse.json({ error: "A submission is already in progress." }, { status: 409 });
    }

    const recent = await query<{ count: string }>(
      `SELECT count(*)::text AS count FROM submission_attempts
        WHERE user_id = $1 AND created_at > now() - interval '15 minutes'`,
      [user.id],
    );
    if (Number(recent.rows[0]?.count ?? 0) >= 5) {
      return NextResponse.json({ error: "Too many recent submission attempts. Wait 15 minutes." }, { status: 429 });
    }

    const { report, images } = submissionArtifacts(job.artifacts ?? []);
    if (!report || !images.length) {
      return NextResponse.json({ error: "EXOTIC did not produce a complete AAVSO package." }, { status: 409 });
    }
    const equipment = preferredEquipment(user.aavsoProfile, job.telescope);
    if (!equipment) {
      return NextResponse.json({ error: "No matching AAVSO equipment is connected." }, { status: 409 });
    }

    const attemptedAt = new Date().toISOString();
    const pending = {
      state: "submitting",
      message: "Signing in to AAVSO",
      attemptedAt,
    };
    const claimed = await query<JobRow>(
      `UPDATE jobs SET submission = $3::jsonb, updated_at = now()
        WHERE id = $1 AND user_id = $2 AND state = 'succeeded'
          AND (
            submission IS NULL
            OR submission->>'state' = 'failed'
          )
        RETURNING *`,
      [jobId, user.id, JSON.stringify(pending)],
    );
    if (!claimed.rows[0]) {
      return NextResponse.json({ error: "A submission is already in progress." }, { status: 409 });
    }

    attemptId = randomUUID();
    await query(
      `INSERT INTO submission_attempts (id, user_id, job_id) VALUES ($1, $2, $3)`,
      [attemptId, user.id, jobId],
    );
    requestStarted = true;
    const observatory = /table mountain|luke/i.test(job.telescope ?? "")
      ? "Table Mountain Facility"
      : "MicroObservatory";
    const result = await submitAavso({
      jobId,
      username,
      password,
      telescope: job.telescope ?? observatory,
      observatory,
      equipmentId: equipment.id,
      equipmentName: equipment.name,
      reportPath: report.path,
      imagePaths: images.map((image) => image.path),
    });

    const receiptUrl = publicResult(result);
    const succeeded = result.status === "submitted";
    const uncertain = result.status === "uncertain";
    const submission = {
      state: succeeded ? "submitted" : uncertain ? "uncertain" : "failed",
      message: result.message,
      attemptedAt,
      ...(succeeded ? { submittedAt: new Date().toISOString() } : {}),
      ...(receiptUrl ? { receiptUrl } : {}),
    };
    await query(
      `UPDATE jobs SET submission = $3::jsonb, updated_at = now() WHERE id = $1 AND user_id = $2`,
      [jobId, user.id, JSON.stringify(submission)],
    );
    await query(
      "UPDATE submission_attempts SET result = $2, updated_at = now() WHERE id = $1",
      [attemptId, result.status],
    );
    const refreshed = await query<JobRow>(
      "SELECT * FROM jobs WHERE id = $1 AND user_id = $2",
      [jobId, user.id],
    );
    return NextResponse.json(
      { job: serializeJob(refreshed.rows[0]), error: succeeded ? undefined : result.message },
      { status: responseStatus(result), headers: { "Cache-Control": "no-store" } },
    );
  } catch (error) {
    if (error instanceof Response) return error;
    if (jobId && userId && requestStarted) {
      const attemptedAt = new Date().toISOString();
      const uncertain = {
        state: "uncertain",
        message: "AAVSO did not return a submission receipt.",
        attemptedAt,
      };
      await query(
        `UPDATE jobs SET submission = $3::jsonb, updated_at = now() WHERE id = $1 AND user_id = $2`,
        [jobId, userId, JSON.stringify(uncertain)],
      ).catch(() => undefined);
      if (attemptId) {
        await query(
          "UPDATE submission_attempts SET result = 'uncertain', updated_at = now() WHERE id = $1",
          [attemptId],
        ).catch(() => undefined);
      }
    }
    if (error instanceof SyntaxError) {
      return NextResponse.json({ error: "Expected a JSON request." }, { status: 400 });
    }
    return NextResponse.json(
      { error: "AAVSO did not return a submission receipt. Check AAVSO before trying again." },
      { status: 502, headers: { "Cache-Control": "no-store" } },
    );
  }
}

export async function DELETE(request: Request, context: Context) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    const cleared = await query<JobRow>(
      `UPDATE jobs
        SET submission = jsonb_set(
          jsonb_set(submission, '{state}', '"failed"'::jsonb),
          '{message}', to_jsonb('No AAVSO record was found. Ready to retry.'::text)
        ), updated_at = now()
        WHERE id = $1 AND user_id = $2 AND submission->>'state' = 'uncertain'
        RETURNING *`,
      [id, user.id],
    );
    if (!cleared.rows[0]) {
      return NextResponse.json({ error: "This submission is not waiting for review." }, { status: 409 });
    }
    return NextResponse.json(
      { job: serializeJob(cleared.rows[0]) },
      { headers: { "Cache-Control": "no-store" } },
    );
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not clear the submission attempt." }, { status: 500 });
  }
}
