// The same compact representations are returned by app.roman.api.
export type RomanMode = "commissioning" | "archive" | "upload" | "demo" | "benchmark";
export type RomanSearch = "both" | "transit" | "lensing";
export type RomanDecision = "unreviewed" | "follow_up" | "rejected" | "uncertain";
export type RomanPlot = "overview" | "events" | "residuals" | "pixels" | "history" | "field" | "ogle";
export type RomanOrigin = { run_id: string; result_id: string };
export type RomanSkyGroup = {
  program: number; detector: string; band: string; first_utc: string; last_utc: string;
  visits: string[]; datasets: string[]; additional_visits: string[]; additional_datasets: string[]; in_original: number;
  chunk: number; chunks: number; raw_only_count: number;
};
export type RomanSkyHistory = {
  checked_utc: string; total_datasets: number; scanned_datasets: number;
  matched_datasets: number; truncated: boolean; warnings: string[]; groups: RomanSkyGroup[];
};
export type RomanRequest = {
  mode: RomanMode;
  name?: string;
  search?: RomanSearch;
  product?: "catalog" | "image";
  ramp_policy?: "strict" | "recovered" | "partial" | "uniform";
  // Commissioning uses preselected program 1054, field 3, WFI06, F146.
  // Archive uses PID 1420, or a supported calibration program.
  program?: 1420 | 1054 | 1018;
  detector?: string;
  band?: string;
  start_utc?: string;
  end_utc?: string;
  ra_deg?: number;
  dec_deg?: number;
  visits?: string[];
  datasets?: string[];
  max_exposures?: number;
  max_sources?: number;
  min_period_days?: number;
  max_period_days?: number;
  min_snr?: number;
  light_curve_csv?: string;
  sources_csv?: string;
  watch?: boolean;
  catalog_checks?: boolean;
  seed?: number;
  trials?: number;
  include_pixels?: boolean;
};
export type RomanRun = {
  id: string;
  name: string;
  mode: RomanMode;
  data_kind: "synthetic" | "imported" | "commissioning" | "science";
  state: "queued" | "running" | "paused" | "complete" | "failed" | "waiting" | "cancelled";
  stage: string;
  message: string;
  progress: number; // 0..100
  created_at: string;
  updated_at: string;
  error: string | null;
  watch: boolean;
  next_check: string | null;
  watch_seconds?: number;
  last_archive_check?: string;
  release_product?: "image" | "catalog";
  revision: number;
  field_refit?: {
    run_id: string; revision: number; excluded: number; retained: number;
    product_bytes: number; mask_sha256: string;
  };
  counts: { exposures: number; sources: number; searched: number; signals: number; flagged: number; reviewed: number; failed: number };
};
export type RomanReview = { decision: RomanDecision; note: string; updated_at?: string };
export type Disposition = "check_field" | "counterpart" | "inconclusive" | "anomaly" | "rising" | "review";
export type RomanResult = {
  disposition?: Disposition | null;
  id: string;
  source_id: string;
  ra_deg: number | null;
  dec_deg: number | null;
  kind: "transit" | "single_dip" | "microlensing" | "short_lens" | "no_signal" | "failed";
  snr: number | null;
  epoch: number | null;
  time_system: string;
  period_days: number | null;
  duration_hours: number | null;
  depth: number | null; // fraction
  event_count: number;
  flags: string[];
  usable: number;
  total: number;
  review: RomanReview;
  catalog_status: string | null;
  localization_status: string | null;
};
export type RomanMetric = {count: number; total: number; rate: number | null; ci95: [number, number] | null };
export type RomanInventory = {
  exposures: number; visits: number; bytes: number; checked_utc: string;
  pointings?: { ra_deg: number; dec_deg: number; exposures: number; visits: number; bytes: number; median_spacing_s: number | null }[];
  ungrouped?: number;
  first_utc: string | null; last_utc: string | null; span_hours: number | null;
  median_spacing_s: number | null; max_offset_deg: number | null;
  missing: number; truncated: boolean; warnings: string[];
};
type Distribution = { count: number; p16: number | null; median: number | null; p84: number | null };
export type RomanExposureChecks = {
  status: "measured" | "unavailable" | "partial";
  assessed: number;
  flagged: number;
  unassessed?: number;
  sampled_sources?: number;
  flagged_ids?: string[];
  weight_by_field?: {
    detector: string; band: string; only_flagged: number; both: number;
    median_weight_fraction: number | null; majority_weight: number;
    majority_with_twelve_remaining: number;
  }[];
  examples?: {
    exposure_id: string; band?: string; detector?: string; issues: string[];
    sources?: number; valid?: number; positive?: number; positive_fraction?: number | null;
    comparisons?: number; median_ratio?: number | null; scatter_fraction?: number | null;
    typical_scatter_fraction?: number | null; excess_scatter_fraction?: number | null;
  }[];
  limitations?: string[];
};
export type RomanCoverage = {
  exposure_checks?: RomanExposureChecks | null;
  sources: number; measurements: number; valid_measurements: number; usable_sources: number;
  valid_points: Distribution; adjacent_scatter_ppm: Distribution; two_hour_scatter_ppm: Distribution;
  median_error_ppm: Distribution; primary_span_days: Distribution;
  window: {
    duration_hours: number; phases: number; sources: number; excluded_sources: number; max_gap_minutes: number; unsampled_sources: number;
    periods: {period_days: number; trials: number; two_fraction: number | null; three_fraction: number | null}[];
  };
  limitations: string[];
};
export type RomanWatchStatus = Pick<RomanRun, "state" | "progress" | "revision" | "watch" | "last_archive_check" | "next_check"> & {
  status_only: true;
  counts: Pick<RomanRun["counts"], "exposures" | "searched">;
  total_results: number;
  has_error: boolean;
};
export type RomanWatchSignal = Pick<RomanResult, "id" | "source_id" | "kind" | "disposition" | "snr" | "period_days" | "duration_hours" | "event_count">;
export type RomanWatchPreview = Omit<RomanWatchStatus, "status_only"> & {
  results: RomanWatchSignal[];
  warnings: number;
};
export type RomanRunDetail = RomanRun & {
  latest_revision: number;
  inventory?: RomanInventory;
  coverage?: RomanCoverage;
  target_origin?: RomanOrigin;
  image_check?: { run_id: string; result_id: string };
  config: RomanRequest; // no raw CSV
  warnings: string[];
  results: RomanResult[];
  total_results: number;
  benchmark?: {summary: Record<string, RomanMetric>; limitations: string[]};
};
export type RomanOgleMethod = "catalog" | "linear" | "quadratic" | "recent_linear";
export type RomanOgleComparison = {
  status: "compared" | "insufficient";
  name?: string | null;
  period_days?: number | null;
  epoch_hjd?: number | null;
  separation_arcsec?: number | null;
  band?: string | null;
  url?: string | null;
  sha256?: string | null;
  rows?: number | null;
  used?: number | null;
  reason?: string | null;
  selected_model?: RomanOgleMethod | null;
  seasons?: {
    year: number; median_hjd: number | null; n: number;
    primary_phase: number | null; offset_minutes: number | null;
  }[] | null;
  backtests?: {
    year: number; last_training_year: number;
    absolute_error_minutes: Partial<Record<RomanOgleMethod, number>>;
  }[] | null;
  models?: {
    method: RomanOgleMethod; phase_shift?: number | null; offset_minutes?: number | null;
    median_backtest_error_minutes?: number | null; pearson?: number | null;
    omitted_visit_rms_fraction?: number | null; template_rms_fraction?: number | null;
  }[] | null;
  observations?: number | null;
  visits?: number | null;
  constant_omitted_rms_fraction?: number | null;
  linear_omitted_rms_fraction?: number | null;
  quadratic_omitted_rms_fraction?: number | null;
  limitations?: string[] | null;
  citations?: string[] | null;
};
export type RomanResultDetail = RomanResult & {
  target_origin?: RomanOrigin | null;
  field_refit?: (NonNullable<RomanRun["field_refit"]> & { original_results?: Pick<RomanResult, "id" | "kind">[] }) | null;
  data_kind: RomanRun["data_kind"];
  run_name: string;
  activity?: { action: "fit" | "catalogs" | "calibrate" | "historical" | "ogle" | "refine"; state: "queued" | "running" | "complete" | "failed"; error: string | null; updated_at: string };
  signal: Record<string, unknown> | null;
  metadata: Record<string, unknown>;
  diagnostics: Record<string, unknown>;
  field_vetting?: Record<string, unknown> | null;
  can_check_images?: boolean;
  image_check?: {run_id: string; state: RomanRun["state"] | "unavailable"; progress: number | null; selected: number; ramp_policy: string} | null;
  paired_photometry?: Record<string, unknown> | null;
  assessment?: { disposition: Disposition; reasons: string[]; next_steps: string[]; applied_checks: string[] } | null;
  calibration?: Record<string, unknown> | null;
  eclipse_limits?: Record<string, unknown>;
  later_eclipse_limits?: Record<string, unknown>;
  historical?: Record<string, unknown> | null;
  can_check_ogle?: boolean;
  ogle?: RomanOgleComparison | null;
  catalogs: Record<string, unknown> | null;
  localization: Record<string, unknown> | null;
  follow_up: Record<string, unknown> | null;
  refinement?: Record<string, unknown> | null;
  plots: RomanPlot[];
  revision: number;
};
