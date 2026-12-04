import type { JobRecord } from "./jobs.ts";
import { fitSnr } from "./fit-snr.ts";

/** Finished reductions with a report that AAVSO does not hold and is not being asked about. */
export function submittable(jobs: readonly JobRecord[]): JobRecord[] {
  return jobs.filter(job => job.state === "succeeded" && job.artifacts.some(artifact => artifact.kind === "report")
    && (!job.submission || ["failed", "removed"].includes(job.submission.state)))
    .sort((left, right) => (left.observedAt ?? "").localeCompare(right.observedAt ?? "") || left.id.localeCompare(right.id));
}

/** A fit below 3-sigma, or one EXOTIC placed outside the frames, starts unticked. */
export const submitByDefault = (job: JobRecord) => (fitSnr(job.quality) ?? 0) >= 3 && !job.quality?.transitOutsideFrames;

/** A run finished in this browser whose results have not reached the account, which is where AAVSO submission reads them. */
export function resultsUnsaved(job: JobRecord): boolean {
  const local = job as JobRecord & { synced?: boolean; accountResults?: boolean };
  return local.synced === false && !local.accountResults;
}
