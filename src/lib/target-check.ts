import type { Pixel } from "./reduction-selection";

export type TargetCheckResult = {
  state: "clear" | "warning" | "not_applicable";
  scope: "reference";
  blocking: false;
  reference_file: string;
  revision: string;
  target: Pixel;
  reason?: "saturated" | "masked" | "nonfinite" | "fit";
  message?: string;
  measurement?: { method: "EXOTIC fit_centroid"; available: boolean; runtime: "wasm"; parameters: (number | null)[] };
  /** LCO's mask at the target in frames sampled across the observation. */
  frames?: TargetFrameFlag[];
};
export type TargetFrameFlag = { file: string; saturated: boolean; masked: boolean };

export type TargetCheckNotice = {
  identity: string;
  state: TargetCheckResult["state"] | "checking" | "error";
  message: string;
  /** For the night-wide warning: how many of the sampled frames LCO's masks leave the target unmeasurable in. */
  unmeasurable?: { flagged: number; sampled: number; saturated: boolean };
};

export function targetCheckIdentity(jobId: string, reference: string, revision: string, target: Pixel | null) {
  return JSON.stringify([jobId, reference, revision, target]);
}

export function targetFrameFlags(value: unknown): TargetFrameFlag[] {
  return Array.isArray(value) ? value.filter((frame): frame is TargetFrameFlag => !!frame && typeof frame.file === "string"
    && typeof frame.saturated === "boolean" && typeof frame.masked === "boolean").slice(0, 64) : [];
}

/** The reference-frame answer, replaced by a warning when LCO's masks make the target unmeasurable in at least
 * half of the retained frames sampled across the night. EXOTIC needs every pixel of the target's core. */
export function nightTargetNotice(answer: { identity: string; state: TargetCheckResult["state"]; message: string; frames: TargetFrameFlag[] }, excluded: string[]): TargetCheckNotice {
  const { identity, state, message } = answer;
  const kept = answer.frames.filter(frame => !excluded.includes(frame.file));
  const flagged = kept.filter(frame => frame.saturated || frame.masked).length, saturated = kept.filter(frame => frame.saturated).length;
  if (state === "not_applicable" || kept.length < 4 || flagged * 2 < kept.length) return { identity, state, message };
  return { identity, state: "warning", message: `${saturated * 2 >= flagged ? "LCO flags the target as saturated" : "LCO flags invalid pixels at the target"} in ${flagged} of ${kept.length} frames sampled across the night. EXOTIC cannot measure the target in those frames, so the light curve will have few points.`,
    unmeasurable: { flagged, sampled: kept.length, saturated: saturated * 2 >= flagged } };
}

/** The bad-data reason when the target is unmeasurable in at least three quarters of the frames sampled across the
 *  night: EXOTIC would spend the whole run measuring nothing. */
export function unmeasurableTarget(notice: TargetCheckNotice | null): string | null {
  const share = notice?.unmeasurable;
  if (!share || share.flagged * 4 < share.sampled * 3) return null;
  return share.saturated ? "Target saturated" : "Target not measurable";
}
