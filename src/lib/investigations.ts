import type { DiscoveryFigure, DiscoveryJob } from "./discovery";

export type InvestigationState = "queued" | "running" | "paused" | "ready" | "needs_followup" | "reported";
export type InvestigationCheck = { key: string; label: string; status: string; finding: string };
export type InvestigationReport = { state: InvestigationState; catalog_class: string; issue: string; checks: InvestigationCheck[]; retryable: boolean; pixels: { figure?: DiscoveryFigure }; validation: { status: string; reason: string }; planet_validated: false; novelty_verified: false };
export type Investigation = {
  id: string; tic: string; rank: number; parent_job: string; source_job: string; job_id?: string; evidence_job?: string; period_days: number;
  state: InvestigationState; message: string; progress: number; catalog_class: string; updated_at: number; retry_at?: number; pause_reason?: string;
  history: { job_id: string; at: number }[]; job?: DiscoveryJob & { investigation?: InvestigationReport };
};
export type Investigations = { items: Investigation[]; page: number; has_more: boolean; enabled: boolean };
export const investigationState = (state: InvestigationState) => ({ queued: "Queued", running: "Investigating", paused: "Paused", ready: "Ready for review", needs_followup: "Needs follow-up", reported: "Previously reported" })[state];
export const investigationOrigin = (kind: string) => ({ unmatched: "No catalog match", unresolved: "Known candidate", confirmed: "Known planet", rejected: "Reported false positive" })[kind] ?? "Catalog checks incomplete";
