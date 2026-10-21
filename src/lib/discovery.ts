export type DiscoveryTarget = { tic: string; sectors: number[]; sources: string[]; catalog_status?: string; tmag?: number | null; teff?: number | null; radius?: number | null };
export type DiscoveryCatalog = { targets: DiscoveryTarget[]; page: number; has_more: boolean; warning: string | null };
export type KnownSignal = { source: string; name: string; period: number | null; epoch: number | null; disposition: string | null; period_ratio?: number };
export type DiscoveryCandidate = {
  figures?: DiscoveryFigure[]; vetting?: DiscoveryVetting;
  rank: number; period_days: number; epoch_btjd: number; epoch_bjd_tdb: number; duration_hours: number; depth_ppm: number | null; depth_error_ppm: number | null;
  snr: number | null; search_snr: number; odd_even_sigma: number | null; secondary_sigma: number | null; transits: number;
  flags: string[]; matches: KnownSignal[]; folded: number[][];
  events: { epoch: number; depth_ppm: number; error_ppm: number; points: number }[];
  sectors: { sector: number; depth_ppm: number | null; error_ppm: number | null }[];
};
export type DiscoveryResult = {
  report_error?: string;
  followup?: { status: string; reason?: string; prediction?: { signals: { rank: number }[] }; errors?: { sector: number; message: string }[]; unexamined_sectors?: number[]; sectors?: { sector: number; signals: { rank: number; stats: { depth: [number | null, number | null]; per_transit_count: number[] } }[] }[] };
  figures?: DiscoveryFigure[]; software?: Record<string, string>; methods?: Record<string, string>;
  tic: string; algorithm: string; star: { tmag?: number | null; radius?: number | null; teff?: number | null; contamination?: number | null };
  candidates: DiscoveryCandidate[]; periodogram: number[][]; curve: (number | null)[][]; cadences: number; quality_rejected: number; time_system: string;
  searched_period_days: number[]; trial_periods: number; products: { sector: number; pipeline: string; uri: string; flux_column: string; sha256: string; cadence_seconds: number }[];
  known: { signals: KnownSignal[]; checks: { source: string; status: string; checked_at?: number; url: string }[]; exofop_url: string; tce_url: string };
};
export type DiscoveryPixel = { tic: string; rank: number; sector: number; mean: (number | null)[][]; difference: (number | null)[][]; snr: (number | null)[][]; target: number[] | null; centroid: number[] | null; offset_pixels: number | null; in_cadences: number; out_cadences: number; method: string };
export type DiscoveryReview = { disposition: "unreviewed" | "follow-up" | "known" | "rejected"; notes: string; updated_at?: number };
export type DiscoveryJob = {
  id: string; state: "queued" | "running" | "paused" | "complete" | "failed" | "cancelled"; progress: number; message: string; targets: string[]; sectors: number[];
  source: string; period_min: number; period_max: number; trend_days: number; mask_known: boolean; created_at: number;
  saved: Record<string, DiscoveryReview>; results?: DiscoveryResult[]; pixels?: DiscoveryPixel[]; errors?: Record<string, string>; pixel_error?: string;
};
export const discoveryActive = (job: DiscoveryJob) => ["queued", "running", "paused"].includes(job.state);
export function parseDiscoveryIds(text: string, kind: "tic" | "sector") {
  const parts = text.trim().split(/[\s,;]+/).filter(Boolean);
  if (!parts.length || parts.length > (kind === "tic" ? 3 : 4) || parts.some(p => !/^\d+$/.test(p) || Number(p) <= 0 || Number(p) > (kind === "tic" ? 9999999999999 : 999))) throw new Error(kind === "tic" ? "Enter up to three numeric TIC IDs, separated by commas." : "Enter one to four sector numbers, separated by commas.");
  return [...new Set(parts.map(p => String(Number(p))))];
}
export function chartPoints(rows: (number | null)[][], xColumn = 0, yColumn = 1) {
  return rows.filter(row => Number.isFinite(row[xColumn]) && Number.isFinite(row[yColumn])).map(row => [row[xColumn]!, row[yColumn]!]);
}

export type DiscoveryFigure = { file: string; label: string; package: string; sha256: string };
export type DiscoveryVetting = { status: "clear" | "concern" | "not_evaluated"; reason: string; pixel_status: string; validation_status: string; plot_error?: string;
  checks?: { test: string; description: string; status: string; missing_metrics: string[] }[]; metrics?: Record<string, number | null>; thresholds?: Record<string, number> };
export type SurveySignal = { tic: string; rank: number; period_days: number; depth_ppm: number | null; transits: number; status: "known" | "concern" | "review"; flux_status: string; reason: string; review?: Partial<DiscoveryReview> };
export type SurveyEntry = { new_sectors?: number[]; watch_status?: string; tic: string; sector: number; job_id: string; state: string; signals: SurveySignal[]; message: string; completed_at: number; errors: Record<string, string> };
export type DiscoverySurvey = { state: "idle" | "running" | "paused" | "waiting"; message: string; page: number; archive_pages?: number; screened: number; errors: number; cycle: number; active_job?: string; active_search?: DiscoveryJob; next_check?: number;
  entries: SurveyEntry[]; results_page: number; has_more: boolean; total: number };

export function needsDiscoveryReview(signal: Pick<SurveySignal, "status" | "review">) {
  const disposition = signal.review?.disposition ?? "unreviewed";
  return disposition === "follow-up" || (signal.status === "review" && disposition === "unreviewed");
}
export function discoveryCatalogAssessment(candidate: Pick<DiscoveryCandidate, "matches">, known: DiscoveryResult["known"]) {
  const incomplete = !known.checks.length || known.checks.some(check => check.status !== "checked");
  if (candidate.matches.length) return candidate.matches.map(match => match.source === "TCE" ? match.name.replace(/ \(sectors [01]+\)$/, "") : match.name).join(", ") + (incomplete ? " · some catalog checks unavailable" : "");
  return incomplete ? "Catalog checks incomplete · novelty unverified" : "No period match in checked catalogs · novelty unverified";
}
export function discoverySignalSummary(candidate: Pick<DiscoveryCandidate, "period_days" | "depth_ppm" | "transits">) {
  const period = candidate.period_days.toFixed(4);
  // Legacy results used zero when no depth could be measured.
  if (candidate.depth_ppm == null || (!candidate.transits && !candidate.depth_ppm)) return `${period}-day trial period · depth unavailable`;
  if (candidate.depth_ppm <= 0) return `${period}-day trial period · no measured dimming`;
  return `${(candidate.depth_ppm / 10000).toFixed(3)}% dimming · ${period}-day period · ${candidate.transits} measurable events`;
}
export function discoveryFollowupAssessment(candidate: Pick<DiscoveryCandidate, "rank">, followup: DiscoveryResult["followup"]) {
  if (followup?.sectors?.some(sector => sector.signals.some(signal => signal.rank === candidate.rank))) return "Fixed predictions measured in other sectors";
  if (followup?.prediction && !followup.prediction.signals.some(signal => signal.rank === candidate.rank)) return "Not evaluated for this signal";
  if (followup?.status === "waiting_for_data") return "No additional sectors available";
  if (followup?.status === "unavailable") return "Additional-sector checks unavailable";
  return "Not evaluated";
}
