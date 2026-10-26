import type { DiscoveryFigure, DiscoveryJob } from "./discovery";

export type InvestigationState = "queued" | "running" | "paused" | "ready" | "needs_followup" | "reported";
export type InvestigationCheck = { key: string; label: string; status: string; finding: string };
export type InvestigationReport = { state: InvestigationState; catalog_class: string; issue: string; checks: InvestigationCheck[]; retryable: boolean; pixels: { figure?: DiscoveryFigure }; validation: { status: string; reason: string }; planet_validated: false; novelty_verified: false };
export type Investigation = {
  removed?: boolean;
  id: string; tic: string; rank: number; parent_job: string | null; source_job: string | null; job_id?: string; evidence_job?: string; period_days: number | null;
  source_type?: "catalog"; catalog_candidate?: InvestigationCandidate & { source?: "TOI" | "TCE"; provenance: { url: string; query?: string; checked_at: number; run?: string; tceid?: string } }; observation_ids?: string[];
  state: InvestigationState; message: string; progress: number; catalog_class: string; updated_at: number; retry_at?: number; pause_reason?: string;
  wait_reason?: "retry" | "observations" | "worker" | "storage";
  history: { job_id: string; at: number }[]; job?: DiscoveryJob & { investigation?: InvestigationReport };
};
export type InvestigationCandidate = { name: string; tic: string; disposition: string; period_days: number | null; duration_hours: number | null; missing: string[] };
export type Investigations = { items: Investigation[]; page: number; has_more: boolean; enabled: boolean };
export const investigationState = (state: InvestigationState) => ({ queued: "Queued", running: "Investigating", paused: "Paused", ready: "Ready for review", needs_followup: "Needs follow-up", reported: "Previously reported" })[state];
export const investigationOrigin = (kind: string) => ({ unmatched: "No catalog match", unresolved: "Known candidate", confirmed: "Known planet", rejected: "Reported false positive" })[kind] ?? "Catalog checks incomplete";
export function investigationActivity(item: Investigation, enabled: boolean) {
  if (!["queued", "running", "paused"].includes(item.state)) return investigationState(item.state);
  if (!enabled || item.pause_reason === "inactive") return "Paused";
  if (item.wait_reason === "retry") return "Retry scheduled";
  if (item.wait_reason === "storage" || item.pause_reason === "storage") return "Waiting for storage";
  if (item.wait_reason === "observations" || item.pause_reason === "observations") return "Waiting for observation processing";
  if (item.wait_reason === "worker") return "Waiting for current search";
  return investigationState(item.state);
}
