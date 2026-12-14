import { query } from "@/lib/db";
import type { JobRow } from "@/lib/jobs";
import { getWorkerJob } from "@/lib/worker";

// The worker owns run status; database rows are only the last saved snapshot.
export async function refreshWorkerJob(job: JobRow) {
  if (job.execution?.kind === "local" || ["cancelled", "deleting", "uploading"].includes(job.state)) return { job, logTail: "" };
  let logTail = "";
  try {
    const status = await getWorkerJob(job.id);
    if (status) {
      logTail = status.log_tail ?? "";
      // Most checks on a waiting import have no new status. Do not churn
      // updated_at or invalidate the list and its cached assets for a log tick.
      if (["queued", "running"].includes(job.state) && status.state === job.state &&
          status.progress === job.progress && status.message === job.message &&
          (status.target ?? null) === job.target && (status.telescope ?? null) === job.telescope &&
          (status.observed_at ?? null) === job.observed_at && (status.frame_count ?? null) === job.frame_count &&
          (status.error ?? null) === job.error && !job.quality && !status.quality &&
          !job.artifacts?.length && !status.artifacts?.length) return { job, logTail };
      // pg returns timestamps as JavaScript Dates, which retain milliseconds only.
      const updated = await query<JobRow>(
        `UPDATE jobs SET
           state = $2, progress = $3, message = $4, target = $5, telescope = $6,
           observed_at = $7, frame_count = $8, artifacts = $9::jsonb, quality = $10::jsonb,
           error = $11,
           submission = CASE WHEN $13::boolean AND submission->>'state'='failed' THEN NULL ELSE submission END,
           updated_at = now()
         WHERE id = $1 AND execution IS NULL AND state NOT IN ('cancelled', 'deleting', 'uploading')
           AND date_trunc('milliseconds', updated_at) = $12::timestamptz
         RETURNING *`,
        [job.id, status.state, status.progress, status.message,
          status.target ?? null, status.telescope ?? null, status.observed_at ?? null,
          status.frame_count ?? null, JSON.stringify(status.artifacts ?? []),
          status.quality ? JSON.stringify(status.quality) : null, status.error ?? null,
          job.updated_at, status.state === "succeeded" && status.message === "Filter refit complete" && job.message !== "Filter refit complete"],
      );
      if (updated.rows[0]) return { job: updated.rows[0], logTail, refreshed: true };
      // A concurrent action won. Return its current state instead of this snapshot.
      const current = await query<JobRow>("SELECT * FROM jobs WHERE id = $1", [job.id]);
      return { job: current.rows[0] ?? job, logTail };
    }
  } catch {
    // Preserve the durable status when the worker is unavailable or restarting.
  }
  return { job, logTail };
}
