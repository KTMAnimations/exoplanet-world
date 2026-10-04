export type Artifact = {
  path: string;
  name: string;
  kind: "plot" | "report" | "image" | "package" | "log" | "other";
  size: number;
};

export type JobState =
  | "uploading"
  | "queued"
  | "running"
  | "ready"
  | "succeeded"
  | "failed";

export type JobRecord = {
  id: string;
  sourceName: string;
  sourceSize: number;
  checksumSha256: string | null;
  state: JobState;
  progress: number;
  message: string;
  target: string | null;
  telescope: string | null;
  observedAt: string | null;
  frameCount: number | null;
  artifacts: Artifact[];
  error: string | null;
  logTail?: string;
  createdAt: string;
  updatedAt: string;
};

export type JobRow = {
  id: string;
  source_name: string;
  source_size: string | number;
  checksum_sha256: string | null;
  state: JobState;
  progress: number;
  message: string;
  target: string | null;
  telescope: string | null;
  observed_at: string | null;
  frame_count: number | null;
  artifacts: Artifact[] | null;
  error: string | null;
  created_at: Date | string;
  updated_at: Date | string;
};

export function serializeJob(row: JobRow): JobRecord {
  return {
    id: row.id,
    sourceName: row.source_name,
    sourceSize: Number(row.source_size),
    checksumSha256: row.checksum_sha256,
    state: row.state,
    progress: row.progress,
    message: row.message,
    target: row.target,
    telescope: row.telescope,
    observedAt: row.observed_at,
    frameCount: row.frame_count,
    artifacts: row.artifacts ?? [],
    error: row.error,
    createdAt: new Date(row.created_at).toISOString(),
    updatedAt: new Date(row.updated_at).toISOString(),
  };
}
