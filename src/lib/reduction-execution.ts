export type ReductionExecution = "browser" | "server";
export const DEFAULT_REDUCTION_EXECUTION: ReductionExecution = "browser";
export function requestedExecution(search: string): ReductionExecution {
  return new URLSearchParams(search).get("execution") === "server" ? "server" : DEFAULT_REDUCTION_EXECUTION;
}

/** While work is active its owner wins over a saved choice or URL parameter. */
export function runningExecution(job: { state: string; execution?: { runtime?: string } | null } | null, preferred: ReductionExecution, browserOwnsJob = false): ReductionExecution {
  if (job && ["uploading", "queued", "running", "deleting"].includes(job.state)) {
    return browserOwnsJob || job.execution?.runtime === "browser" ? "browser" : "server";
  }
  return preferred;
}
