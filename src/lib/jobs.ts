import type { LocalExecution } from "./local-execution";
import type { ObservationInputs } from "./observation-inputs";
import { isArchiveSource } from "./archive-providers.ts";

export type Artifact = {
  path: string;
  name: string;
  kind: "plot" | "report" | "image" | "package" | "log" | "other";
  size: number;
  sha256?: string | null;
};

export type QualityMetrics = {
  residualScatterPercent: number | null;
  comparisonStar: string | null;
  transitDepthPercent: number | null;
  transitDepthUncertaintyPercent: number | null;
  radiusRatio: number | null;
  radiusRatioUncertainty: number | null;
  // EXOTIC predicted no mid-transit within the frames and its fit did not place one there.
  transitOutsideFrames: boolean;
};

type StoredQualityMetrics = {
  residual_scatter_percent?: number | null;
  comparison_star?: string | null;
  transit_depth_percent?: number | null;
  transit_depth_uncertainty_percent?: number | null;
  radius_ratio?: number | null;
  radius_ratio_uncertainty?: number | null;
  transit_outside_frames?: boolean | null;
};

export function serializeQuality(quality: Partial<QualityMetrics & StoredQualityMetrics> | null | undefined): QualityMetrics | null {
  if (!quality) return null;
  return {
    residualScatterPercent: quality.residualScatterPercent ?? quality.residual_scatter_percent ?? null,
    comparisonStar: quality.comparisonStar ?? quality.comparison_star ?? null,
    transitDepthPercent: quality.transitDepthPercent ?? quality.transit_depth_percent ?? null,
    transitDepthUncertaintyPercent: quality.transitDepthUncertaintyPercent ?? quality.transit_depth_uncertainty_percent ?? null,
    radiusRatio: quality.radiusRatio ?? quality.radius_ratio ?? null,
    radiusRatioUncertainty: quality.radiusRatioUncertainty ?? quality.radius_ratio_uncertainty ?? null,
    transitOutsideFrames: Boolean(quality.transitOutsideFrames ?? quality.transit_outside_frames),
  };
}

export type JobState =
  | "deleting"
  | "uploading"
  | "queued"
  | "running"
  | "ready"
  | "succeeded"
  | "failed"
  | "cancelled";

export type SubmissionState =
  | "submitting"
  | "submitted"
  | "removed"
  | "failed"
  | "uncertain";

export type AavsoSubmission = {
  state: SubmissionState;
  message: string;
  attemptedAt: string;
  attemptId?: string;
  expiresAt?: string;
  checking?: boolean;
  /** The outcome a check started from. */
  checkedFrom?: SubmissionState;
  searchUnavailable?: boolean;
  uploadAcknowledged?: boolean;
  /** The web request lost contact before the upload service returned a final outcome. */
  outcomePending?: boolean;
  submittedAt?: string;
  receiptUrl?: string;
  removedAt?: string;
};

export const SUBMISSION_TIMEOUT_MS = 3 * 60 * 1000;
export const SUBMISSION_WINDOW_MS = 21 * 60 * 1000;
export const NO_MATCHING_RECORD = "AAVSO has no matching record for this report. Ready to submit.";
export const RECEIPT_PENDING = "AAVSO accepted the upload. The receipt is still pending.";

export function awaitingAavsoReceipt(submission?: AavsoSubmission | null) {
  // Older outcomes recorded the acknowledgement only in the service message.
  return submission?.state === "uncertain" && (submission.uploadAcknowledged === true ||
    /^AAVSO (?:accepted|acknowledged) the upload\b/.test(submission.message));
}

/** A check confirms a receipt or keeps the earlier outcome; it never casts doubt on an attempt that sent nothing. */
export function unconfirmedState(submission: Pick<AavsoSubmission, "checking" | "checkedFrom">): "failed" | "uncertain" {
  return submission.checking && submission.checkedFrom === "failed" ? "failed" : "uncertain";
}

export function submissionAttemptExpired(submission: AavsoSubmission | null | undefined) {
  if (submission?.state !== "submitting") return false;
  const attemptedAt = new Date(submission.attemptedAt).getTime();
  const expiresAt = submission.expiresAt ? new Date(submission.expiresAt).getTime() : NaN;
  if (Number.isFinite(expiresAt) && expiresAt > attemptedAt && expiresAt - attemptedAt <= SUBMISSION_WINDOW_MS) return Date.now() >= expiresAt;
  return !Number.isFinite(attemptedAt) || Date.now() - attemptedAt >= SUBMISSION_TIMEOUT_MS;
}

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
  quality: QualityMetrics | null;
  submission: AavsoSubmission | null;
  error: string | null;
  logTail?: string;
  createdAt: string;
  updatedAt: string;
  execution?: LocalExecution | null;
  inputs?: ObservationInputs | null;
};

/** Where the signed-in account reads one of a run's result files. */
export function artifactUrl(job: Pick<JobRecord, "id" | "updatedAt">, artifact: Pick<Artifact, "path">): string {
  // Publication changes updatedAt: replace any pre-upload cached image miss.
  const revision = encodeURIComponent(job.updatedAt);
  return `/api/jobs/${encodeURIComponent(job.id)}/artifacts/${artifact.path.split("/").map(encodeURIComponent).join("/")}?v=${revision}`;
}

export function jobStatusLabel(job: Pick<JobRecord, "state" | "progress" | "sourceName">): string {
  // Import/inspection uses the worker's running state too. Explicitly starting
  // EXOTIC advances progress to 19 before the reduction is queued.
  if (job.state === "running" && job.progress < 19) {
    return isArchiveSource(job.sourceName) ? "importing" : "inspecting";
  }
  return job.state;
}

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
  quality: StoredQualityMetrics | null;
  submission: AavsoSubmission | null;
  error: string | null;
  created_at: Date | string;
  updated_at: Date | string;
  execution?: LocalExecution | null;
};

export function serializeJob(row: JobRow): JobRecord {
  const quality = row.quality;
  const submission = row.submission;
  const visibleSubmission = submission && submissionAttemptExpired(submission)
    ? {
        ...submission,
        state: unconfirmedState(submission),
        message: unconfirmedState(submission) === "failed" ? "The AAVSO check ended before it finished. Nothing was submitted."
          : "The submission connection ended before AAVSO returned a receipt.",
      }
    : submission;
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
    quality: serializeQuality(quality),
    submission: visibleSubmission ?? null,
    error: row.error,
    createdAt: new Date(row.created_at).toISOString(),
    updatedAt: new Date(row.updated_at).toISOString(),
    execution: row.execution ? { kind: row.execution.kind, ...(row.execution.runtime ? { runtime: row.execution.runtime } : {}), deviceId: row.execution.deviceId,
      deviceName: row.execution.deviceName, port: row.execution.port, attempt: row.execution.attempt,
      sequence: row.execution.sequence, phase: row.execution.phase, lastSeenAt: row.execution.lastSeenAt } : null,
  };
}
