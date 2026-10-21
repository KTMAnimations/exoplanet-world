import type { FramePreview } from "./frames";

export type ReferenceActivity = { message: string; completed?: number; total?: number; blocking?: boolean };

export type CalibrationReport = {
  engine: string; available: boolean; counts: { bias: number; dark: number; flat: number };
  warnings: string[]; applied?: ("bias" | "dark" | "flat")[];
  full_calibration?: boolean; approximate?: boolean; display_only: true;
  existing_calibration?: boolean; existing_steps?: ("bias" | "dark" | "flat")[]; cache_key?: string; error?: string;
  on_demand?: boolean;
};
export type CalibratedPreview = FramePreview & { calibration: CalibrationReport; frame_review_revision: string };
export type CatalogMarker = {
  pixel: [number, number]; label: string; kind: "catalog-target" | "catalog-comparison";
  ra: number; dec: number;
};
export type PlateSolverName = "auto" | "astrometry.net" | "astap" | "local-astrometry.net";
export type PlateSolution = {
  status_retry_at?: number;
  status_recovery_attempts?: number;
  error_stage?: string | null;
  state: "idle" | "queued" | "uploading" | "solving" | "succeeded" | "failed" | "cancelled";
  message: string; configured: boolean; reference_file: string; frame_review_revision: string;
  planet_name: string; catalog_host: string;
  astap_configured?: boolean; nova_configured?: boolean; local_astrometry_configured?: boolean;
  requested_solver?: PlateSolverName; solver?: Exclude<PlateSolverName, "auto"> | "header"; astap_log?: string;
  local_astrometry_log?: string; solve_elapsed_seconds?: number; geometry_preserved?: boolean;
  wcs_sha256?: string;
  execution_location?: "server";
  started_at?: number; last_checked_at?: number; submission_id?: number;
  job_id?: number; job_ids?: number[]; job_status?: string;
  detected_sources_image?: string; detected_sources_job_id?: number;
  solver_log?: string; log_job_id?: number; log_updated_at?: number;
  progress?: { at: number; message: string }[];
  chart_projection_version?: number;
  catalog_state?: "pending" | "ready" | "partial" | "unavailable";
  catalog_attempts?: number; catalog_retry_at?: number; catalog_updated_at?: number;
  superseded?: boolean; calibrated?: boolean; width?: number; height?: number; markers?: CatalogMarker[];
};
export const plateSolveActive = (state: PlateSolution["state"]) => ["queued", "uploading", "solving"].includes(state);

export function needsAstrometryKey(message: string): boolean {
  return /^(?:Astrometry\.net API key was not accepted|Add an astrometry\.net API key|Could not read your Astrometry\.net key)\b|Add your Astrometry\.net key in Setup to enable fallback/i.test(message);
}

export function catalogHost(planetName: string): string | null {
  const name = planetName.trim();
  if (name.length > 80 || /[\u0000-\u001f\u007f/\\]/.test(name)) return null;
  if (/^.+ [b-z]$/.test(name)) return name.slice(0, -2).trim() || null;
  return /^(TOI|KOI|EPIC)[ _-]?\d+\.\d{2}$/i.test(name) ? name.replace(/\.\d{2}$/, "") : null;
}

export function validateAidReference(aid: { reference_file?: string; file?: string; frame_review_revision: string; width?: number; height?: number; planet_name?: string },
  reference: { reference_file: string; frame_review_revision: string; width: number; height: number; planet_name?: string }) {
  if ((aid.reference_file ?? aid.file) !== reference.reference_file || aid.frame_review_revision !== reference.frame_review_revision
    || (aid.width !== undefined && aid.width !== reference.width) || (aid.height !== undefined && aid.height !== reference.height)) {
    throw new Error("The reference frame changed. Reload this observation.");
  }
  if (reference.planet_name !== undefined && aid.planet_name !== reference.planet_name) {
    throw new Error("The planet changed. Retry the catalog lookup.");
  }
}

export function solvedTargetPixel(solution: PlateSolution | null, reference: {
  reference_file: string; frame_review_revision: string; width: number; height: number;
}, planetName: string): [number, number] | null {
  if (!solution || solution.solver === "header" || solution.state !== "succeeded" || solution.planet_name !== planetName
    || solution.reference_file !== reference.reference_file || solution.frame_review_revision !== reference.frame_review_revision
    || solution.width !== reference.width || solution.height !== reference.height) return null;
  const targets = solution.markers?.filter(marker => marker.kind === "catalog-target") ?? [];
  if (targets.length !== 1) return null;
  const [x, y] = targets[0].pixel;
  if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || y < 0 || x >= reference.width || y >= reference.height) return null;
  const pixel: [number, number] = [Math.round(x), Math.round(y)];
  return pixel[0] < reference.width && pixel[1] < reference.height ? pixel : null;
}


export function plateSolutionMessage(solution: PlateSolution, calibrated: boolean, visibleGuides: number) {
  if (solution.solver === "header") return solution.message;
  if (solution.state !== "succeeded") return solution.message;
  const name = solution.solver === "astap" ? "ASTAP" : solution.solver === "local-astrometry.net" ? "Local Astrometry.net" : solution.solver === "astrometry.net" ? "Astrometry.net" : "The solver";
  const engine = solution.execution_location === "server" ? `${name} on the server` : name;
  if (Boolean(solution.calibrated) !== calibrated) return `${engine} solved the ${solution.calibrated ? "calibrated" : "raw"} image. Switch to that preview to see its guides, or solve the displayed image.`;
  if (solution.catalog_state === "pending") return solution.markers?.some(marker => marker.kind === "catalog-target")
    ? `${engine} solved this frame. Target located; loading comparison stars…`
    : `${engine} solved this frame. Loading catalog positions…${visibleGuides ? ` ${visibleGuides} saved guides shown.` : ""}`;
  if (solution.catalog_state === "unavailable" && solution.markers?.some(marker => marker.kind === "catalog-target")) {
    return `${engine} solved this frame. Target located; comparison catalogs are unavailable. ${solution.catalog_retry_at ? "Retrying comparison lookup automatically." : "Use Retry catalog lookup; the verified target remains available."}`;
  }
  if (solution.catalog_state === "unavailable" || !solution.markers?.length && !solution.chart_projection_version) return `${engine} solved this frame; catalog positions are unavailable. ${solution.catalog_retry_at ? "Retrying the catalog lookup automatically." : "Use Retry catalog lookup; no new plate solve is needed."}`;
  const targets = solution.markers?.filter(marker => marker.kind === "catalog-target").length ?? 0;
  const comparisons = solution.markers?.filter(marker => marker.kind === "catalog-comparison").length ?? 0;
  if (!targets && !comparisons) return `${engine} solved this frame, but no catalog positions fall inside it. Check the selected planet and frame.`;
  return `${engine} solved this frame. ${visibleGuides} catalog guide${visibleGuides === 1 ? "" : "s"} shown (${targets} target, ${comparisons} comparison positions mapped).${visibleGuides < targets + comparisons ? " Some catalog guides are represented by selected or suggested stars." : ""}${solution.catalog_state === "partial" ? ` AAVSO comparison lookup is unavailable. ${solution.catalog_retry_at ? "Retrying automatically." : "Use Retry catalog lookup."}` : ""}${!targets ? " The selected target is outside this image or its coordinates are unavailable." : ""}`;
}
