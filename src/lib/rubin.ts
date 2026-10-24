export type RubinRate = { numerator: number; denominator: number; hosts: number; fraction: number | null; ci95: [number, number] | null; uncertainty_note: string; boundary_note?: string };
export type RubinCandidate = {
  rank: number; period: number; epoch_bjd_tdb: number; duration_hours: number; snr: number; depth_ppm: number; passes_screen: boolean;
  evidence: { concerns: string[]; coverage: { events: number; in_transit_points: number; eligible: boolean }; odd_even_sigma: number | null; secondary: { snr: number } | null; single_event_weight_fraction: number; band_depths: Record<string, { depth_ppm: number; error_ppm: number; points: number } | null> };
  leo?: { status: string; reason: string; metrics?: Record<string, number | null> };
  shape_fit?: { status: string; reason: string; assumptions?: string; reduced_chi_square?: number; parameters?: { period: number; duration_hours: number; depth_ppm: number } };
};
export type RubinCase = {
  key: string; host: string; kind: string; case: string; variant: string; state: string; error: string | null; figure?: string;
  candidates?: RubinCandidate[]; truth: { host?: string }; score: { recovered?: boolean; alias_recovered?: boolean };
};
export type RubinReport = {
  status: string; synthetic: boolean; mode: string; split: string; selected_hosts: number; roster_count: number; empty_split: boolean;
  variants: Record<string, { metrics: Record<string, RubinRate>; cases: number; failed_cases: number; coverage_unknown: number; runtime_seconds: number; threshold_curve: { snr_threshold: number; injection_recovery: RubinRate; gaussian_false_alarm: RubinRate }[] }>;
  cases: RubinCase[]; limitations: string[]; plan_sha256: string;
};
export type RubinJob = {
  id: string; state: string; mode: string; split: string; message: string; created_at: string;
  progress: { stage: string; completed?: number; total?: number; completed_trials?: number; total_trials?: number; host?: string } | null;
  config?: Record<string, unknown>; report?: RubinReport | null; freeze?: { sha256: string } | null;
};
export type RubinStatus = { ready: boolean; authenticated_access: boolean; credential_state: string; execution: string };
export async function rubinApi<T>(endpoint: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(`/api/rubin/${endpoint}`, { method, cache: "no-store", headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error ?? "Rubin request failed.");
  return result as T;
}
export const rubinActive = (job: RubinJob) => ["queued", "running", "waiting", "paused"].includes(job.state);
