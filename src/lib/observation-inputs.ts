export type ObservationInputs = {
  expired: boolean;
  restore: "archive" | "upload";
  expired_at?: number | null;
  last_used_at?: number;
  expires_at: number | null;
};

type ExpiringObservation = { state: string; execution?: { kind: string } | null; submission?: { state: string } | null; inputs?: ObservationInputs | null };

export function showsInputExpiry(job: ExpiringObservation) {
  return ["ready", "failed"].includes(job.state) && job.execution?.kind !== "local" && job.submission?.state !== "submitted";
}

export function inputExpiryLabel(job: ExpiringObservation, now: number, browserOwns = false) {
  if (browserOwns || !showsInputExpiry(job)) return null;
  if (job.inputs?.expired) return "Source data expired";
  if (job.inputs === undefined) return "Checking source expiry…";
  const expiry = job.inputs?.expires_at;
  if (typeof expiry !== "number" || !Number.isFinite(expiry)) return "Could not check source expiry";
  const remaining = expiry * 1000 - now;
  if (remaining <= 0) return "Source data expires now";
  const minutes = Math.ceil(remaining / 60_000), hours = Math.floor(minutes / 60);
  const duration = hours ? `${hours}h${minutes % 60 ? ` ${minutes % 60}m` : ""}` : `${minutes}m`;
  return `Source data expires in ${duration}`;
}
