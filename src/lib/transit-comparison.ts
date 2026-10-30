import type { LimbDarkening, TransitGeometry, TransitPoint } from "./transit-geometry";

export type ParameterKey = "radiusRatio" | "depthPercent" | "inclination" | "scaledAxis" | "period" | "durationHours";
export type TransitParameter = { value: number; plus: number | null; minus: number | null; kind: "fitted" | "fixed" | "derived" | "published"; derivedFrom?: string[] };
export type TransitParameters = Partial<Record<ParameterKey, TransitParameter | null>>;
export type TransitComparison = {
  nasa?: { planetName: string; parameters: TransitParameters; fetchedAt: string; stale: boolean; sourceUrl: string } | null;
  result?: { planetName: string; parameters: TransitParameters; curve?: TransitPoint[] | null; limbDarkening?: LimbDarkening | null } | null;
  nasaError?: string | null;
  radiusRatio?: number | null; scaledAxis?: number | null; inclination?: number | null;
};
export const PARAMETER_ROWS: [ParameterKey, string][] = [
  ["radiusRatio", "Radius ratio (Rp/R*)"], ["depthPercent", "Depth (Rp/R*)² (%)"], ["inclination", "Inclination (°)"],
  ["durationHours", "Duration (hours)"], ["scaledAxis", "Orbital distance (a/R*)"], ["period", "Period (days)"],
];

export function comparisonGeometry(parameters: TransitParameters | null | undefined): Pick<TransitGeometry, "radiusRatio" | "scaledAxis" | "inclination"> | null {
  const radiusRatio = parameters?.radiusRatio?.value, scaledAxis = parameters?.scaledAxis?.value, inclination = parameters?.inclination?.value;
  return typeof radiusRatio === "number" && typeof scaledAxis === "number" && typeof inclination === "number"
    && [radiusRatio, scaledAxis, inclination].every(Number.isFinite) ? { radiusRatio, scaledAxis, inclination } : null;
}

export function formatTransitParameter(parameter: TransitParameter | null | undefined) {
  if (!parameter || !Number.isFinite(parameter.value)) return "—";
  const plus = parameter.plus, minus = parameter.minus;
  const uncertainties = [plus, minus].filter((value): value is number => typeof value === "number" && Number.isFinite(value) && value > 0);
  const decimals = uncertainties.length ? Math.max(0, Math.min(12, 1 - Math.floor(Math.log10(Math.min(...uncertainties))))) : null;
  const rounded = decimals === null ? parameter.value : Number(parameter.value.toFixed(decimals));
  const value = rounded.toLocaleString("en-US", { maximumSignificantDigits: 10, useGrouping: false });
  const error = (number: number) => Number(Math.abs(number).toPrecision(2)).toString().replace("e-", "e−");
  if (plus === null || minus === null || !Number.isFinite(plus) || !Number.isFinite(minus)) return value;
  return Math.abs(plus - minus) < 1e-12 ? `${value} ± ${error(plus)}` : `${value} +${error(plus)} / −${error(minus)}`;
}
