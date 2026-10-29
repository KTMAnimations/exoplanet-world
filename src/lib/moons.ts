export type MoonEvent = { cycle: number; sector: number; state: string; flags?: string[]; reason?: string; midpoint_btjd?: number;
  midpoint_error_seconds?: number; duration_hours?: number; duration_error_hours?: number; depth_ppm?: number;
  timing_residual_seconds?: number; radius_ratio?: number; radius_error?: number; depth_error_ppm?: number;
  transit_key?: string; run?: string; time_btjd?: number; epoch_number?: number };
export type MoonIndicatorScan = { state: string; frequencies_tested?: number; frequency_grid_capped?: boolean;
  peaks?: { period_in_planet_orbits: number; delta_chi2: number }[]; spectrum?: number[][];
  fold?: { points: number[][]; model: number[][]; period_in_planet_orbits: number } };
export type MoonCoverage = { mission?: string; sector: number; quarter?: number; bins: number[][];
  observed_points: number; usable_points: number; rejected_points: number; start_btjd: number; end_btjd: number;
  expected: { cycle: number; time_btjd: number; state: string; observed_points: number; usable_points: number }[] };
export type MoonOrigami = { state: string; reason?: string; scan: number[][]; best?: { mass_ratio: number; delta_chi2: number };
  fold?: { points: number[][] }; residual_stack?: { points: number[][] }; assumptions: string[]; scope?: string; reference?: string };
export type MoonCalibration = { reference_score: number | null; threshold: number; null: { state: string; trials: number;
  exceedances?: number; empirical_tail_probability?: number; binomial_interval_95?: number[]; resolution?: number; scope?: string };
  sensitivity: { id: string; parameters: Record<string, unknown>; trials: number; recovered: number; recovery_fraction: number;
    binomial_interval_95: number[]; interpretation: string }[]; interpretation: string };
export type MoonMethodCalibration = { methods: { method: string; reference_score: number | null; null_trials: number;
  empirical_tail_probability: number | null; resolution: number | null; threshold: number;
  injections: { id: string; parameters: Record<string, unknown>; trials: number; recovered: number; binomial_interval_95: number[] }[] }[]; scope: string };
export type MoonTarget = { id: string; name: string; host: string; tic: string | null; kepid?: string; parameters: Record<string, number | string | null>;
  catalogue?: { provider: string; checked_at: number; url: string; sha256: string };
  eligibility?: { state: string; reason: string; usable_transits?: number; policy: string };
  coverage: { state: string; sectors?: number; products?: { sequence_number: number; provenance_name: string; dataURL: string; t_exptime: number; mission?: string; quarter?: number }[]; reason?: string };
  assessment: { state: string; reason?: string; score?: number | null; independent_score?: number | null;
    measured_sectors?: number; available_sectors?: number; excluded_campaigns?: { sector: number; reason: string; products_checked: number }[]; controls_completed?: number; controls_planned?: number;
    current_result_task?: string; reference_task?: string; independent_task?: string; calibration?: MoonCalibration; method_calibration?: MoonMethodCalibration; updated?: number } };
export type MoonFit = { state: string; reason?: string; delta_chi2?: number; delta_bic?: number; evaluations?: number; budget?: number;
  planet?: Record<string, number>; moon?: Record<string, number>; assumptions?: string[]; interpretation?: string;
  convergence?: { converged: boolean; convergence_scope: string }; held_out_cycles?: number[];
  held_out?: { state: string; delta_chi2?: number; scope?: string };
  alternatives?: { model: string; chi2: number; delta_bic_vs_moon?: number; scope: string }[] };
export type MoonReviewCurve = { cycle: number; sector: number; held_out: boolean; has_moon?: boolean; has_fit?: boolean; reason?: string; quality?: string; flags?: string[]; center_btjd: number; points: [number, number, number | null, number | null, number, number][]; original_points: number };
export type MoonCurveReview = { events: MoonReviewCurve[]; available_events: number; scope: string; sampled_events?: boolean };
export type MoonCurveResponse = { state: "preparing" | "ready"; review_curves?: MoonCurveReview; source_sha256?: string; display_version?: string };
export type MoonResult = { id: string; stage: string; result: { measurement?: { events: MoonEvent[]; assumptions: string[]; reason?: string; planet?: { epoch: number; period: number }; coverage?: MoonCoverage };
  fit?: MoonFit; indicators?: { events: MoonEvent[]; usable_event_count: number; excluded_event_count: number;
    timing?: MoonIndicatorScan; duration?: MoonIndicatorScan; radius?: MoonIndicatorScan; depth?: MoonIndicatorScan;
    alternative_timing_checks?: { model: string; delta_chi2: number; interpretation: string }[] };
  review_curves?: MoonCurveReview; origami?: MoonOrigami; coverage?: MoonCoverage[];
  shadows?: { peaks: { cycle: number; sector: number; depth_ppm: number; offset_hours: number; duration_hours: number; formal_snr: number }[]; calibration: string };
  science: string; inputs: string[]; execution?: { elapsed_seconds: number; resumed: boolean } } };
export type MoonDetail = { target: MoonTarget; tasks: { id: string; stage: string; state: string; error?: string; attempts: number }[]; results: MoonResult[]; interpretation: string;
  historical?: boolean; previous_runs?: { id: string; stage: string; completed_at: number }[] };
export type MoonsSummary = { targets: number; tasks: Record<string, number>; contributors_online: number; completed_contributions: number; current_completed_contributions?: number;
  storage: { limit_bytes: number; stored_bytes: number; reserved_bytes: number; protected_bytes: number; expires_after_seconds: number };
  catalogue: { checked_at: number } | null; error?: { message: string } | null };

export function moonStatus(state: string) {
  return ({ "not-searched": "Awaiting coverage", measuring: "Measuring transits", "joint-search": "Searching exomoon orbits",
    screening: "Checking data", "not-selected": "Insufficient usable data",
    "limited-search": "Search incomplete", "awaiting-independent-check": "Awaiting independent check", "signal-under-review": "Signal under review",
    "data-needed": "More data needed", "data-unusable": "Data could not be fitted", "physical-priors-needed": "Planet constraints needed",
    "insufficient-transits": "Too few transits", "larger-allocation-needed": "Larger computer needed",
    "no-admissible-model-sampled": "No admissible orbit found" } as Record<string, string>)[state] ?? state.replaceAll("-", " ");
}
export function moonCampaignProgress(target: MoonTarget) {
  const measured = target.assessment.measured_sectors ?? 0;
  const excluded = target.assessment.excluded_campaigns?.length ?? 0;
  const total = target.assessment.available_sectors ?? target.coverage.products?.length ?? 0;
  return `${measured} / ${total} campaigns measured${excluded ? ` · ${excluded} unusable` : ""}`;
}
export function moonNumber(value: unknown, digits = 2) { return typeof value === "number" && Number.isFinite(value) ? value.toLocaleString(undefined, { maximumFractionDigits: digits }) : "—"; }
export function moonSegment(sector: number) { return sector < 0 ? `Kepler Q${-sector - 1}` : `TESS sector ${sector}`; }
export function moonPendingOutputs(detail?: MoonDetail | null) {
  if (!detail) return { searches: "Loading search status…", sensitivity: "Loading search status…" };
  const { target, tasks, results } = detail;
  const complete = target.assessment.measured_sectors ?? results.filter(item => item.stage === "measure").length;
  const total = target.assessment.available_sectors ?? target.coverage.products?.length ?? target.coverage.sectors ?? 0;
  const excluded = target.assessment.excluded_campaigns?.length ?? 0;
  if (detail.historical) return { searches: "This earlier analysis has no search outputs.", sensitivity: "This earlier analysis has no recovery tests." };
  if (target.assessment.state === "not-selected") {
    const reason = target.eligibility?.reason ?? target.assessment.reason ?? "Insufficient usable data.";
    return { searches: `Search not scheduled: ${reason}`, sensitivity: `Recovery tests not scheduled: ${reason}` };
  }
  if (complete + excluded < total) return {
    searches: `${complete} of ${total} campaigns measured.${excluded ? ` ${excluded} unusable.` : ""} Waiting for ${total - complete - excluded} more before running these searches.`,
    sensitivity: `Waiting for transit measurements (${complete}/${total} campaigns), then orbital fits.`,
  };
  const diagnostic = tasks.find(item => item.stage === "diagnostics");
  const orbital = tasks.find(item => item.stage === "joint");
  return {
    searches: diagnostic?.state === "leased" ? "Running timing, duration, depth and residual searches…"
      : diagnostic ? "Searches queued. Browser contributions can run this step." : "Waiting for transit measurements.",
    sensitivity: results.some(item => item.stage === "joint")
      ? tasks.some(item => item.stage === "control-joint" && item.state === "leased") ? "Running injected-moon and noise tests…" : "Injected-moon and noise tests queued."
      : orbital?.state === "leased" ? "Fitting moon orbits before recovery tests."
      : "Orbital fits queued. Contributions run these automatically when the task fits the device.",
  };
}
export function moonBytes(value: number) { return value >= 1024 ** 3 ? `${moonNumber(value / 1024 ** 3, 2)} GiB` : value >= 1024 ** 2 ? `${moonNumber(value / 1024 ** 2, 1)} MiB` : value >= 1024 ? `${moonNumber(value / 1024, 1)} KiB` : `${value} B`; }
