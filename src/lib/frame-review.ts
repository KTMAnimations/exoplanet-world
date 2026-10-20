import type { ObservationReview } from "./reduction-selection";

export type ObservationFrame = ObservationReview["frames"][number];

export function frameWarnings(frame: ObservationFrame, reference?: ObservationFrame): string[] {
  const warnings = [frame.error ? `EXOTIC cannot use this frame: ${frame.error}` : null, frame.uploaded_warning, frame.warning, frame.screening?.sequence_warning];
  if (!frame.error && reference && !reference.error && (frame.width !== reference.width || frame.height !== reference.height)) {
    warnings.push(`Image dimensions differ from the reference frame (${reference.width} × ${reference.height} px).`);
  }
  return [...new Set(warnings.filter((warning): warning is string => !!warning))];
}
