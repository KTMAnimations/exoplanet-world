import type { FramePreparation, ObservationReview } from "./reduction-selection";

export type ObservationFrame = ObservationReview["frames"][number];

export function canShowReductionImages(review: ObservationReview | null,
  prepared?: FramePreparation["frames"][string]): boolean {
  if (!review) return false;
  if (prepared) return prepared.view === "calibrated" && !prepared.calibration_error;
  return Object.values(review.calibration_review?.counts ?? {}).some(count => count > 0)
    || Object.values(review.calibrations ?? {}).some(Boolean);
}

export function frameWarnings(frame: ObservationFrame, reference?: ObservationFrame): string[] {
  const warnings = [frame.error ? `EXOTIC cannot use this frame: ${frame.error}` : null, frame.uploaded_warning, frame.warning, frame.screening?.sequence_warning];
  if (!frame.error && reference && !reference.error && (frame.width !== reference.width || frame.height !== reference.height)) {
    warnings.push(`Image dimensions differ from the reference frame (${reference.width} × ${reference.height} px).`);
  }
  return [...new Set(warnings.filter((warning): warning is string => !!warning))];
}

export type FrameReviewFilter = "selected" | "all" | "flagged" | "excluded";

export function frameReviewIndices(frames: ObservationFrame[], reference: ObservationFrame | undefined, excluded: string[], filter: FrameReviewFilter): number[] {
  return frames.flatMap((frame, index) => {
    const visible = filter === "flagged" ? frameWarnings(frame, reference).length > 0
      : filter === "excluded" ? excluded.includes(frame.path) : !excluded.includes(frame.path);
    return visible ? [index] : [];
  });
}
