import { randomUUID } from "node:crypto";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { reconcileAavsoSubmission, receiptUrl, cleanSubmittedInputs } from "@/lib/aavso-submission-state";
import { aavsoSession } from "@/lib/aavso-session";
import { awaitingAavsoReceipt, NO_MATCHING_RECORD, RECEIPT_PENDING, SUBMISSION_WINDOW_MS, submissionAttemptExpired, unconfirmedState, type Artifact, type JobRow, type SubmissionState, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { cancelAavsoSubmission, submissionProgress, submitAavso, type SubmissionServiceResult } from "@/lib/submission";
import { workerAction } from "@/lib/worker";
import { ARCHIVE_NAME, archiveProviderOf } from "@/lib/archive-providers";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 180;

type Context = { params: Promise<{ id: string }> };
type SubmitBody = { consent?: unknown; check?: unknown; reportSha256?: unknown; retryOf?: unknown };

function submissionArtifacts(artifacts: Artifact[]) {
  const report = artifacts.find((artifact) => artifact.kind === "report");
  const images = artifacts
    .filter((artifact) => artifact.kind === "plot" || artifact.kind === "image")
    .slice(0, 3);
  return { report, images };
}

function publicResult(result: SubmissionServiceResult) { return receiptUrl(result.receipt_url); }

//potential conflicts still require live verification
async function priorReports(job: JobRow, owner: string) {
  const day = job.observed_at?.slice(0, 10);
  const target = job.target?.toLowerCase().replace(/[^a-z0-9]/g, "");
  if (!day || !/^\d{4}-\d{2}-\d{2}$/.test(day) || !target || !job.telescope || !archiveProviderOf(job.source_name)) return;
  const matches = await query<{ id: string; receipt: string }>(
    `SELECT id, submission->>'receiptUrl' AS receipt FROM jobs
      WHERE user_id = $1 AND id <> $2 AND state = 'succeeded' AND submission->>'state' = 'submitted'
        AND left(observed_at::text, 10) = $3 AND telescope = $4
        AND regexp_replace(lower(target), '[^a-z0-9]', '', 'g') = $5`,
    [owner, job.id, day, job.telescope, target],
  );
  const records: Record<string, string> = {};
  for (const match of matches.rows) {
    const id = receiptUrl(match.receipt)?.match(/\/(\d+)\/?$/)?.[1];
    if (id) records[id] = match.id;
  }
  return records;
}

function responseStatus(result: SubmissionServiceResult) {
  if (result.status === "submitted") return 200;
  if (result.status === "invalid_credentials") return 401;
  if (result.status === "interaction_required") return 428;
  if (result.status === "setup_mismatch") return 409;
  if (result.status === "rejected") return 422;
  return 409;
}

export async function GET(request: Request, context: Context) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    const existing = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    let job = existing.rows[0];
    if (!job) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    const after = job.submission?.state === "submitting" ? Number(request.headers.get("x-progress-revision")) : 0;
    const status = await submissionProgress(id, after).catch(() => "unavailable" as const);
    const progress = status !== "unavailable" && status?.attempt_id === job.submission?.attemptId ? status : null;
    job = await reconcileAavsoSubmission(job, user.id, status, user.observerCode);
    return NextResponse.json({ progress, job: serializeJob(job), progressUnavailable: status === "unavailable",
      reconnect: progress?.result?.status === "interaction_required" || progress?.result?.status === "invalid_credentials" }, { headers: { "Cache-Control": "no-store, private" } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not check the saved submission status." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}

export async function POST(request: Request, context: Context) {
  let attemptId = "";
  let jobId = "";
  let userId = "";
  let requestStarted = false;
  let claimStarted = false;
  let checking = false;
  let acknowledged = false;
  let checkedFrom: SubmissionState | undefined;
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    userId = user.id;
    const contentLength = Number(request.headers.get("content-length") ?? 0);
    if (contentLength > 8_192) {
      return NextResponse.json({ error: "Submission request is too large." }, { status: 413 });
    }
    const body = (await request.json()) as SubmitBody;
    const browserSession = await aavsoSession(user.id);
    if (!browserSession) return NextResponse.json({ error: "Sign in to AAVSO before submitting.", reconnect: true }, { status: 428 });
    checking = body.check === true;
    if (!checking && body.consent !== true) {
      return NextResponse.json({ error: "Accept the AAVSO data-sharing terms before submitting." }, { status: 400 });
    }

    ({ id: jobId } = await context.params);
    const existing = await query<JobRow>(
      "SELECT * FROM jobs WHERE id = $1 AND user_id = $2",
      [jobId, user.id],
    );
    let job = existing.rows[0];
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
    //retry consents to reviewed attempt only
    const previous = job.submission;
    const retry = !checking && previous?.state === "uncertain" && typeof body.retryOf === "string"
      && body.retryOf.length > 0 && body.retryOf === (previous.attemptId ?? previous.attemptedAt);
    if (body.retryOf !== undefined && !retry) {
      return NextResponse.json({ job: serializeJob(job), error: "The attempt changed. Check the current submission status." }, { status: 409 });
    }
    if (!checking && previous?.state === "uncertain" && !retry) {
      return NextResponse.json(
        { error: "A previous attempt has no receipt. Check AAVSO before trying again." },
        { status: 409 },
      );
    }
    if (previous?.state === "uncertain" && previous.outcomePending && previous.attemptId) {
      //collect pending outcome before new receipt search
      const progress = await submissionProgress(jobId).catch(() => "unavailable" as const);
      if (progress === "unavailable" || (progress?.attempt_id === previous.attemptId && progress.active)) {
        return NextResponse.json({ error: "The previous submission is still being checked. Try again shortly." }, { status: 409 });
      }
      job = await reconcileAavsoSubmission(job, user.id, progress, user.observerCode);
      if (job.submission?.state === "submitted" || (checking && job.submission?.state === "failed")) {
        return NextResponse.json({ job: serializeJob(job) }, { headers: { "Cache-Control": "no-store" } });
      }
      if (job.submission?.attemptId !== previous.attemptId) {
        return NextResponse.json({ job: serializeJob(job), error: "The attempt changed. Check the current submission status." }, { status: 409 });
      }
    }
    //upload can precede its search listing
    acknowledged = awaitingAavsoReceipt(job.submission);
    if (acknowledged) checking = true;
    if (checking) checkedFrom = job.submission?.state;
    if (job.submission?.state === "submitting") {
      if (submissionAttemptExpired(job.submission)) {
        const failedCheck = unconfirmedState(job.submission) === "failed";
        const uncertain = {
          ...job.submission,
          state: unconfirmedState(job.submission),
          ...(!job.submission.checking && job.submission.attemptId ? { outcomePending: true } : {}),
          message: failedCheck ? "The AAVSO check ended before it finished. Nothing was submitted."
            : "The submission connection ended before AAVSO returned a receipt.",
        };
        const recovered = await query<JobRow>(
          `UPDATE jobs SET submission = $3::jsonb, updated_at = now()
            WHERE id = $1 AND user_id = $2 AND submission = $4::jsonb
            RETURNING *`,
          [jobId, user.id, JSON.stringify(uncertain), JSON.stringify(job.submission)],
        );
        await query(
          `UPDATE submission_attempts SET result = 'uncertain', updated_at = now()
            WHERE job_id = $1 AND result = 'started'
              AND (id::text = $2 OR ($2::text IS NULL AND created_at < now() - interval '3 minutes'))`,
          [jobId, job.submission.attemptId ?? null],
        );
        return NextResponse.json(
          {
            ...(recovered.rows[0] ? { job: serializeJob(recovered.rows[0]) } : {}),
            error: "The previous attempt lost its AAVSO receipt. Check AAVSO before trying again.",
          },
          { status: 409, headers: { "Cache-Control": "no-store" } },
        );
      }
      return NextResponse.json({ error: "A submission is already in progress." }, { status: 409 });
    }

    if (checking && job.submission?.state !== "uncertain" && job.submission?.state !== "failed") return NextResponse.json({ error: "This observation is not waiting for an AAVSO check." }, { status: 409 });
    //freeze reviewed state before preparing files
    const expectedSubmission = job.submission ? JSON.stringify(job.submission) : null;
    //service serializes attempts per owner and code

    const { report, images } = submissionArtifacts(job.artifacts ?? []);
    if (!report || !images.length) {
      return NextResponse.json({ error: "EXOTIC did not produce a complete AAVSO package." }, { status: 409 });
    }
    if (!checking && (report.sha256 ?? null) !== (body.reportSha256 ?? null)) {
      return NextResponse.json({ job: serializeJob(job), reviewRequired: true,
        error: "The report changed. Reload this observation and review the updated light curve before submitting." }, { status: 409 });
    }
    //archived results need ordinary files for upload
    if (checking) await workerAction(jobId, "submission-files", "POST", { receipt_check: true });
    else await workerAction(jobId, "submission-files", "POST");
    const lco = job.source_name?.startsWith("LCO-") || /^LCO\s/i.test(job.telescope ?? "");
    if (lco && !checking && job.execution?.kind !== "local") {
      try {
        await workerAction(jobId, "observing-setup", "POST");
      } catch (error) {
        if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
        throw error;
      }
    }
    const related = checking ? undefined : await priorReports(job, user.id);
    //one clock read avoids window overflow
    const started = Date.now();
    const attemptedAt = new Date(started).toISOString();
    attemptId = randomUUID();
    const pending = {
      state: "submitting",
      message: checking ? "Checking AAVSO for this EXOTIC report" : "Checking AAVSO connection",
      checking,
      ...(acknowledged ? { uploadAcknowledged: true } : {}),
      ...(checking ? { checkedFrom } : {}),
      expiresAt: new Date(started + SUBMISSION_WINDOW_MS).toISOString(),
      attemptedAt,
      attemptId,
    };
    const claimed = await query<JobRow>(
      `UPDATE jobs SET submission = $3::jsonb, updated_at = now()
        WHERE id = $1 AND user_id = $2 AND state = 'succeeded'
          AND EXISTS (SELECT 1 FROM jsonb_array_elements(artifacts) AS item WHERE item = $5::jsonb)
          AND submission IS NOT DISTINCT FROM $6::jsonb
          AND (
            submission IS NULL
            OR submission->>'state' IN ('failed', 'removed')
            OR ($4::boolean AND submission->>'state' = 'uncertain')
          )
        RETURNING *`,
      [jobId, user.id, JSON.stringify(pending), checking || retry, JSON.stringify(report), expectedSubmission],
    );
    if (!claimed.rows[0]) {
      return NextResponse.json({ error: "The observation changed. Review its current status before submitting." }, { status: 409 });
    }

    claimStarted = true;
    await query(
      `INSERT INTO submission_attempts (id, user_id, job_id) VALUES ($1, $2, $3)`,
      [attemptId, user.id, jobId],
    );
    requestStarted = true;
    const provider = archiveProviderOf(job.source_name);
    const observatory = lco ? ARCHIVE_NAME.lco : provider && provider !== "microobservatory" ? ARCHIVE_NAME[provider]
      : /table mountain|luke/i.test(job.telescope ?? "") ? "Table Mountain Facility" : ARCHIVE_NAME.microobservatory;
    const result = await submitAavso({
      jobId,
      attemptId,
      verifyOnly: checking,
      priorReports: related,
      browserSession,
      ownerId: user.id,
      observerCode: user.observerCode,
      telescope: job.telescope ?? observatory,
      observatory,
      reportPath: report.path,
      imagePaths: images.map((image) => image.path),
    }).catch(() => null); //lost acknowledgement must still follow attempt

    if (result === null) return NextResponse.json({ job: serializeJob(claimed.rows[0]) }, { status: 202, headers: { "Cache-Control": "no-store, private" } });

    const receiptUrl = publicResult(result);
    const succeeded = result.status === "submitted";
    acknowledged ||= Boolean(result.upload_acknowledged);
    const state = succeeded ? "submitted" : acknowledged ? "uncertain" : checking ? unconfirmedState({ checking, checkedFrom })
      : result.status === "uncertain" ? "uncertain" : "failed";
    const submission = {
      state,
      message: acknowledged && !succeeded ? RECEIPT_PENDING
        : checking && state === "failed" && result.status === "uncertain" && !result.search_unavailable ? NO_MATCHING_RECORD : result.message,
      ...(acknowledged && !succeeded ? { uploadAcknowledged: true } : {}),
      attemptedAt,
      attemptId,
      ...(result.search_unavailable ? { searchUnavailable: true } : {}),
      ...(succeeded ? { submittedAt: new Date().toISOString() } : {}),
      ...(receiptUrl ? { receiptUrl } : {}),
    };
    await query(
      `UPDATE jobs SET submission = $3::jsonb, updated_at = now() WHERE id = $1 AND user_id = $2 AND submission->>'attemptId' = $4`,
      [jobId, user.id, JSON.stringify(submission), attemptId],
    );
    await query(
      "UPDATE submission_attempts SET result = $2, updated_at = now() WHERE id = $1",
      [attemptId, result.status],
    );
    const refreshed = await query<JobRow>(
      "SELECT * FROM jobs WHERE id = $1 AND user_id = $2",
      [jobId, user.id],
    );
    if (refreshed.rows[0]) await cleanSubmittedInputs(refreshed.rows[0]);
    return NextResponse.json(
      { job: serializeJob(refreshed.rows[0]), error: succeeded ? undefined : result.message, reconnect: result.status === "interaction_required" || result.status === "invalid_credentials" },
      { status: responseStatus(result), headers: { "Cache-Control": "no-store" } },
    );
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    if (jobId && userId && claimStarted) {
      const attemptedAt = new Date().toISOString();
      const uncertain = {
        state: checking ? unconfirmedState({ checking, checkedFrom }) : requestStarted ? "uncertain" : "failed",
        message: acknowledged ? RECEIPT_PENDING : requestStarted ? "AAVSO did not return a submission receipt." : "The submission could not start. Try again.",
        ...(acknowledged ? { uploadAcknowledged: true } : {}),
        attemptedAt,
        attemptId,
        ...(!checking && requestStarted && attemptId ? { outcomePending: true } : {}),
      };
      await query(
        `UPDATE jobs SET submission = $3::jsonb, updated_at = now() WHERE id = $1 AND user_id = $2 AND submission->>'attemptId' = $4`,
        [jobId, userId, JSON.stringify(uncertain), attemptId],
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
      { error: requestStarted ? "AAVSO did not return a submission receipt. Check AAVSO before trying again." : "The submission could not start. Try again." },
      { status: 502, headers: { "Cache-Control": "no-store" } },
    );
  }
}

export async function PATCH(request: Request, context: Context) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    if (Number(request.headers.get("content-length") ?? 0) > 8192) return NextResponse.json({ error: "Request is too large." }, { status: 413 });
    const body = await request.json() as { attemptId?: unknown };
    const existing = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    const job = existing.rows[0];
    if (!job) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
    if (typeof body?.attemptId !== "string" || body.attemptId !== job.submission?.attemptId) return NextResponse.json({ error: "The submission attempt has changed. Check its status." }, { status: 409 });
    if (job.submission?.state !== "submitting") return NextResponse.json({ job: serializeJob(job) }, { headers: { "Cache-Control": "no-store" } });
    const progress = await cancelAavsoSubmission(id, user.id, body.attemptId);
    const updated = await reconcileAavsoSubmission(job, user.id, progress, user.observerCode);
    return NextResponse.json({ job: serializeJob(updated), progress }, { headers: { "Cache-Control": "no-store, private" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not confirm cancellation. Check the submission status." }, { status: error instanceof SyntaxError ? 400 : 502 });
  }
}
