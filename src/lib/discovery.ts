export type DiscoveryTarget = { tic: string; sectors: number[]; sources: string[]; catalog_status?: string; tmag?: number | null; teff?: number | null; radius?: number | null };
export type DiscoveryCatalog = { targets: DiscoveryTarget[]; page: number; has_more: boolean; warning: string | null };
export type KnownSignal = { source: string; name: string; period: number | null; epoch: number | null; disposition: string | null; period_ratio?: number };
export type DiscoveryCandidate = {
  rank: number; period_days: number; epoch_btjd: number; epoch_bjd_tdb: number; duration_hours: number; depth_ppm: number; depth_error_ppm: number;
  snr: number; search_snr: number; odd_even_sigma: number | null; secondary_sigma: number | null; transits: number;
  flags: string[]; matches: KnownSignal[]; folded: number[][];
  events: { epoch: number; depth_ppm: number; error_ppm: number; points: number }[];
  sectors: { sector: number; depth_ppm: number | null; error_ppm: number | null }[];
};
export type DiscoveryResult = {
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
