export type SecondLookRule = { id: string; kind: "hide" | "flag" | "rescue"; label: string; description: string };
export type SecondLookDecision = { decision: "investigate" | "dismiss"; reason: string | null; notes: string; investigation_id: string | null; updated_at: number };
export type SecondLookSignal = {
  id: string; run: string; tceid: string; tic: string; planet: number; period_days: number | null; epoch_btjd: number | null;
  duration_hours: number | null; depth_ppm: number | null; mes: number | null; transits: number; radius_earth: number | null;
  status: "rejected" | "toi"; category: 0 | 1 | 2 | 3; hidden: boolean; tags: string[]; links: { exofop: string; simbad?: string };
  decision: SecondLookDecision | null; statistics?: Record<string, string | null>;
  host?: { name: string; period_days: number | null; disposition: string }[];
  context?: {
    position?: [number, number] | null; neighbor?: { name: string; tic: string; disposition: string; confirmed: boolean; separation_arcsec: number };
    ctoi?: { name: string; disposition: string | null }; simbad?: { name: string; type: string };
  };
};
type Validation = { planets: number; planets_hidden: number; false_positives: number; false_positives_hidden: number; planet_categories: number[] };
export type SecondLookStatus = {
  state: "empty" | "loading" | "ready" | "failed"; message?: string; loaded_at?: number; triage_version?: string;
  sources?: { run: string; url: string; sha256: string; bytes: number }[];
  counts?: { tces: number; toi_matched: number; planet_matched?: number; rejected: number; hidden: number; categories: number[]; tags: Record<string, number> };
  validation?: Record<string, Validation>; rules: SecondLookRule[]; dismiss_reasons: string[]; reviewed: { investigate: number; dismiss: number };
};

export const secondLookReasons: Record<string, string> = {
  "eclipsing-binary": "Eclipsing binary", "nearby-source": "Nearby source", systematics: "Systematics",
  "stellar-variability": "Variability", other: "Other",
};

/** Known planets and false positives removed by hiding, summed over both validation halves. */
export function secondLookValidation(status: Pick<SecondLookStatus, "validation">) {
  const parts = Object.values(status.validation ?? {});
  const sum = (key: keyof Validation) => parts.reduce((total, part) => total + (part[key] as number), 0);
  const planets = sum("planets"), falsePositives = sum("false_positives");
  if (!planets || !falsePositives) return null;
  const clean = parts.reduce((total, part) => total + part.planet_categories[0], 0);
  return { planets, planetsHidden: sum("planets_hidden"), falsePositives, falsePositivesHidden: sum("false_positives_hidden"), planetsClean: clean };
}

export function secondLookDepth(ppm: number | null) {
  if (ppm == null) return "—";
  return ppm >= 10_000 ? `${(ppm / 10_000).toFixed(2)}%` : `${Math.round(ppm).toLocaleString()} ppm`;
}

/** What argues against a planet: SPOC's flags with what tripped them, and this curve's own
 * odd/even and phase-0.5 tests above the survey's 3σ (red-noise scaled). */
export function secondLookFlags(tags: string[], rules: Map<string, { kind: string; label: string; description?: string }>,
  measured: { odd_even_sigma: number | null; secondary_sigma: number | null } | null, detail: Record<string, string | null> = {}) {
  const flags: string[] = [];
  if (measured?.secondary_sigma != null && measured.secondary_sigma > 3) flags.push(`Dip at phase 0.5 (${Math.round(measured.secondary_sigma)}σ)`);
  if (measured?.odd_even_sigma != null && measured.odd_even_sigma > 3) flags.push(`Odd and even depths differ (${Math.round(measured.odd_even_sigma)}σ)`);
  for (const tag of tags) {
    const rule = rules.get(tag);
    if (!rule || !secondLookFlag(tag, rule)) continue;
    const reason = detail[tag] ?? rule.description?.split(";")[0].replace(/\.$/, "").replace(/^[A-Z](?=[a-z])/, letter => letter.toLowerCase());
    flags.push(reason ? `${rule.label}: ${reason}` : rule.label);
  }
  return flags;
}

/** Community candidates and rescue tags are context, not evidence against a planet. */
export const secondLookFlag = (tag: string, rule?: { kind: string }) => !!rule && rule.kind !== "rescue" && tag !== "ctoi";
