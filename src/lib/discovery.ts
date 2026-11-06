import { plainFinding } from "./plain-findings.ts";
export type DiscoveryTarget = { tic: string; sectors: number[]; sources: string[]; catalog_status?: string; tmag?: number | null; teff?: number | null; radius?: number | null };
export type DiscoveryCatalog = { targets: DiscoveryTarget[]; page: number; has_more: boolean; warning: string | null };
export type KnownSignal = { source: string; name: string; period: number | null; epoch: number | null; disposition: string | null; period_ratio?: number; identity_confirmed?: boolean; match_confidence?: string; reason?: string };
export type DiscoveryCandidate = {
  covariance_review?: { version: string; alert: boolean; score: number | null; threshold: number; origin: "native" | "covariance"; score_meaning: string };
  source_attribution?: { status: string; localization?: string; reason?: string; interpretation?: string; sectors?: { sector: number; status: string; reason?: string }[] };
  physical_fit?: { status: string; reason?: string; interpretation?: string };
  validation?: { status: string; reason?: string; interpretation?: string; requirements?: string[]; FPP_mean?: number; FPP_std?: number; NFPP_mean?: number };
  novelty?: { status: string; interpretation?: string; incomplete_sources?: string[] };
  figures?: DiscoveryFigure[]; vetting?: DiscoveryVetting;
  rank: number; period_days: number; epoch_btjd: number; epoch_bjd_tdb: number; duration_hours: number; depth_ppm: number | null; depth_error_ppm: number | null;
  snr: number | null; search_snr: number; odd_even_sigma: number | null; secondary_sigma: number | null; transits: number;
  flags: string[]; matches: KnownSignal[]; folded: number[][];
  events: { epoch: number; depth_ppm: number; error_ppm: number; points: number }[];
  sectors: { sector: number; depth_ppm: number | null; error_ppm: number | null }[];
};
export type DiscoveryResult = {
  initial_coverage?: { archive_selection?: { unavailable_products?: { sector: number; pipeline: string; uri: string; reason: string; failure_kind: string }[] } };
  screening_summary?: SurveySignal[];
  figure_state?: "deferred" | "ready";
  report_error?: string;
  followup?: { joint?: { signals: DiscoveryJointFit[]; reason?: string }; status: string; reason?: string; prediction?: { signals: { rank: number }[] }; errors?: { sector: number; message: string }[]; unexamined_sectors?: number[]; sectors?: { sector: number; signals: { rank: number; stats: { depth: [number | null, number | null]; per_transit_count: number[] } }[] }[] };
  figures?: DiscoveryFigure[]; software?: Record<string, string>; methods?: Record<string, string>;
  tic: string; algorithm: string; star: { tmag?: number | null; radius?: number | null; teff?: number | null; contamination?: number | null };
  candidates: DiscoveryCandidate[]; periodogram: number[][]; curve: (number | null)[][]; cadences: number; quality_rejected: number; time_system: string;
  searched_period_days: number[]; trial_periods: number; products: { sector: number; pipeline: string; uri: string; flux_column: string; sha256: string; cadence_seconds: number }[];
  known: { signals: KnownSignal[]; checks: { source: string; status: string; checked_at?: number; url: string; provider?: string; scope?: string }[]; exofop_url: string; tce_url: string };
  /** The star in the TESS eclipsing-binary catalogs, if listed. */
  binary_catalog?: { catalog: string; period_days: number; url: string } | null;
};
export type DiscoveryJointFit = {
  rank: number; status: "refined" | "ambiguous" | "insufficient" | "uncertain" | "unavailable"; reason?: string;
  sectors?: number[]; figure?: DiscoveryFigure; figure_error?: string;
  best?: { period_days: number; epoch_btjd: number; period_error_days: number | null; epoch_error_days: number | null; duration_hours: number; events: number };
  alternatives?: { period_days: number; delta_chi2: number }[];
};
export type DiscoveryCatalogClass = "unmatched" | "unresolved" | "confirmed" | "rejected" | "binary";
/** The binary catalog's period over the signal's, when it is the signal's or a simple multiple. */
export const binaryRatio = (binaryPeriod: number, period: number) => [1, 2, .5, 3, 1 / 3].find(k => period > 0 && Math.abs(binaryPeriod / (k * period) - 1) < .01) ?? null;

/** As the worker's catalog_policy.consensus: a star the binary catalogs list at the signal's period
 * or a simple multiple is a catalogued binary, unless a planet or candidate catalog names the signal. */
export function discoveryCatalogClass(matches: KnownSignal[], binary?: { period_days: number } | null, period?: number): DiscoveryCatalogClass {
  const kind = matchClass(matches);
  const named = matches.some(m => (m.identity_confirmed !== false || m.match_confidence === "ephemeris_candidate") && m.source !== "TCE");
  return (kind === "unmatched" || kind === "unresolved") && !named && binary && period && binaryRatio(binary.period_days, period) != null ? "binary" : kind;
}
function matchClass(matches: KnownSignal[]): DiscoveryCatalogClass {
  if (!matches.length) return "unmatched";
  // Transits that coincide at the catalogued period identify the object, as the worker's catalog_class decides.
  const identified = matches.filter(m => m.identity_confirmed !== false || m.match_confidence === "ephemeris_candidate");
  const dispositions = identified.map(m => (m.disposition ?? "").trim().toUpperCase());
  if (identified.some(m => m.source === "Confirmed") || dispositions.some(d => ["CP", "KP", "CONFIRMED", "CONFIRMED PLANET", "KNOWN PLANET"].includes(d))) return "confirmed";
  if (dispositions.some(d => ["FP", "FA", "EB", "FALSE POSITIVE", "FALSE ALARM", "ECLIPSING BINARY"].includes(d))) return "rejected";
  return "unresolved";
}
export function discoveryFollowupEligible(candidate: Pick<DiscoveryCandidate, "matches" | "vetting" | "covariance_review"> & { period_days?: number }, binary?: { period_days: number } | null) {
  const eligibleCatalog = ["unmatched", "unresolved"].includes(discoveryCatalogClass(candidate.matches, binary, candidate.period_days));
  return eligibleCatalog && (candidate.covariance_review ? candidate.covariance_review.alert : candidate.vetting?.status !== "concern");
}
export type DiscoveryPixel = { tic: string; rank: number; sector: number; mean: (number | null)[][]; difference: (number | null)[][]; snr: (number | null)[][]; target: number[] | null; centroid: number[] | null; offset_pixels: number | null; in_cadences: number; out_cadences: number; method: string };
export type DiscoveryReview = { disposition: "unreviewed" | "follow-up" | "known" | "rejected"; notes: string; reason?: string; updated_at?: number };
export type DiscoveryFollowupJob = { id: string; state: string; sectors: number[]; measured_sectors: number[]; completed_at: number };
export type DiscoveryJob = {
  cache_rebuild_of?: string;
  evidence?: { state: "ready" | "expired" | "rebuilt" | "queued" | "running" | "paused" | "failed"; job_id?: string; message?: string; progress?: number; summary_only?: boolean };
  render_job?: string;
  stage_jobs?: { id: string; operation: string; state: string; message?: string }[];
  latest_recheck?: string; rechecks?: { id: string; state: string; completed_at: number }[];
  parent_job?: string; operation?: "search" | "followup" | "pixels" | "recheck" | "render" | "source" | "investigate"; followups?: DiscoveryFollowupJob[]; investigation_id?: string;
  shared?: boolean;
  stage?: "finding" | "downloading" | "catalogs" | "searching" | "vetting" | "followup" | "render" | "source" | "gathering" | "pixels" | "reporting";
  id: string; state: "queued" | "running" | "paused" | "complete" | "failed" | "cancelled"; progress: number; message: string; targets: string[]; sectors: number[];
  source: string; period_min: number; period_max: number; trend_days: number; mask_known: boolean; extended_search?: boolean; created_at: number;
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
export type DiscoveryGroup = "shortlist" | "incomplete" | "screened" | "reported";
export type SurveySignal = { review_eligible?: boolean; tic: string; rank: number; period_days: number; depth_ppm: number | null; transits: number; status: "known" | "concern" | "review"; flux_status: string; catalog_status?: string; catalog_class?: DiscoveryCatalogClass; followup_eligible?: boolean; covariance_alert?: boolean | null; covariance_score?: number | null; group?: DiscoveryGroup; reason: string; review?: Partial<DiscoveryReview> };
export type SurveyEntry = { latest_recheck?: string; latest_followup?: string; followups?: DiscoveryFollowupJob[]; shared?: boolean; new_sectors?: number[]; watch_status?: string; tic: string; sector: number; job_id: string; state: string; signals: SurveySignal[]; message: string; completed_at: number; errors: Record<string, string> };
export type DiscoverySurvey = { enabled?: boolean; wait_reason?: string; shared?: boolean; state: "idle" | "running" | "paused" | "waiting"; message: string; page: number; archive_pages?: number; screened: number; errors: number; cycle: number; active_job?: string; active_search?: DiscoveryJob; next_check?: number;
  entries: SurveyEntry[]; results_page: number; has_more: boolean; total: number;
  monitoring_count?: number; pending_count?: number; catalog_unavailable?: string[]; catalog_pending?: number; counts: Record<DiscoveryGroup, number>; incomplete_searches?: number;
  activity?: { state: "inactive" | "pausing" | "idle" | "paused" | "processing" | "saving" | "waiting_for_observations" | "waiting_for_storage" | "queued" | "waiting" | "indexing" | "unavailable"; pause_after_current: boolean } };

export const discoveryGroups: Record<DiscoveryGroup, { label: string; description: string; next: string }> = {
  shortlist: { label: "Ready to inspect", description: "Passed the automated review and matches nothing in the catalogs, or you kept it.", next: "Look at the folded transits and the checks. Which star dims, and whether it is a planet, are still open." },
  incomplete: { label: "Awaiting evidence", description: "A catalogued signal has its period, or some checks have not finished.", next: "Unfinished checks retry while the survey runs. Open the signal to see what is missing." },
  screened: { label: "Flagged", description: "The automated review did not keep it, or you screened it out. That does not prove the dip is false.", next: "Look at the score and light-curve tests. You can still keep it." },
  reported: { label: "Catalog matches", description: "Already a known planet, TESS candidate, false positive or catalogued eclipsing binary, or you marked it reported.", next: "Open Prior reports for the catalog entries and transit times. Sharing a period alone does not make two signals the same." },
};
export function discoveryGroup(signal: Pick<SurveySignal, "status" | "flux_status" | "catalog_status" | "catalog_class" | "followup_eligible" | "review" | "covariance_alert">): DiscoveryGroup {
  const review = signal.review?.disposition;
  if (review === "follow-up") return "shortlist";
  if (review === "rejected") return "screened";
  if (review === "known" || (signal.status === "known" && !signal.followup_eligible)) return "reported";
  if (signal.catalog_class === "binary") return "reported";
  if (signal.catalog_class === "unresolved") return "incomplete";
  if (signal.status === "concern") return "screened";
  if (signal.covariance_alert && signal.catalog_status === "checked") return "shortlist";
  return signal.flux_status === "clear" && signal.catalog_status === "checked" ? "shortlist" : "incomplete";
}
export function discoveryDecision(signal: Pick<SurveySignal, "status" | "flux_status" | "catalog_status" | "catalog_class" | "followup_eligible" | "review" | "reason" | "covariance_alert" | "covariance_score">) {
  const review = signal.review?.disposition;
  if (review === "follow-up") return "Kept by you";
  if (review === "rejected") return "Screened out by you";
  if (review === "known") return "Marked as reported by you";
  if (signal.catalog_class === "binary") return "Catalogued eclipsing binary";
  if (signal.catalog_class === "unresolved" && signal.followup_eligible) return "A catalogued signal has this period";
  if (signal.status === "known") {
    const identity = signal.catalog_class === "confirmed" ? "Known planet" : signal.catalog_class === "rejected" ? "Reported false positive" : signal.catalog_class === "unresolved" ? "Known TESS candidate" : "A catalogued signal has this period";
    return signal.flux_status === "concern" ? `${identity} · ${plainFinding(signal.reason) || "Light-curve tests flagged"}`
      : signal.flux_status !== "clear" ? `${identity} · Light-curve tests incomplete` : identity;
  }
  if (signal.status === "concern") return plainFinding(signal.reason);
  if (signal.covariance_alert) return signal.covariance_score == null ? "Kept by the light-curve tests · review score unavailable" : "Passed the automated review · which star dims is unchecked";
  if (signal.flux_status !== "clear") return plainFinding(signal.reason) || "Light-curve tests incomplete";
  return signal.catalog_status !== "checked" ? "Catalog checks incomplete" : "Passed the light-curve tests · which star dims is unchecked";
}
export function discoveryActivity(survey: DiscoverySurvey) {
  const job = survey.active_search;
  const state = survey.activity?.state ?? (job && discoveryActive(job) ? job.state === "running" ? "processing" : job.state === "paused" ? "waiting_for_observations" : "queued" : survey.state === "running" ? "indexing" : survey.state);
  const stages = { finding: "Finding light curves", downloading: "Downloading light curves", catalogs: "Checking catalogs", searching: "Searching for repeated dips", vetting: "Checking signal quality", followup: "Checking other sectors", render: "Preparing scientific figures", source: "Checking the transit source", gathering: "Gathering saved evidence", pixels: "Locating the transit source", reporting: "Preparing the report" };
  const title = state === "processing" ? (job?.stage ? stages[job.stage] : "Processing light curve")
    : state === "waiting" ? (survey.wait_reason === "storage" ? "Waiting for storage space" : /Archive unavailable/i.test(survey.message) ? "Archive unavailable" : /Archive sweep complete/i.test(survey.message) ? "Waiting for new data" : "Waiting")
    : state === "indexing" && /^Indexing sector/.test(survey.message) ? survey.message : {
      inactive: "Paused", pausing: "Pausing", idle: "Not started", paused: "Paused", saving: "Saving results", waiting_for_observations: "Waiting for observation processing", waiting_for_storage: "Waiting for storage space",
      queued: "Queued", indexing: "Finding the next star", unavailable: "Search status unavailable",
    }[state];
  const routinePause = new Set(["Paused", "Paused. Completed results are saved.", "Paused. The current star will finish.", "No active viewers. Resume to continue.", "Shared results are saved.", "Pausing after this star."]);
  const message = job?.message?.replace(/^TIC \d+\s*·\s*/, "");
  // Keep quantitative progress and actionable failures, not a second version of the title.
  const detail = state === "processing" && /\d[\d,.]*\s*(?:of|\/)\s*\d/.test(message ?? "") ? message
    : state === "waiting_for_storage" && message !== title ? message
    : (state === "paused" || (state === "waiting" && survey.wait_reason === "storage")) && survey.message && !routinePause.has(survey.message) ? survey.message : undefined;
  return { state, title, detail, progress: state === "processing" ? job?.progress : undefined, pauseAfterCurrent: survey.activity?.pause_after_current ?? (survey.state === "paused" && !!job && discoveryActive(job)) };
}

export function needsDiscoveryReview(signal: Pick<SurveySignal, "status" | "followup_eligible" | "review">) {
  const disposition = signal.review?.disposition ?? "unreviewed";
  return disposition === "follow-up" || ((signal.followup_eligible || signal.status === "review") && disposition === "unreviewed");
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
