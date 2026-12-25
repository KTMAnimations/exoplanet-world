import { isArchiveSource } from "./archive-providers.ts";

export type ReductionExecution = "browser" | "server";
export const DEFAULT_REDUCTION_EXECUTION: ReductionExecution = "browser";
export function requestedExecution(search: string): ReductionExecution {
  return new URLSearchParams(search).get("execution") === "server" ? "server" : DEFAULT_REDUCTION_EXECUTION;
}

type ExecutionJob = { state: string; progress?: number; sourceName?: string; sourceSize?: number; execution?: { runtime?: string } | null };

//copy originals during import only for local
export function canPrefetchArchive(job: ExecutionJob | null | undefined, preferred: ReductionExecution): boolean {
  return Boolean(preferred === "browser" && job && !job.execution && job.sourceSize === 0
    && ["queued","running"].includes(job.state) && (job.progress ?? 0) < 19
    && isArchiveSource(job.sourceName));
}

//server import does not pick reduction host
export function defaultAccountExecution(job: ExecutionJob): ReductionExecution {
  if (job.execution?.runtime === "browser") return "browser";
  if (!job.execution && job.state === "ready" && isArchiveSource(job.sourceName)) return DEFAULT_REDUCTION_EXECUTION;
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
  catch { /*blocked preference store must not block work*/ }
}

//failed import must retry before transfer
export function archiveImportNeedsServer(job: ExecutionJob | null, browserOwnsJob = false): boolean {
  return Boolean(job && !browserOwnsJob && !job.execution && job.sourceSize === 0 && isArchiveSource(job.sourceName)
    && job.state === "failed" && (job.progress ?? 0) < 19);
}

//active owner beats saved choice
export function runningExecution(job: ExecutionJob | null, preferred: ReductionExecution, browserOwnsJob = false): ReductionExecution {
  if (archiveImportNeedsServer(job, browserOwnsJob)) return "server";
  if (job && ["uploading", "queued", "running", "deleting"].includes(job.state)) {
    return browserOwnsJob || job.execution?.runtime === "browser" ? "browser" : "server";
  }
  return preferred;
}
