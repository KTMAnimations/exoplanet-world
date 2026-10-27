import type { ReviewCurve } from "./review-curve.ts";

/** Each Second look decision, what it looks like in every review panel, and real examples of it.
 * The examples are review curves saved by scripts/build-second-look-guide.py; see docs/second-look.md. */

export const GUIDE_PANELS = ["Transit", "Odd · Even", "Phase 0.5", "Sectors", "Each transit"] as const;

export type GuideCase = {
  id: "planet" | "binary" | "variability" | "systematics" | "nearby"; name: string; decision: string;
  /** What this case looks like in each of GUIDE_PANELS. */
  panels: [string, string, string, string, string]; note?: string;
};

export const guideCases: GuideCase[] = [
  { id: "planet", name: "Planet-like", decision: "Investigate",
    panels: ["A box or U-shaped dip, flat before and after", "Both dip to the same depth", "Flat", "A dip at every tick", "All on the green line"] },
  { id: "binary", name: "Eclipsing binary", decision: "Dismiss: Eclipsing binary",
    panels: ["Often V-shaped or deeper than 3%", "Different depths", "A second, often shallower dip", "A deep dip at every tick", "On the line, or alternating deep and shallow"] },
  { id: "variability", name: "Variability", decision: "Dismiss: Variability",
    panels: ["A wave: the whole panel curves", "Both follow the wave", "The wave upside down", "The star rises and falls by more than the dip", "Scattered, or all off the line"] },
  { id: "systematics", name: "Systematics", decision: "Dismiss: Systematics",
    panels: ["A ramp, a step or no clear dip", "One line flat: some transits have no dip", "Flat or noisy", "Dips at gaps, edges or jumps, not at every tick", "One or two deep, the rest flat"] },
  { id: "nearby", name: "Nearby source", decision: "Dismiss: Nearby source",
    panels: ["Like a planet, or a shallow binary", "Usually match", "Usually flat", "A dip at every tick", "Usually on the line"],
    note: "Usually a neighbouring star's eclipsing binary, diluted so its dip looks shallow. Only a Centroid offset or TOI nearby tag shows it; with either, choose Nearby source over Eclipsing binary." },
];

export type GuideExample = {
  id: string; name: string; note: string; tags: string[];
  curve: Pick<ReviewCurve, "measured" | "events" | "odd" | "even" | "secondary" | "timeline"> & {
    ephemeris: { period_days: number; duration_hours: number }; transit: { bins: ReviewCurve["transit"]["bins"] };
  };
};

/** rules: the worker's labels for the examples' tags, so every screen shows the same flags. */
export type GuideExamples = { version: 1; rules: Record<string, { kind: string; label: string; description: string }>; cases: Record<GuideCase["id"], GuideExample[]> };

export const GUIDE_EXAMPLES_URL = "/guides/second-look-examples.json?v=5";
