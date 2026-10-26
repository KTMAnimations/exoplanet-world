export type LocalExecution = {
  kind: "local";
  runtime?: "browser";
  deviceId: string;
  deviceName: string;
  port: number;
  attempt: string;
  sequence: number;
  phase: "computing" | "syncing" | "complete";
  syncError?: string;
  lastSeenAt: string;
  recoveryHash?: string;
};

export function localWorkspaceUrl(execution: LocalExecution | null | undefined, jobId?: string): string | null {
  if (execution?.kind === "local" && execution.runtime === "browser") return jobId && /^[a-f0-9-]{36}$/i.test(jobId) ? `/observations/${jobId}` : "/observations/new";
  if (execution?.kind !== "local" || !Number.isInteger(execution.port) || execution.port < 1024 || execution.port > 65535) return null;
  const url = new URL(`http://127.0.0.1:${execution.port}/`);
  if (jobId && /^[a-f0-9-]{36}$/i.test(jobId)) url.hash = `job=${jobId}`;
  return url.href;
}

export function localDeviceOffline(execution: LocalExecution, now = Date.now()): boolean {
  return now - Date.parse(execution.lastSeenAt) > 30_000;
}
