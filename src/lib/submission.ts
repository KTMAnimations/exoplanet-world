import "server-only";

export type SubmissionServiceStatus =
  | "submitted"
  | "invalid_credentials"
  | "interaction_required"
  | "setup_mismatch"
  | "rejected"
  | "cancelled"
  | "uncertain";

export type SubmissionServiceResult = {
  status: SubmissionServiceStatus;
  message: string;
  receipt_url?: string | null;
  search_unavailable?: boolean;
  upload_acknowledged?: boolean;
};

export type SubmissionServiceProgress = {
  revision?: number;
  completed?: string[];
  upload_acknowledged?: boolean;
  percent: number;
  message: string;
  active: boolean;
  interaction_required?: boolean;
  cancellable?: boolean;
  attempt_id?: string;
  result?: SubmissionServiceResult | null;
};

type SubmissionServiceInput = {
  jobId: string;
  attemptId?: string;
  verifyOnly?: boolean;
  priorReports?: Record<string, string>;
  browserSession: string;
  ownerId: string;
  observerCode: string;
  telescope: string;
  observatory: string;
  equipmentId?: string;
  equipmentName?: string;
  reportPath: string;
  imagePaths: string[];
};

function submissionUrl() {
  return (process.env.EXOPLANET_WORLD_SUBMISSION_URL ?? "http://127.0.0.1:8002").replace(/\/$/, "");
}

function submissionHeaders() {
  const token = process.env.EXOPLANET_WORLD_SUBMISSION_TOKEN;
  if (!token) throw new Error("EXOPLANET_WORLD_SUBMISSION_TOKEN is not configured.");
  return {
    Authorization: `Bearer ${token}`,
    "Content-Type": "application/json",
  };
}

export async function submitAavso(input: SubmissionServiceInput): Promise<SubmissionServiceResult | null> {
  const response = await fetch(`${submissionUrl()}/submissions`, {
    method: "POST",
    headers: submissionHeaders(),
    body: JSON.stringify({
      job_id: input.jobId,
      attempt_id: input.attemptId,
      verify_only: input.verifyOnly === true,
      ...(input.priorReports && Object.keys(input.priorReports).length ? { prior_reports: input.priorReports } : {}),
      browser_session: input.browserSession,
      owner_id: input.ownerId,
      observer_code: input.observerCode,
      telescope: input.telescope,
      observatory: input.observatory,
      equipment_id: input.equipmentId,
      equipment_name: input.equipmentName,
      report_path: input.reportPath,
      image_paths: input.imagePaths,
    }),
    cache: "no-store",
    signal: AbortSignal.timeout(35_000),
  });
  const payload = (await response.json().catch(() => null)) as SubmissionServiceResult | { detail?: string } | null;
  if (!response.ok) {
    if (response.status === 429 || response.status === 422) {
      return { status: "rejected", message: response.status === 429
        ? "Another AAVSO submission is in progress. Try again shortly; this upload was not submitted."
        : "The submission package could not be validated. This upload was not submitted." } satisfies SubmissionServiceResult;
    }
    const detail = payload && "detail" in payload ? payload.detail : null;
    throw new Error(detail || `AAVSO submission service returned ${response.status}.`);
  }
  if (response.status === 202 && payload && "accepted" in payload && payload.accepted === true) return null;
  if (!payload || !("status" in payload) || !["submitted", "invalid_credentials", "interaction_required", "setup_mismatch", "rejected", "uncertain", "cancelled"].includes(payload.status) || typeof payload.message !== "string") {
    throw new Error("AAVSO submission service returned an invalid response.");
  }
  return payload as SubmissionServiceResult;
}

export type WithdrawalResult = { status: "withdrawn" | "missing" | "mismatch" | "busy" | "reconnect" | "failed" | "unconfirmed"; message: string };

//ask service to delete aavso record
export async function withdrawAavso(input: { jobId: string; ownerId: string; browserSession: string; observerCode: string; record: number; reportPath: string }): Promise<WithdrawalResult> {
  const response = await fetch(`${submissionUrl()}/withdrawals`, {
    method: "POST",
    headers: submissionHeaders(),
    body: JSON.stringify({ job_id: input.jobId, owner_id: input.ownerId, browser_session: input.browserSession,
      observer_code: input.observerCode, record: input.record, report_path: input.reportPath }),
    cache: "no-store",
    signal: AbortSignal.timeout(175_000),
  });
  const payload = await response.json().catch(() => null) as Partial<WithdrawalResult> | null;
  if (!response.ok || !payload || typeof payload.message !== "string"
    || !["withdrawn", "missing", "mismatch", "busy", "reconnect", "failed", "unconfirmed"].includes(payload.status ?? "")) {
    throw new Error(`AAVSO submission service returned ${response.status}.`);
  }
  return payload as WithdrawalResult;
}

export async function aavsoConnectionRequest(path: string, init: RequestInit = {}, timeoutMs = 35_000) {
  const response = await fetch(`${submissionUrl()}/connections${path}`, {
    ...init,
    headers: { ...submissionHeaders(), ...init.headers },
    cache: "no-store",
    signal: AbortSignal.timeout(timeoutMs),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null) as { detail?: string } | null;
    throw new Response(payload?.detail ?? "AAVSO did not respond. Try again.", { status: response.status });
  }
  return response;
}

export async function submissionProgress(jobId: string, after?: number) {
  const cursor = after !== undefined && Number.isSafeInteger(after) && after > 0 ? `?after=${after}` : "";
  const response = await fetch(`${submissionUrl()}/status/${encodeURIComponent(jobId)}${cursor}`, {
    headers: submissionHeaders(),
    cache: "no-store",
    signal: AbortSignal.timeout(3_000),
  });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`AAVSO submission service returned ${response.status}.`);
  const payload = (await response.json()) as SubmissionServiceProgress;
  if (typeof payload.percent !== "number" || typeof payload.message !== "string" || (payload.result && (!['submitted', 'invalid_credentials', 'interaction_required', 'setup_mismatch', 'rejected', 'uncertain', 'cancelled'].includes(payload.result.status) || typeof payload.result.message !== "string"))) {
    throw new Error("AAVSO submission service returned invalid progress.");
  }
  return payload;
}

export async function cancelAavsoSubmission(jobId: string, ownerId: string, attemptId: string) {
  const response = await fetch(`${submissionUrl()}/submissions/${encodeURIComponent(jobId)}/cancel`, {
    method: "POST",
    headers: submissionHeaders(),
    body: JSON.stringify({ owner_id: ownerId, attempt_id: attemptId }),
    cache: "no-store",
    signal: AbortSignal.timeout(15_000),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null) as { detail?: string } | null;
    throw new Response(payload?.detail ?? "Could not cancel submission. Check its status.", { status: response.status });
  }
  const payload = await response.json() as SubmissionServiceProgress | null;
  if (!payload || payload.active !== false || payload.attempt_id !== attemptId || !payload.result || !['submitted', 'invalid_credentials', 'interaction_required', 'setup_mismatch', 'rejected', 'uncertain', 'cancelled'].includes(payload.result.status) || typeof payload.result.message !== "string") {
    throw new Error("Cancellation was not confirmed for this submission attempt.");
  }
  return payload;
}

export async function submissionHealth() {
  const response = await fetch(`${submissionUrl()}/health`, {
    cache: "no-store",
    signal: AbortSignal.timeout(3_000),
  });
  return response.ok;
}
