import type { Pixel } from "./reduction-selection";

export type TargetCheckResult = {
  state: "clear" | "blocked" | "not_applicable";
  scope: "reference";
  reference_file: string;
  revision: string;
  target: Pixel;
  message?: string;
};
export type TargetCheckState = { identity: string; result?: TargetCheckResult; error?: string };

export function targetCheckIdentity(jobId: string, reference: string, revision: string, target: Pixel | null) {
  return JSON.stringify([jobId, reference, revision, target]);
}

export function targetCheckBlock(state: TargetCheckState | null, identity: string): string | null {
  if (state?.identity !== identity) return "Checking target pixels in the reference frame…";
  if (state.error) return state.error;
  if (!state.result) return "Checking target pixels in the reference frame…";
  return state.result.state === "blocked" ? state.result.message ?? "Choose a reference frame with a valid, unsaturated target." : null;
}
