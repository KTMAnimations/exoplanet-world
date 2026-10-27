/** TOIs worth observing from the ground: lost transit timing and two-transit periods. */
export type Transit = { mid_bjd_tdb: number; mid_utc: string | null; sigma_hours: number };
export type FollowupTarget = {
  toi: string; tic: string; disposition: string; period_days: number | null; duration_hours: number | null; depth_ppm: number | null;
  tmag: number | null; radius_earth: number | null; updated: string | null; links: { exofop: string };
  timing_sigma_hours?: number; window_hours?: number; next?: Transit[]; ground_series?: number | null;
};
export type FollowupList = {
  items: FollowupTarget[]; page: number; has_more: boolean; matching: number; counts: { lost: number; gaps: number }; checked_at: number;
};
export type PeriodAlias = { n: number; period_days: number; transits_seen: number; duration_ratio: number | null; next: Transit[] };
export type PeriodCheck =
  | { state: "building" }
  | { state: "failed"; error: string }
  | { state: "ready"; sectors: number[]; catalog_transits: { mid_btjd: number; depth_ppm: number; error_ppm: number }[]; excluded: number; remaining: PeriodAlias[]; shortest_checked_days: number; truncated: boolean };

export const followupReach: [string, string][] = [["40cm", "0.4 m: depth ≥ 0.3%, T ≤ 13"], ["6in", "6-inch: depth ≥ 1%, T ≤ 12"], ["all", "Any"]];

/** "27 Oct 00:12 UTC"; the year appears only when it differs from now. */
export function utcTime(iso: string | null, now = new Date()) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  const options: Intl.DateTimeFormatOptions = { timeZone: "UTC", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    ...(date.getUTCFullYear() !== now.getUTCFullYear() ? { year: "numeric" } : {}) };
  return `${new Intl.DateTimeFormat("en-GB", options).format(date).replace(",", "")} UTC`;
}

export function hours(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return "—";
  if (value < 1) return value < 1 / 60 ? "<1 min" : `${Math.round(value * 60)} min`;
  return value < 10 ? `${value.toFixed(1)} h` : value < 48 ? `${Math.round(value)} h` : `${(value / 24).toFixed(1)} d`;
}

export function days(value: number | null) {
  if (value == null) return "—";
  return value < 100 ? `${value.toFixed(4)} d` : `${value.toFixed(1)} d`;
}

/** Observed duration over the central-transit duration of a circular orbit around this star. */
export function durationFit(ratio: number | null) {
  if (ratio == null || !Number.isFinite(ratio)) return "—";
  const word = ratio <= 1.1 ? "Fits" : ratio <= 1.5 ? "Long" : "Too long";
  return `${word} · ${ratio.toFixed(2)}`;
}

/** ExoFOP's count of ground-based time-series uploads; unknown stays blank. */
export function groundSeries(count: number | null | undefined) {
  if (count == null) return null;
  return count === 0 ? "No ground light curves" : `${count} ground light curve${count === 1 ? "" : "s"}`;
}
