export type ReductionExecution = "browser" | "server";
export const DEFAULT_REDUCTION_EXECUTION: ReductionExecution = "browser";
export function requestedExecution(search: string): ReductionExecution {
  return new URLSearchParams(search).get("execution") === "server" ? "server" : DEFAULT_REDUCTION_EXECUTION;
}

type ExecutionJob = { state: string; progress?: number; sourceName?: string; sourceSize?: number; execution?: { runtime?: string } | null };

/** A failed archive import must be retried before its inputs can transfer. */
export function archiveImportNeedsServer(job: ExecutionJob | null, browserOwnsJob = false): boolean {
  return Boolean(job && !browserOwnsJob && !job.execution && job.sourceSize === 0 && /^(LCO|MicroObservatory)-/.test(job.sourceName ?? "")
    && job.state === "failed" && (job.progress ?? 0) < 19);
}

/** While work is active its owner wins over a saved choice or URL parameter. */
export function runningExecution(job: ExecutionJob | null, preferred: ReductionExecution, browserOwnsJob = false): ReductionExecution {
  if (archiveImportNeedsServer(job, browserOwnsJob)) return "server";
  if (job && ["uploading", "queued", "running", "deleting"].includes(job.state)) {
    return browserOwnsJob || job.execution?.runtime === "browser" ? "browser" : "server";
  }
  return preferred;
}
