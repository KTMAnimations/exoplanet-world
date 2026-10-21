import "server-only";
import { query } from "@/lib/db";
import { submissionAttemptExpired, type JobRow } from "@/lib/jobs";
import { submissionProgress, type SubmissionServiceProgress } from "@/lib/submission";
import { aavsoSubmissionPresent } from "@/lib/aavso-submission-presence";
import { releaseSubmittedInputs } from "@/lib/worker";
import { removeSubmittedArchive } from "@/lib/submitted-storage";

export async function cleanSubmittedInputs(job: JobRow) {
  const receipt = job.submission?.state === "submitted" && receiptUrl(job.submission.receiptUrl);
  if (job.state !== "succeeded" || !receipt) return;
  // Cleanup failure must never turn an accepted submission into a failed one.
  // Reconciliation retries; the worker durably queues cleanup while it is busy.
  try {
    await releaseSubmittedInputs(job.id, receipt);
    await removeSubmittedArchive(job.id);
  } catch (error) { console.error("Could not queue submitted FITS cleanup", error); }
}

export function receiptUrl(receipt: string | null | undefined) {
  if (!receipt) return null;
  try {
    const url = new URL(receipt);
    return url.protocol === "https:" && url.hostname === "apps.aavso.org" && /^\/exosite\/(g|d)\/[1-9]\d*\/?$/.test(url.pathname) && !url.search && !url.hash ? url.toString() : null;
  } catch { return null; }
}

export async function reconcileAavsoSubmission(job: JobRow, ownerId: string, progress?: SubmissionServiceProgress | null, observerCode?: string | null) {
  const previous = job.submission;
  await cleanSubmittedInputs(job);
  if (previous?.state === "submitted" && observerCode) {
    const receipt = receiptUrl(previous.receiptUrl);
    const recordId = receipt && new URL(receipt).pathname.match(/\/(\d+)\/?$/)?.[1];
    // Give newly accepted records a minute to appear in AAVSO's search index.
    if (!recordId || Date.now() - Date.parse(previous.submittedAt ?? previous.attemptedAt) < 60_000) return job;
    if (await aavsoSubmissionPresent(observerCode, recordId) !== false) return job;
    const removed = { ...previous, state: "removed", removedAt: new Date().toISOString(),
      message: "Removed from AAVSO. Your reduction and downloads are still saved." };
    const saved = await query<JobRow>(`UPDATE jobs SET submission = $3::jsonb
      WHERE id = $1 AND user_id = $2 AND submission = $4::jsonb RETURNING *`,
    [job.id, ownerId, JSON.stringify(removed), JSON.stringify(previous)]);
    return saved.rows[0] ?? (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [job.id, ownerId])).rows[0] ?? job;
  }
  if (previous?.state !== "submitting") return job;
  const current = progress === undefined ? await submissionProgress(job.id).catch(() => null) : progress;
  const result = current?.attempt_id === previous.attemptId ? current?.result : null;
  if (!result && !submissionAttemptExpired(previous)) return job;
  const receipt = receiptUrl(result?.receipt_url);
  const succeeded = result?.status === "submitted" && Boolean(receipt);
  const submission = {
    state: succeeded ? "submitted" : !result || result.status === "uncertain" || result.status === "submitted" || previous.checking ? "uncertain" : "failed",
    message: result?.message ?? "The submission connection ended before AAVSO returned a receipt. Check AAVSO before retrying.",
    attemptedAt: previous.attemptedAt,
    attemptId: previous.attemptId,
    ...(succeeded ? { submittedAt: new Date().toISOString(), receiptUrl: receipt } : {}),
  };
  const saved = await query<JobRow>(`UPDATE jobs SET submission = $3::jsonb, updated_at = now() WHERE id = $1 AND user_id = $2 AND submission = $4::jsonb RETURNING *`, [job.id, ownerId, JSON.stringify(submission), JSON.stringify(previous)]);
  if (saved.rows[0] && previous.attemptId) await query("UPDATE submission_attempts SET result = $2, updated_at = now() WHERE id = $1 AND user_id = $3", [previous.attemptId, succeeded ? "submitted" : submission.state === "uncertain" ? "uncertain" : result?.status, ownerId]);
  if (saved.rows[0]) await cleanSubmittedInputs(saved.rows[0]);
  return saved.rows[0] ?? (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [job.id, ownerId])).rows[0] ?? job;
}
