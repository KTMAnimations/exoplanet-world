// Fit-parameter SNR, matching EXOTIC/TransitLab's Rp/R* convention.
// FinalParams values are rounded; this is not a transit-detection significance.
export const FIT_SNR_DESCRIPTION = "Absolute fitted radius ratio (Rp/R*) divided by its uncertainty. Approximate from rounded EXOTIC results; not a detection significance.";

export function fitSnr(quality: { radiusRatio?: number | null; radiusRatioUncertainty?: number | null } | null | undefined) {
  const value = quality?.radiusRatio, uncertainty = quality?.radiusRatioUncertainty;
  if (typeof value !== "number" || !Number.isFinite(value) || typeof uncertainty !== "number"
    || !Number.isFinite(uncertainty) || uncertainty <= 0) return null;
  const result = Math.abs(value) / uncertainty;
  return Number.isFinite(result) ? result : null;
}

export function fitSnrFromParams(text: string) {
  try {
    const value: unknown = JSON.parse(text)?.["FINAL PLANETARY PARAMETERS"]?.["Ratio of Planet to Stellar Radius (Rp/R*)"];
    if (typeof value !== "string") return null;
    const number = "([-+]?(?:\\d+(?:\\.\\d*)?|\\.\\d+)(?:[eE][-+]?\\d+)?)";
    const match = value.trim().match(new RegExp(`^${number}\\s*(?:\\+/-|±)\\s*${number}$`));
    return match ? fitSnr({ radiusRatio: Number(match[1]), radiusRatioUncertainty: Number(match[2]) }) : null;
  } catch { return null; }
}
