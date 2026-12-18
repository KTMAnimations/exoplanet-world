import "server-only";
import { query } from "@/lib/db";
import { NO_MATCHING_RECORD, RECEIPT_PENDING, submissionAttemptExpired, unconfirmedState, type JobRow } from "@/lib/jobs";
import { submissionProgress, type SubmissionServiceProgress } from "@/lib/submission";
import { aavsoSubmissionPresent } from "@/lib/aavso-submission-presence";
import { releaseSubmittedInputs } from "@/lib/worker";
import { removeSubmittedArchive } from "@/lib/submitted-storage";
import { receiptUrl } from "@/lib/aavso-receipt";

// The worker persists the cleanup request. Polling a dashboard must not send it
// again for every completed observation every five seconds. Coalesce concurrent
// callers and retry failures after a short cooldown; a restart safely retries.
const cleanups = new Map<string, { until: number; pending?: Promise<void> }>();
// A request waits for the worker's lock, and after a restart that lock is held for minutes. At most this many are
// sent at once, so an account with hundreds of submissions cannot tie up the worker with them.
const RELEASES_AT_ONCE = 2;
let releasing = 0;
const turns: (() => void)[] = [];
async function inTurn<T>(work: () => Promise<T>): Promise<T> {
  if (releasing >= RELEASES_AT_ONCE) await new Promise<void>(resolve => turns.push(resolve));
  releasing += 1;
  try { return await work(); } finally { releasing -= 1; turns.shift()?.(); }
}

export async function cleanSubmittedInputs(job: JobRow) {
  const receipt = job.submission?.state === "submitted" && receiptUrl(job.submission.receiptUrl);
  if (job.state !== "succeeded" || !receipt) return;
  const key = `${job.id}:${receipt}`;
  const previous = cleanups.get(key);
  if (previous && (previous.pending || previous.until > Date.now())) return previous.pending;
  for (const [id, item] of cleanups) if (!item.pending && item.until <= Date.now()) cleanups.delete(id);
  // Bound memory without evicting in-flight requests.
  if (cleanups.size >= 2048) {
    const oldest = [...cleanups].find(([, item]) => !item.pending);
    if (oldest) cleanups.delete(oldest[0]); else return;
  }
  const entry: { until: number; pending?: Promise<void> } = { until: 0 };
  cleanups.set(key, entry);
  // Cleanup failure must never turn an accepted submission into a failed one.
  // Reconciliation retries; the worker durably queues cleanup while it is busy.
  entry.pending = (async () => {
    try {
      await inTurn(async () => {
        await releaseSubmittedInputs(job.id, receipt);
        await removeSubmittedArchive(job.id);
      });
      entry.until = Date.now() + 60 * 60_000;
    } catch (error) {
      entry.until = Date.now() + 60_000;
      console.error("Could not queue submitted FITS cleanup", error);
    } finally { entry.pending = undefined; }
  })();
  return entry.pending;
}

export { receiptUrl };

export async function reconcileAavsoSubmission(job: JobRow, ownerId: string, progress?: SubmissionServiceProgress | null | "unavailable", observerCode?: string | null) {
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
  // A late upload result may arrive after the web deadline. Only revisit a
  // lost upload on an explicit status read, never infer failure from a check.
  const late = previous?.state === "uncertain" && previous.outcomePending && previous.attemptId && progress !== undefined;
  if (!previous || (previous.state !== "submitting" && !late)) return job;
  const status = progress === undefined ? await submissionProgress(job.id).catch(() => "unavailable" as const) : progress;
  const current = status === "unavailable" ? null : status;
  const result = current?.attempt_id === previous.attemptId ? current?.result : null;
  if (late && !result) return job;
  // A service restart can lose its active task. Allow admission time after
  // the database claim, and distinguish an explicit absence from an outage.
  const missingAttempt = status !== "unavailable" && previous.attemptId && current?.attempt_id !== previous.attemptId
    && Date.now() - Date.parse(previous.attemptedAt) >= 90_000;
  if (!result && !missingAttempt && !submissionAttemptExpired(previous)) return job;
  const receipt = receiptUrl(result?.receipt_url);
  const succeeded = result?.status === "submitted" && Boolean(receipt);
  const acknowledged = previous.uploadAcknowledged || result?.upload_acknowledged
    || (current?.attempt_id === previous.attemptId && current?.upload_acknowledged);
  const state = succeeded ? "submitted" : acknowledged ? "uncertain" : previous.checking ? unconfirmedState(previous)
    : !result || result.status === "uncertain" || result.status === "submitted" ? "uncertain" : "failed";
  const failedCheck = previous.checking && state === "failed";
  const submission = {
    state,
    message: acknowledged && !succeeded ? RECEIPT_PENDING
      : failedCheck && result?.status === "uncertain" && !result.search_unavailable ? NO_MATCHING_RECORD
      : result?.message ?? (failedCheck ? "The AAVSO check ended before it finished. Nothing was submitted."
        : "The submission connection ended before AAVSO returned a receipt. Check AAVSO before retrying."),
    attemptedAt: previous.attemptedAt,
    attemptId: previous.attemptId,
    ...(acknowledged && !succeeded ? { uploadAcknowledged: true } : {}),
    ...(!result && !previous.checking && previous.attemptId ? { outcomePending: true } : {}),
    ...(result?.search_unavailable ? { searchUnavailable: true } : {}),
    ...(succeeded ? { submittedAt: new Date().toISOString(), receiptUrl: receipt } : {}),
  };
  const saved = await query<JobRow>(`UPDATE jobs SET submission = $3::jsonb, updated_at = now() WHERE id = $1 AND user_id = $2 AND submission = $4::jsonb RETURNING *`, [job.id, ownerId, JSON.stringify(submission), JSON.stringify(previous)]);
  if (saved.rows[0] && previous.attemptId) await query("UPDATE submission_attempts SET result = $2, updated_at = now() WHERE id = $1 AND user_id = $3", [previous.attemptId, succeeded ? "submitted" : submission.state === "uncertain" ? "uncertain" : result?.status ?? "uncertain", ownerId]);
  if (saved.rows[0]) await cleanSubmittedInputs(saved.rows[0]);
  return saved.rows[0] ?? (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [job.id, ownerId])).rows[0] ?? job;
}
