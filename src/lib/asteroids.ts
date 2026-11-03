export type AsteroidReview = { decision: AsteroidDecision; updated_at: string; observer_code?: string; reviewer_id?: string; history?: Omit<AsteroidReview, "history">[] };
export type AsteroidDecision = "keep" | "artifact" | "unsure" | "unreviewed";
export type AsteroidMark = { index: number; x: number; y: number };
export type AsteroidFinding = { id: string; job_id: string; packet_id: string; search: { date: string; ra: number; dec: number };
  marks: AsteroidMark[]; measured_marks?: AsteroidMark[]; duplicate_of?: string; target?: string; excluded_frames?: number[]; analysis_revision?: number; created_at?: string; decision: AsteroidDecision; observer_code: string; reviewer_id: string; updated_at: string;
  state: "pending" | "ready" | "needs_review" | "failed"; method_sha256: string; track_id?: string;
  result?: { track?: AsteroidTrack | null; reason?: string; source?: string; failed_exposures?: {exposure:string;reason:string}[]; excluded_exposures?: string[]; validation?: string } };
export type AsteroidObservation = { id: string; exposure: string; ra: number; dec: number; mjd_utc: number; uncertainty_arcsec?: number; snr?:number; flux?:number; mag?:number|null; mag_uncertainty?:number|null; band?:string|null; date_utc: string; exptime: number; catalog_id: string; expname: string };
export type AsteroidImages = {
  state: "not_loaded" | "queued" | "loading" | "ready" | "unavailable";
  message?: string;
  frames?: { index: number; marker: [number, number]; width: number; date_utc: string; scale_arcsec_pixel: number; sha256: string; minimum?: number; maximum?: number; auto_limits?: [number, number]; mean?: number }[];
  pixels?: boolean;
};
export type AsteroidFollowup = { state: "pending" | "queued" | "running" | "ready" | "failed" | "cancelled" | "shared"; message?: string; cursor: number;
  fields: { date: string; ra: number; dec: number }[]; groups: { date: string; tracks: AsteroidTrack[] }[]; failures: { date: string; reason: string }[] };
export type AsteroidTrack = {
  id: string; catalog_status: "catalog_match" | "unidentified" | "conflicting_labels" | "unmatched" | "unchecked" | "ambiguous"; catalog_id: string | null;
  rate_arcsec_hour: number; rms_arcsec: number; prediction_error_arcsec: number; span_minutes: number;
  observations: AsteroidObservation[]; images: AsteroidImages; station?: string;
  catalog_name?: string | null;
  calibration?: { astrometric_catalog: string[] | null; photometric_catalog: string[] | null; bands: string[] | null; images: number };
  known_object_check?: { summary?: string; matches?: {name:string;exposure?:string;uncertainty_arcsec:number;separation_arcsec:number}[];
    identities?: {id:string;name:string;exposures:number;max_separation_arcsec:number;max_uncertainty_arcsec:number;motion_residual_arcsec:number|null;result:"match"|"close"|"uncertain"|"distant"|"target";
      jpl?: { result: "match" | "ruled_out" | "lost" | "possible"; sigma3_arcsec: number; max_separation_arcsec?: number } }[] };
  review?: AsteroidReview;
  shared_id?: string;
  shared_review?: { role: "first" | "independent"; state: "awaiting_review" | "agreement" | "disagreement" | "needs_review"; available?: boolean;
    reviews?: Pick<AsteroidReview, "observer_code" | "decision" | "updated_at">[] };
  followup?: AsteroidFollowup | null;
  search_field?: { date: string; ra: number; dec: number };
};
export type AsteroidJob = {
  id: string; dataset: string; state: "queued" | "running" | "ready" | "failed" | "cancelled"; message: string; created_at: string;
  mode?: "images"; search?: { date: string; ra: number; dec: number; width_arcmin: number };
  execution?: "server" | "browser";
  rubin?: { key: string; schema: string; date: string; ra: number; dec: number; span_minutes: number; visits: unknown[] };
  waiting?: number;
  ztf?: { designation: string };
  shared?: boolean;
  device_work?: AsteroidDeviceWork | null;
  survey?: { cursor: number; searched: number; failed: number; skipped?: number; known: number; unchecked: number; duplicates: number; total: number | null; batch: number };
  result?: { tracks: AsteroidTrack[]; detections: number; ambiguous_tracks: number; source: { sha256: string; retrieved_at: string }; scope: string; coordinate_frame?: string; time_scale?: string; observatory?: { mpc_code: string; telescope?: string } | string; known_object_failures?: { exposure: string; reason: string }[] } | null;
};
export type AsteroidDeviceWork = { id: string; sha256: string; target: { kind: "survey" | "field" | "followup"; index: number; track?: string };
  search: { date: string; ra: number; dec: number }; lazy_sources?: boolean;
  rows: { obs_id: string; date_obs?:string; exptime?:number|string; obs_bandpass?:string; access_url?:string; mask_url?:string }[]; files: { row: number; kind: string; bytes?: number; stored_sha256?: string }[]; implementation_sha256: Record<string,string> };
type Interval = { value: number; lower: number; upper: number; n: number } | null;
export type AsteroidBenchmark = {
  state?: "not_run"; version?: string; split?: string; created_at?: string; scope?: string;
  unique_eligible_catalog_identities?: number;
  precision_resolved?: Interval; precision_conservative?: Interval; recall?: Interval;
  totals?: { true_associations: number; false_associations: number; unresolved_associations: number; known_objects: number; recovered_objects: number; missed_objects: number };
  prediction_error_arcsec?: { median: number; p95: number; n: number } | null;
  fields?: { dataset: string; failure?: string | null }[]; control_false_tracks?: number; control_fields_completed?: number;
  targets_met_on_resolved_sample?: boolean;
};
export type AsteroidCatalog = { items: { id: string; date: string; exposures: number; tracklets: number; filter: string }[]; default: string; snapshot_date: string; benchmark: AsteroidBenchmark; rubin?: { allowed: boolean; configured: boolean } };

export type AsteroidRun = {id:string;source:string;search:{date:string;ra:number;dec:number};frames:number;created_at:string;updated_at:string;mine:boolean;flags:number;finding_id:string|null;decisions:Record<Exclude<AsteroidDecision,'unreviewed'>,number>};
export type AsteroidRunView = 'review'|'results'|'sources';
export function asteroidRunHref(run:string,view:AsteroidRunView='review',finding?:string|null) {
  const query=new URLSearchParams({view});
  if(finding)query.set('object',finding);
  return `/asteroids/runs/${run}?${query}`;
}
export type AsteroidObjectStatus = "known" | "unidentified" | "uncertain" | "unchecked" | "pending";
export type AsteroidObject = { key: string; name: string | null; status: AsteroidObjectStatus; nights: string[]; sources: string[]; mag: number | null; bands: string[];
  updated_at: string; observers: string[]; votes: Record<"keep" | "unsure" | "artifact", number>; mine: boolean; runs: string[]; finding_id: string | null; run_id: string };
export type AsteroidObjectMember = { run_id: string | null; ztf_job?: string; rubin_job?: string; track_id?: string; station?: string; source: string; search: { date: string; ra: number; dec: number }; observer_code: string; decision: AsteroidDecision; updated_at: string;
  state: AsteroidFinding["state"]; mine: boolean; finding_id?: string; observations?: Pick<AsteroidObservation, "exposure" | "date_utc" | "mjd_utc" | "ra" | "dec" | "uncertainty_arcsec" | "snr" | "mag" | "mag_uncertainty" | "band">[];
  rate_arcsec_hour?: number; rms_arcsec?: number; span_minutes?: number; calibration?: AsteroidTrack["calibration"]; catalog_status?: AsteroidTrack["catalog_status"];
  identities?: NonNullable<AsteroidTrack["known_object_check"]>["identities"]; summary?: string; reason?: string; marks?: AsteroidMark[] };
export type AsteroidObjectDetail = AsteroidObject & { members: AsteroidObjectMember[] };
export type AsteroidMpcCheck = { state: "unchecked" | "clear" | "reported" | "unavailable" | "not_applicable"; checked_at?: string; designation?: string; station?: string; mpc_observations?: number; station_observations?: number; matching_exposures?: number; our_exposures?: number; note?: string };
export type AsteroidBatch = { id: string; created_at: string; objects: string[]; state: "draft" | "submitted" | "accepted" | "rejected" | "reopened"; observers: string[]; submitter: string | null; submission_id: string | null; submitted_at: string | null };
export type AsteroidReportStatus = "already_reported" | "needs_measurement" | "rubin_held" | "needs_review" | "needs_calibration" | "needs_mpc_check" | "needs_names" | "needs_approval" | "ready" | "batch_draft" | "batch_submitted" | "batch_accepted" | "batch_rejected";
export type AsteroidReportItem = Omit<AsteroidObject, "status"> & { reviews: { yes: number; needed: number }; catalogs: boolean; magnitudes: boolean; mpc: AsteroidMpcCheck; names: boolean; approval: { approved_at: string } | null; batch: { id: string; state: AsteroidBatch["state"] } | null; status: AsteroidReportStatus };
export type AsteroidReport = { admin: boolean; measurer: { name: string; consent_at: string } | null; items: AsteroidReportItem[]; batches: AsteroidBatch[] };
export const REPORT_STATUS: Record<AsteroidReportStatus, string> = { already_reported: "Already at the MPC", needs_measurement: "Needs a Yes measurement", rubin_held: "Rubin reports X05 itself", needs_review: "Needs a second review", needs_calibration: "Missing catalog or magnitude", needs_mpc_check: "Check the MPC", needs_names: "Needs the measurer's name", needs_approval: "Needs approval", ready: "Ready for a batch", batch_draft: "In a draft batch", batch_submitted: "Submitted", batch_accepted: "Accepted by the MPC", batch_rejected: "Rejected by the MPC" };
export const asteroidObjectHref = (key: string) => `/asteroids/objects/${encodeURIComponent(key)}`;
export const asteroidTileHref = (job: string, track?: string) => { const query = new URLSearchParams({ tile: job }); if (track) query.set("track", track); return `/asteroids?${query}`; };
export const OBJECT_STATUS: Record<AsteroidObjectStatus, string> = { known: "Known asteroid", unidentified: "Unidentified · unconfirmed", uncertain: "Catalog match uncertain", unchecked: "Catalog check incomplete", pending: "Awaiting analysis" };
export type AsteroidZtfImage = { id: string; obsjd: number; filter: string; band: string; maglimit: number | null; seeing: number | null; available: boolean; reason?: string;
  predicted: { ra: number; dec: number; sigma3_arcsec: number | null; vmag: number | null }; render?: { width: number; scale_arcsec_pixel: number; marker: [number, number] } };
export type AsteroidZtfMeasurement = { skipped?: boolean; marked: { x: number; y: number }; ra?: number; dec?: number; snr?: number; mag?: number | null; measured_at: string };
export type AsteroidTarget = { id: string; name: string; magnitude: number | null; uncertainty_arcsec: number | null; class: string | null; marks: AsteroidMark[]; worth_measuring: boolean };
export type AsteroidPreliminary = {state:"not_checked"|"ready";tracks:{id:string;marks:AsteroidMark[]}[]};

// Blink intervals in milliseconds. Fast is brisk enough that a moving object
// jumps while the stars hold still, yet every frame is still seen.
export const BLINK_SPEEDS = [[180, "Normal"], [80, "Fast"]] as const;
