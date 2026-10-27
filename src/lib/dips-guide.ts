import type { HuntDetail, HuntFigures } from "./hunt.ts";

/** Each Dips decision, what it looks like in every review panel, and real examples of it.
 * The examples are dip details saved by scripts/build-dips-guide.py; see docs/hunt.md. */

export const DIPS_PANELS = ["Dip", "Folded", "PDCSAP · SAP", "Sector"] as const;

export type DipsCase = {
  id: "transit" | "eclipse" | "variability" | "systematics"; name: string; decision: string;
  /** What this case looks like in each of DIPS_PANELS. */
  panels: [string, string, string, string];
};

export const dipsCases: DipsCase[] = [
  { id: "transit", name: "Transit", decision: "Keep",
    panels: ["Flat on both sides, with steep edges", "The repeats line up at one depth", "The same dip in both", "A short dip on a steady stretch"] },
  { id: "eclipse", name: "Eclipsing binary", decision: "Dismiss: Eclipse",
    panels: ["V-shaped, without a flat bottom", "A sharp V", "The same dip in both", "Dips at regular intervals"] },
  { id: "variability", name: "Variability", decision: "Dismiss: Variability",
    panels: ["The bottom of a wider dimming", "The repeats do not line up", "Both rise and fall by more than the dip", "Waves larger than the dip"] },
  { id: "systematics", name: "Systematics", decision: "Dismiss: Systematics",
    panels: ["A ramp or a step beside a gap", "Usually none", "They disagree, or show no dip", "At a gap, an edge or a jump"] },
];

/** Evenly spaced points: each flux column is (flux - 1) in units of 10 ppm, null in gaps. */
export type GuideSeries = { start: number; step: number; flux: (number | null)[][] };

export type DipsExample = {
  id: string; name: string; note: string;
  detail: Pick<HuntDetail, "mid_btjd" | "sector" | "duration_hours" | "depth_ppm" | "sap_ratio" | "flags"> & {
    cutout: { dip: GuideSeries; raw: GuideSeries; sector: GuideSeries };
    groups: { fold: GuideSeries; best_period_days: number; members: number[]; duration_hours: number }[];
  };
};

export type DipsExamples = { version: 1; cases: Record<DipsCase["id"], DipsExample[]> };

export const DIPS_EXAMPLES_URL = "/guides/dips-examples.json?v=1";

/** [time, flux, …] rows, as the review panels take them. */
function points(series: GuideSeries) {
  return series.flux[0].flatMap((_, index) => series.flux.some(column => column[index] == null) ? []
    : [[series.start + index * series.step, ...series.flux.map(column => 1 + column[index]! / 1e5)]]);
}

export function guideFigures(detail: DipsExample["detail"]): HuntFigures & Pick<HuntDetail, "flags"> {
  return {
    ...detail,
    cutout: { dip: points(detail.cutout.dip) as [number, number][], raw: points(detail.cutout.raw) as [number, number, number][], sector: points(detail.cutout.sector) as [number, number][] },
    groups: detail.groups.map(group => ({ ...group, fold: points(group.fold) as [number, number][] })),
  };
}
