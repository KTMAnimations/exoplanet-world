import type { DiscoveryFigure, DiscoveryJob } from "./discovery";
import type { BinaryCatalog } from "./review-curve";
import { consensusLine } from "./consensus.ts";

export type InvestigationState = "queued" | "running" | "paused" | "ready" | "needs_followup" | "reported";
export type InvestigationCheck = { key: string; label: string; status: string; finding: string };
export type InvestigationReport = { state: InvestigationState; catalog_class: string; issue: string; checks: InvestigationCheck[]; retryable: boolean; pixels: { figure?: DiscoveryFigure }; archive?: InvestigationArchive; validation: { status: string; reason: string }; planet_validated: false; novelty_verified: false;
  science_state?: "flagged" | "source_unresolved" | "awaiting_data" | "supported" | "previously_reported";
  followup_plan?: { status: string; reason?: string; required_precision_on_depth_ppm?: number | null; limitations?: string;
    windows: { mid_bjd_tdb: number; start_bjd_tdb: number; end_bjd_tdb: number; timing_sigma_minutes: number; timing_resolved: boolean }[] };
};
export type ArchiveStar = { source_id: string; separation_arcsec: number; rp: number | null; g: number | null; band?: string; required_depth?: number | null; photometry?: "eclipse" | "cleared" | "inconclusive" | null; centroid?: "excluded" | null };
export type ArchiveVariable = { catalog: string; name: string; type: string; period_days: number | null; separation_arcsec: number; period_ratio: number | null; binary: boolean; exoplanet: boolean; url: string };
export type LcoNight = { night: string; site: string; telescope: string; instrument: string; filter: string; object: string; frames: number; in_transit: number;
  before: number; after: number; timing_reliable: boolean; predicted_mid_bjd_tdb: number; timing_sigma_minutes: number | null; first: string; last: string };
export type InvestigationArchive = {
  version?: string; rows: InvestigationCheck[]; figure?: DiscoveryFigure | null; radius_arcsec?: number; ephemeris_source?: string; depth_ppm?: number | null;
  target?: { source_id: string; rp: number | null; ruwe?: number | null; identity?: string } | null; blended?: ArchiveStar[];
  stars_total?: number; stars?: ArchiveStar[]; variables_total?: number; variables?: ArchiveVariable[];
  ztf?: { status?: string; finding?: string | null }; rubin?: { status?: string; finding?: string | null };
  lco?: { status?: string; finding?: string; frames?: number; truncated?: boolean; archive?: string; nights: LcoNight[] };
};
export type Investigation = {
  shared?: boolean; automatic?: boolean;
  removed?: boolean;
  id: string; tic: string; rank: number; parent_job: string | null; source_job: string | null; job_id?: string; evidence_job?: string; period_days: number | null;
  source_type?: "catalog"; catalog_candidate?: InvestigationCandidate & { source?: "TOI" | "TCE"; provenance: { url: string; query?: string; checked_at: number; run?: string; tceid?: string } }; observation_ids?: string[];
  state: InvestigationState; message: string; progress: number; catalog_class: string; updated_at: number; retry_at?: number; pause_reason?: string;
  /** The catalogued object the signal is; null when catalogs share only its period, absent on records not yet rechecked. */
  catalog_match?: CatalogMatch | null;
  /** The star in the TESS eclipsing-binary catalogs, as context. */
  binary_catalog?: BinaryCatalog | null;
  /** What the latest report found: a check against a planet, an unresolved source, missing data, or none of these. */
  science_state?: InvestigationReport["science_state"];
  /** Place in the order queued investigations start; absent while running, waiting or finished. */
  queue_position?: number;
  wait_reason?: "retry" | "observations" | "worker" | "storage" | "details";
  history: { job_id: string; at: number }[]; job?: DiscoveryJob & { investigation?: InvestigationReport };
  /** Detail responses say whether processing runs, so the detail view needs no list request. */
  enabled?: boolean;
};
export type CatalogMatch = { name: string; source: string | null; disposition: string | null };
export type InvestigationCandidate = { name: string; tic: string; disposition: string; period_days: number | null; duration_hours: number | null; missing: string[] };
export type InvestigationGroup = "ready" | "followup" | "active" | "known";
/** "mine": started by this account; "automatic": picked by the server or other accounts from shared work. */
export type InvestigationScope = "mine" | "automatic";
export type Investigations = {
  catalog_unavailable?: string[]; catalog_pending?: number;
  items: Investigation[]; page: number; has_more: boolean; enabled: boolean; total?: number; counts?: Record<InvestigationGroup, number>;
  scopes?: Record<InvestigationScope, number>;
};
export type Result = "pass" | "concern" | "followup" | "known" | "open";
/** The word shown for a check's status, and its color class. */
export function checkResult(status: string, key?: string): [string, Result] {
  // The catalog row passes whenever every catalog answered; what they said is its finding.
  if (key === "catalog" && status === "clear") return ["Checked", "open"];
  return ({ clear: ["Pass", "pass"], concern: ["Concern", "concern"], known: ["Known planet", "known"], available: ["Images found", "pass"],
    unavailable: ["Unavailable", "open"], none: ["None", "open"], not_evaluated: ["Unresolved", "open"] } as Record<string, [string, Result]>)[status] ?? ["Not checked", "open"];
}
export const stateResult = (state: InvestigationState): Result => state === "ready" ? "pass" : state === "needs_followup" ? "followup" : state === "reported" ? "known" : "open";
export const investigationState = (state: InvestigationState) => ({ queued: "Queued", running: "Investigating", paused: "Paused", ready: "Ready for review", needs_followup: "Needs follow-up", reported: "Previously reported" })[state];
/** What a finished investigation asks of a reviewer next. */
export function nextStep(item: Pick<Investigation, "state" | "science_state">) {
  if (item.state === "ready") return "Next: check papers on this star and its follow-up notes. If nothing explains the signal, it can be reported to ExoFOP as a community candidate (CTOI).";
  if (item.state === "reported") return "Nothing to do: catalogs already categorize it.";
  if (item.state !== "needs_followup") return null;
  if (item.science_state === "flagged") return "A check below argues against a planet. If you agree, remove it; if the check looks wrong, compare it with the figures.";
  if (item.science_state === "source_unresolved") return "A nearby star could be the source. Images that separate the stars, or the dip's position in more sectors, can settle it.";
  if (item.science_state === "awaiting_data") return "More transits or better timing are needed. New TESS sectors are checked automatically.";
  return "The checks marked Concern or Unresolved below need more data or a closer look.";
}
/** The finished state in words, split by what the report found. */
export function outcomeText(item: Pick<Investigation, "state" | "science_state">) {
  if (item.state !== "needs_followup") return investigationState(item.state);
  return item.science_state === "flagged" ? "Failed a check" : item.science_state === "source_unresolved" ? "Unclear which star"
    : item.science_state === "awaiting_data" ? "Needs more data" : "Needs follow-up";
}
/** What each list group holds. */
export const groupHelp: Record<InvestigationGroup, string> = {
  ready: "Passed every automatic check, and no catalog categorizes it. Check papers, then report it if nothing explains it.",
  followup: "Not ready yet: a check failed, it is unclear which star dims, or more data is needed. Each row says which.",
  active: "One at a time, in this order: ones you start, then signals no catalog lists, then known candidates, then known planets and false positives. Every fourth turn goes to the oldest.",
  known: "Already categorized: known planets, reported false positives and catalogued eclipsing binaries.",
};

/** A queued investigation's place, or its activity. */
export const queueText = (item: Investigation, enabled: boolean) => !["queued", "running", "paused"].includes(item.state) ? outcomeText(item)
  : investigationActivity(item, enabled) !== "Queued" ? investigationActivity(item, enabled)
  : item.queue_position ? `#${item.queue_position} in queue` : item.job_id ? "Up next" : "Queued";
/** Worker messages can begin with a lowercase vetting phrase. */
export const capitalized = (text: string | null | undefined) => text ? text.charAt(0).toUpperCase() + text.slice(1) : "";

/** "TESS pipeline signal (TCE)" or "TIC 123 · TESS candidate"; a name that already starts with the TIC does not repeat it. */
export function investigationSource(item: { tic: string; catalog_candidate?: { name: string; source?: string } | null }) {
  const candidate = item.catalog_candidate;
  if (!candidate) return null;
  const source = candidate.source === "TCE" ? "TESS pipeline signal (TCE)" : "TESS candidate";
  return candidate.name.startsWith(`TIC ${item.tic}`) ? source : `TIC ${item.tic} · ${source}`;
}

/** What catalogs say the signal is, naming the object whose transits it shares. */
export function investigationOrigin(item: { catalog_class: string; catalog_match?: CatalogMatch | null }) {
  const match = item.catalog_match, name = match ? ` ${match.name}` : "";
  if (item.catalog_class === "confirmed") return `Known planet${name}`;
  if (item.catalog_class === "rejected") return `Reported false positive${name}`;
  if (item.catalog_class === "binary") return "Catalogued eclipsing binary";
  if (item.catalog_class === "unmatched") return "No catalog match";
  if (item.catalog_class !== "unresolved") return "Catalog checks incomplete";
  if (match === undefined) return "Known TESS candidate";
  return !match ? "No catalog match at these transit times" : `${match.source === "TCE" ? "Earlier" : "Known"} ${candidateKind(match.source)}${name}`;
}

const candidateKind = (source: string | null) => source === "TOI" ? "TESS candidate" : source === "CTOI" ? "community candidate" : source === "TCE" ? "TESS pipeline signal" : "published candidate";

/** What the catalogs already call a signal, for the list's own column. */
export function knownAs(item: Pick<Investigation, "catalog_class" | "catalog_match" | "catalog_candidate">) {
  const seed = item.catalog_candidate, match = item.catalog_match;
  if (item.catalog_class === "binary") return "Eclipsing binary (catalogued)";
  if (seed) return seed.source === "TCE" ? "TESS pipeline signal, never a TOI" : "TESS candidate";
  if (item.catalog_class === "confirmed") return match ? `Planet ${match.name}` : "Known planet";
  if (item.catalog_class === "rejected") return match ? `False positive ${match.name}` : "Reported false positive";
  if (item.catalog_class === "unresolved" && match !== null) return match ? `${sentence(candidateKind(match.source))} ${match.name}` : "TESS candidate";
  return item.catalog_class === "unmatched" || item.catalog_class === "unresolved" ? "Not catalogued" : "Catalogs unchecked";
}
const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

/** Check names in plain words; the report keeps the worker's. */
/** The Known as line on an investigation's page. */
export function investigationConsensus(item: Pick<Investigation, "catalog_class" | "catalog_match" | "catalog_candidate" | "binary_catalog">) {
  const seed = item.catalog_candidate;
  const uncategorized = seed?.source === "TCE" ? "a TESS pipeline signal that never became a TOI" : "found by this site's search; no match in checked catalogs";
  if (seed && seed.source !== "TCE" && !["confirmed", "rejected"].includes(item.catalog_class))
    return consensusLine("unresolved", { match: { name: seed.name, source: "TOI", disposition: seed.disposition }, uncategorized });
  if (seed && item.catalog_class === "unresolved") return "A catalogued signal shares this period; see Catalogs below";
  return consensusLine(item.catalog_class, { match: item.catalog_match, binary: item.binary_catalog, uncategorized });
}

const checkLabels: Record<string, string> = {
  catalog: "Catalogs", inputs: "TESS observations", ephemeris: "Predicted transit times", flux: "Light-curve tests",
  pixels: "Which star dims", nearby: "Nearby stars", variables: "Known variable stars", lco: "Archived telescope images",
  timing: "Period", binary_model: "Companion star",
};
export const checkLabel = (check: InvestigationCheck) => checkLabels[check.key] ?? check.label;
export function investigationActivity(item: Investigation, enabled: boolean) {
  if (!["queued", "running", "paused"].includes(item.state)) return investigationState(item.state);
  if (!enabled || item.pause_reason === "inactive") return "Paused";
  if (item.wait_reason === "retry") return "Retry scheduled";
  if (item.wait_reason === "storage") return "Waiting for storage";
  if (item.wait_reason === "observations") return "Waiting for reductions to finish";
  if (item.wait_reason === "details") return "Waiting for search details";
  if (item.wait_reason === "worker") return "Queued";
  return investigationState(item.state);
}

/** Apply a confirmed removal immediately; the next poll fills the page again. */
export function withoutInvestigation(data: Investigations | null, id: string): Investigations | null {
  const item = data?.items.find(item => item.id === id);
  if (!data || !item) return data;
  const group: InvestigationGroup = item.state === "ready" ? "ready" : item.state === "needs_followup" ? "followup" : item.state === "reported" ? "known" : "active";
  return { ...data, items: data.items.filter(item => item.id !== id),
    total: data.total == null ? undefined : Math.max(0, data.total - 1),
    counts: data.counts ? { ...data.counts, [group]: Math.max(0, data.counts[group] - 1) } : undefined };
}
