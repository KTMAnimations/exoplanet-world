import type { FramePreparation, ObservationReview } from "./reduction-selection";

export type ObservationFrame = ObservationReview["frames"][number];

export function canShowReductionImages(review: ObservationReview | null,
  prepared?: FramePreparation["frames"][string]): boolean {
  if (!review) return false;
  if (prepared) return prepared.view === "calibrated" && !prepared.calibration_error;
  return Object.values(review.calibration_review?.counts ?? {}).some(count => count > 0)
    || Object.values(review.calibrations ?? {}).some(Boolean);
}

export function frameWarnings(frame: ObservationFrame, reference?: ObservationFrame, transit?: string): string[] {
  const warnings = [frame.error ? `EXOTIC cannot use this frame: ${frame.error}` : null, frame.uploaded_warning, frame.warning, frame.screening?.star_warning, transit];
  if (!frame.error && reference && !reference.error && (frame.width !== reference.width || frame.height !== reference.height)) {
    warnings.push(`Image dimensions differ from the reference frame (${reference.width} × ${reference.height} px).`);
  }
  return [...new Set(warnings.filter((warning): warning is string => !!warning))];
}

//retry only relative cloud warnings
export function recoverCloudFrames(frames: ObservationFrame[], excluded: string[], reference: ObservationFrame,
  warnings: Record<string, string>, midpoint: number, durationHours: number) {
  if (!Number.isFinite(midpoint) || !Number.isFinite(durationHours) || durationHours <= 0) return [];
  const skipped = new Set(excluded);
  const restored: string[] = [];
  let before = 0, after = 0, center = 0, originalCenter = 0;
  for (const frame of frames) {
    if (!frame.observed_at || frame.error || frame.calibration_error) continue;
    const utc = frame.observed_at;
    const time = Date.parse(/(?:Z|[+-]\d\d:\d\d)$/.test(utc) ? utc : utc + "Z");
    if (!Number.isFinite(time)) continue;
    const hours = (time / 86400000 + 2440587.5 - midpoint) * 24;
    const issues = frameWarnings(frame, reference, warnings[frame.path]);
    const s = frame.screening;
    if (issues.length) {
      if (issues.length !== 1 || !s?.star_warning?.startsWith("Stars ") || issues[0] !== s.star_warning
          || s.rise_warning || s.unavailable || s.sequence_warning || frame.warning || frame.uploaded_warning
          || !Number.isFinite(s.star_signal_adu) || !Number.isFinite(s.background_noise_adu)
          || !(s.background_noise_adu! > 0 && s.star_signal_adu! > 10 * Math.max(1, s.background_noise_adu!))) continue;
      restored.push(frame.path);
    } else if (skipped.has(frame.path)) continue;
    if (hours < -durationHours / 2) before++;
    if (hours > durationHours / 2) after++;
    if (Math.abs(hours) <= durationHours / 4) {
      center++;
      if (!issues.length) originalCenter++;
    }
  }
  //require baseline on both sides
  return !originalCenter && before >= 3 && after >= 3 && center >= 3 ? restored : [];
}

//only revisit isolated astrometry warnings
export function failedLcoAstrometry(frame: ObservationFrame, reference: ObservationFrame, transit?: string) {
  return !transit && !frame.error && !frame.uploaded_warning && !frame.calibration_error && !frame.screening?.sequence_warning
    && !frame.screening?.star_warning && !frame.screening?.unavailable && frame.width === reference.width && frame.height === reference.height
    && frame.warning === "LCO's astrometry failed for this frame.";
}

export function alignedTransitCoverage(timed: { path: string; time: string }[], excluded: Set<string>, matched: Set<string>,
  midpoint: number, durationHours: number) {
  const kept = new Set(timed.filter(frame => !excluded.has(frame.path)).map(frame => frame.path));
  for (const path of matched) kept.add(path);
  return matched.size > 0 && sampledTransit(timed, kept, midpoint, durationHours, 5);
}

//require both shoulders and the center
export function sampledTransit(timed: { path: string; time: string }[], selected: Set<string>, midpoint: number,
  duration: number, minimum: number, baseline = 3) {
  if (!(duration > 0) || !Number.isFinite(midpoint) || selected.size < minimum) return false;
  const seen = new Set<number>();
  const counts = [0, 0, 0, 0];
  for (const { path, time } of timed) {
    if (!selected.has(path)) continue;
    const ms = Date.parse(time);
    if (!Number.isFinite(ms) || seen.has(ms)) return false;
    seen.add(ms);
    const phase = (ms / 86400000 + 2440587.5 - midpoint) * 24 / duration;
    if (phase < -.5) counts[0]++;
    else if (phase > .5) counts[3]++;
    else if (Math.abs(phase) <= .25) counts[phase < 0 ? 1 : 2]++;
  }
  return seen.size === selected.size && counts[0] >= baseline && counts[3] >= baseline && counts[1] >= 3 && counts[2] >= 3;
}

//never mix or guess detector gains
export function transitGainGroup(frames: ObservationFrame[], groups: Record<string, number>[], timed: { path: string; time: string }[],
  midpoint: number, duration: number, minimum: number) {
  const byGain = new Map<string, Set<string>>();
  for (const frame of frames) {
    const values = groups.map(group => group[frame.path]);
    if (values.some(value => !Number.isInteger(value))) return null;
    const key = values.join(",");
    if (!byGain.has(key)) byGain.set(key, new Set());
    byGain.get(key)!.add(frame.path);
  }
  if (byGain.size < 2) return null;
  const viable = [...byGain.values()].filter(files => sampledTransit(timed, files, midpoint, duration, minimum, 2));
  return viable.length === 1 ? viable[0] : null;
}

export function skyBackgroundNote(screening: ObservationFrame["screening"]): string | null {
  const difference = screening?.background_difference_adu;
  if (!screening?.sequence_warning || typeof difference !== "number" || !Number.isFinite(difference)) return null;
  return `${Math.abs(difference).toFixed(1)} ${screening.unit || "image units"} ${difference > 0 ? "above" : "below"} the median of ${screening.background_group_count} matching frames`;
}

export type FrameReviewFilter = "selected" | "all" | "flagged" | "excluded";

export function frameReviewIndices(frames: ObservationFrame[], reference: ObservationFrame | undefined, excluded: string[], filter: FrameReviewFilter,
  transits: Record<string, string> = {}): number[] {
  return frames.flatMap((frame, index) => {
    const visible = filter === "flagged" ? frameWarnings(frame, reference, transits[frame.path]).length > 0
      : filter === "excluded" ? excluded.includes(frame.path) : !excluded.includes(frame.path);
    return visible ? [index] : [];
  });
}
