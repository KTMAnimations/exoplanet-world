import { missingDip, type CatalogVariable, type ReviewCurve } from "./review-curve.ts";

export const secondLookReasons: Record<string, string> = {
  "eclipsing-binary": "Eclipsing binary", "nearby-source": "Nearby source", systematics: "Systematics",
  "stellar-variability": "Variability", other: "Other",
};

export function secondLookDepth(ppm: number | null) {
  if (ppm == null) return "—";
  return ppm >= 10_000 ? `${(ppm / 10_000).toFixed(2)}%` : `${Math.round(ppm).toLocaleString()} ppm`;
}

/** What argues against a planet: this curve's own checks, then SPOC's flags with what tripped them.
 * Significances use the survey's 3σ, scaled by the curve's red noise β. */
export function secondLookFlags(tags: string[], rules: Map<string, { kind: string; label: string; description?: string }>,
  curve: Pick<ReviewCurve, "measured" | "events" | "variables"> | null, detail: Record<string, string | null> = {}) {
  const flags: string[] = [];
  const m = curve?.measured;
  if (m && !(m.snr != null && m.snr >= 3)) flags.push(m.transits ? "No clear dip in this light curve" : "No measurable transits in this light curve");
  else if (m) {
    // A transit lacks the dip when it is consistent with none and well below the folded depth.
    // With many transits, a few such outliers are expected, so a quarter must be missing.
    const beta = Math.max(1, m.red_noise ?? 1), fold = m.depth_ppm ?? 0, events = curve.events ?? [];
    const missing = events.filter(event => missingDip(event, fold, beta)).length;
    if (missing && missing >= (events.length <= 8 ? 1 : events.length / 4)) flags.push(`No dip at ${missing} of ${events.length} transits`);
    else if (m.odd_even_sigma != null && m.odd_even_sigma > 3) flags.push(`Odd and even depths differ (${Math.round(m.odd_even_sigma)}σ)`);
  }
  if (m?.secondary_sigma != null && m.secondary_sigma > 3) flags.push(`Dip at phase 0.5 (${Math.round(m.secondary_sigma)}σ)`);
  if (m?.secondary_sigma != null && m.secondary_sigma < -3) flags.push(`Brighter at phase 0.5 (${Math.round(-m.secondary_sigma)}σ)`);
  // A catalogued binary at this period or a simple multiple: on the star itself, or a nearby source.
  for (const item of curve?.variables?.variables.filter(item => item.binary && item.period_ratio != null).slice(0, 2) ?? []) {
    const where = item.separation_arcsec <= 5 ? "Catalogued binary" : `Catalogued binary ${Math.round(item.separation_arcsec)}″ away`;
    flags.push(`${where} at ${periodRatio(item.period_ratio!)}: ${item.name}`);
  }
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

const periodRatio = (ratio: number) => ratio === 1 ? "this period" : ratio > 1 ? `${Math.round(ratio)}× this period` : `1/${Math.round(1 / ratio)} of this period`;

/** Plain words for the catalogues' variability codes (VSX, ASAS-SN, ZTF; Gaia's are all eclipsing binaries). */
export function variableKind(item: Pick<CatalogVariable, "catalog" | "type">) {
  const type = item.type.toUpperCase();
  if (item.catalog === "Gaia DR3" || /^E(?!LL|P)/.test(type)) return "eclipsing binary";
  if (type.startsWith("ELL")) return "ellipsoidal binary";
  if (type.startsWith("EP")) return "exoplanet transit";
  if (/^(ROT|BY|RS)/.test(type)) return "spotted, rotating star";
  if (type.startsWith("RR")) return "RR Lyrae pulsator";
  if (/^(DSCT|HADS|GDOR|SXPHE)/.test(type)) return "pulsating star";
  if (/^(DCEP|CEP|CW)/.test(type)) return "Cepheid";
  if (/^(M|SR|L)($|[^A-Z])/.test(type) || type.startsWith("MIRA")) return "long-period variable";
  return type ? `${item.type} variable` : "variable";
}

/** "V690 Pup (VSX: eclipsing binary, 2.4496 d)", with the distance when it is not the star itself. */
export const variableText = (item: CatalogVariable) =>
  `${item.name} (${item.catalog}: ${variableKind(item)}${item.period_days != null ? `, ${item.period_days.toFixed(4)} d` : ""}${item.separation_arcsec > 5 ? `, ${Math.round(item.separation_arcsec)}″ away` : ""})`;
