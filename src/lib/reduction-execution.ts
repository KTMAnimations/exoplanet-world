export type ReductionExecution = "browser" | "server";
export const DEFAULT_REDUCTION_EXECUTION: ReductionExecution = "browser";
export const BROWSER_MAX_SOURCE_BYTES = 256 * 1024 ** 2;

export function executionForSize(preferred: ReductionExecution, sourceBytes: number): ReductionExecution {
  return sourceBytes > BROWSER_MAX_SOURCE_BYTES ? "server" : preferred;
}

export class ServerExecutionRequired extends Error {}
export function requestedExecution(search: string): ReductionExecution {
  return new URLSearchParams(search).get("execution") === "server" ? "server" : DEFAULT_REDUCTION_EXECUTION;
}
