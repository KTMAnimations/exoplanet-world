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
};

export type TargetCheckNotice = {
  identity: string;
  state: TargetCheckResult["state"] | "checking" | "error";
  message: string;
};

export function targetCheckIdentity(jobId: string, reference: string, revision: string, target: Pixel | null) {
  return JSON.stringify([jobId, reference, revision, target]);
}
