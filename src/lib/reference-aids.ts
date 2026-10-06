import type { FramePreview } from "./frames";

export type CalibrationReport = {
  engine: string; available: boolean; counts: { bias: number; dark: number; flat: number };
  warnings: string[]; applied?: ("bias" | "dark" | "flat")[];
  full_calibration?: boolean; approximate?: boolean; display_only: true;
};
export type CalibratedPreview = FramePreview & { calibration: CalibrationReport; frame_review_revision: string };
export type CatalogMarker = {
  pixel: [number, number]; label: string; kind: "catalog-target" | "catalog-comparison";
  ra: number; dec: number;
};
export type PlateSolverName = "auto" | "astrometry.net" | "astap";
export type PlateSolution = {
  state: "idle" | "queued" | "uploading" | "solving" | "succeeded" | "failed" | "cancelled";
  message: string; configured: boolean; reference_file: string; frame_review_revision: string;
  planet_name: string; catalog_host: string;
  astap_configured?: boolean; nova_configured?: boolean;
  requested_solver?: PlateSolverName; solver?: Exclude<PlateSolverName, "auto">; astap_log?: string;
  wcs_sha256?: string;
  started_at?: number; last_checked_at?: number; submission_id?: number;
  job_id?: number; job_ids?: number[]; job_status?: string;
  detected_sources_image?: string; detected_sources_job_id?: number;
  solver_log?: string; log_job_id?: number; log_updated_at?: number;
  progress?: { at: number; message: string }[];
  chart_projection_version?: number;
  calibrated?: boolean; width?: number; height?: number; markers?: CatalogMarker[];
};
export const plateSolveActive = (state: PlateSolution["state"]) => ["queued", "uploading", "solving"].includes(state);

export function catalogHost(planetName: string): string | null {
  const name = planetName.trim();
  return name.length <= 80 && /^.+ [b-z]$/.test(name) ? name.slice(0, -2).trim() || null : null;
}

export function validateAidReference(aid: { reference_file?: string; file?: string; frame_review_revision: string; width?: number; height?: number; planet_name?: string },
  reference: { reference_file: string; frame_review_revision: string; width: number; height: number; planet_name?: string }) {
  if ((aid.reference_file ?? aid.file) !== reference.reference_file || aid.frame_review_revision !== reference.frame_review_revision
    || (aid.width !== undefined && aid.width !== reference.width) || (aid.height !== undefined && aid.height !== reference.height)) {
    throw new Error("The reference frame changed. Review frames again before selecting stars.");
  }
  if (reference.planet_name !== undefined && aid.planet_name !== reference.planet_name) {
    throw new Error("The planet changed. Plate solve again to load its catalog guides.");
  }
}

export function solvedTargetPixel(solution: PlateSolution | null, reference: {
  reference_file: string; frame_review_revision: string; width: number; height: number;
}, planetName: string): [number, number] | null {
  if (!solution || solution.state !== "succeeded" || solution.planet_name !== planetName
    || solution.reference_file !== reference.reference_file || solution.frame_review_revision !== reference.frame_review_revision
    || solution.width !== reference.width || solution.height !== reference.height) return null;
  const targets = solution.markers?.filter(marker => marker.kind === "catalog-target") ?? [];
  if (targets.length !== 1) return null;
  const [x, y] = targets[0].pixel;
  if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || y < 0 || x >= reference.width || y >= reference.height) return null;
  const pixel: [number, number] = [Math.round(x), Math.round(y)];
  return pixel[0] < reference.width && pixel[1] < reference.height ? pixel : null;
}
