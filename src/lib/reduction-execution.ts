export type ReductionExecution = "browser" | "server";
export const DEFAULT_REDUCTION_EXECUTION: ReductionExecution = "browser";
export function requestedExecution(search: string): ReductionExecution {
  return new URLSearchParams(search).get("execution") === "server" ? "server" : DEFAULT_REDUCTION_EXECUTION;
}

type ExecutionJob = { state: string; progress?: number; sourceName?: string; sourceSize?: number; execution?: { runtime?: string } | null };

/** Copy immutable originals during import only when Local is intended. */
export function canPrefetchArchive(job: ExecutionJob | null | undefined, preferred: ReductionExecution): boolean {
  return Boolean(preferred === "browser" && job && !job.execution && job.sourceSize === 0
    && ["queued","running"].includes(job.state) && (job.progress ?? 0) < 19
    && /^(LCO|Liverpool|MicroObservatory)-/.test(job.sourceName ?? ""));
}

/** Importing on the server does not select the host for the later reduction. */
export function defaultAccountExecution(job: ExecutionJob): ReductionExecution {
  if (job.execution?.runtime === "browser") return "browser";
  if (!job.execution && job.state === "ready" && /^(LCO|Liverpool|MicroObservatory)-/.test(job.sourceName ?? "")) return DEFAULT_REDUCTION_EXECUTION;
  return "server";
}

const preferenceKey = (userId: string, jobId: string) => `exoplanet-world:execution:${userId}:${jobId}`;
export function storedExecutionChoice(userId: string, jobId: string, storage?: Pick<Storage, "getItem">): ReductionExecution | undefined {
  try {
    const value = (storage ?? window.localStorage).getItem(preferenceKey(userId, jobId));
    return value === "browser" || value === "server" ? value : undefined;
  } catch { return undefined; }
}

export function saveExecutionChoice(userId: string, jobId: string, value: ReductionExecution, storage?: Pick<Storage, "setItem">): void {
  try { (storage ?? window.localStorage).setItem(preferenceKey(userId, jobId), value); }
  catch { /* A blocked preference store must not prevent a transfer or reduction. */ }
}

/** A failed archive import must be retried before its inputs can transfer. */
export function archiveImportNeedsServer(job: ExecutionJob | null, browserOwnsJob = false): boolean {
  return Boolean(job && !browserOwnsJob && !job.execution && job.sourceSize === 0 && /^(LCO|Liverpool|MicroObservatory)-/.test(job.sourceName ?? "")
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
