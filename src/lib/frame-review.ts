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
