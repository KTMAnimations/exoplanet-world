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
