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

const night = (job: JobRecord) => job.target && job.observedAt
  ? [job.target.trim().toLowerCase(), job.observedAt.slice(0, 10), (job.telescope ?? "").trim().toLowerCase()].join("\n") : null;

/** Another run of the same target, night and telescope that AAVSO holds or is being sent. */
export function submittedSameNight(job: JobRecord, jobs: readonly JobRecord[]): JobRecord | null {
  const key = night(job);
  return key === null ? null : jobs.find(other => other.id !== job.id && night(other) === key
    && ["submitted", "submitting", "uncertain"].includes(other.submission?.state ?? "")) ?? null;
}

/** The runs to tick when the list opens: a sound fit, of a night AAVSO does not already hold, once per night. */
export function tickedByDefault(candidates: readonly JobRecord[], jobs: readonly JobRecord[]): Set<string> {
  const nights = new Set<string>(), ticked = new Set<string>();
  for (const job of candidates) {
    const key = night(job);
    if (!submitByDefault(job) || submittedSameNight(job, jobs) || key !== null && nights.has(key)) continue;
    if (key !== null) nights.add(key);
    ticked.add(job.id);
  }
  return ticked;
}
