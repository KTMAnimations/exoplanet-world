/** Transit hunt: single dips, pairs and trains found in stitched TESS light curves. */
import { dots, fluxUnit, ticks, type CurveBin, type Frame } from "./review-curve.ts";

export type HuntCampaign = "systems" | "binaries";
export type HuntDecision = { decision: "keep" | "dismiss"; reason: string | null; updated_at: number };
export type HuntDip = {
  catalog_assessment?: { status: "known" | "unmatched" | "incomplete"; reason: string; matches: { source?: string; name?: string; disposition?: string; match_confidence?: string }[] };
  id: string; tic: string; campaign: HuntCampaign; mid_btjd: number; duration_hours: number; depth_ppm: number; snr: number;
  flags: string[]; category: number; grouped: "train" | "pair" | null; tmag: number | null; decision: HuntDecision | null; links: { exofop: string };
  group_id: string | null; members: number; period_days: number | null;
};
export type HuntPeriod = { n: number; period_days: number; transits_seen: number; covered: number; duration_ratio?: number | null; next?: { mid_bjd_tdb: number; mid_utc: string | null }[] };
export type HuntGroup = {
  id: string; kind: "train" | "pair"; fold: [number, number][]; dips: number[]; members: number[]; gap_days: number; depth_ppm: number; duration_hours: number; excluded: number;
  periods: HuntPeriod[]; shortest_checked_days: number; truncated: boolean; best_period_days: number; best_transits: number; known?: string[];
  /** Catalogued period ÷ this period, for a catalogued period this train resolves as an alias. */
  known_ratio?: Record<string, number>;
};
export type HuntMask = {
  name: string; kind: "transit" | "eclipse"; period_days: number | null;
  epochs_btjd?: number[]; half_width_days?: number; estimated?: boolean;
};
export type HuntDetail = HuntDip & {
  depth_error_ppm: number | null; sector: number | null; sap_ratio: number | null;
  cutout: { dip: [number, number][]; raw: [number, number, number][]; sector: [number, number][] } | null;
  star: { tmag: number | null; radius: number | null; logg: number | null; teff: number | null; ra: number | null; dec: number | null } | null;
  sectors: number[]; masked: HuntMask[];
  unmasked?: { name: string; period_days: number | null }[];
  binary: { period_days: number } | null; groups: HuntGroup[];
  overview?: DipOverviewSector[];
  others: { id: string; has_cutout?: boolean; sector?: number | null; mid_btjd: number; duration_hours: number; depth_ppm: number; snr: number; flags: string[]; category: number }[];
};
/** Only members of this reviewed group; unrelated dips remain separate decisions. */
export function dipCloseupChoices(detail: HuntDetail) {
  const members = detail.groups.flatMap(group => group.members);
  return [...(detail.cutout?.dip.length ? [detail] : []), ...detail.others.filter(other => other.has_cutout === true && members.some(mid => Math.abs(mid - other.mid_btjd) < .01))]
    .sort((a, b) => a.mid_btjd - b.mid_btjd);
}

export type DipOverviewSector = { sector: number; points: [number, number][] };
export type DipPosition = { mid_btjd: number; sector?: number | null };

/** Join saved sectors with explicit breaks; retain real times for hover labels. */
export function dipOverviewData(sectors: DipOverviewSector[], masked: HuntMask[] = []) {
  const blocks = sectors.filter(s => s.points.length).map(s => ({ sector: s.sector,
    start: Math.min(...s.points.map(p => p[0])), end: Math.max(...s.points.map(p => p[0])), offset: 0, points: s.points,
  })).sort((a, b) => a.start - b.start);
  const gap = Math.max(.05, blocks.reduce((sum, s) => sum + s.end - s.start, 0) * .035);
  let offset = 0;
  const x: number[] = [], flux: number[] = [], time: number[] = [], sector: number[] = [];
  const ticks: number[] = [], labels: Record<string, string> = {};
  for (const block of blocks) {
    block.offset = offset;
    for (const [t, f] of block.points) { x.push(offset + t - block.start); flux.push((f - 1) * 1e6); time.push(t); sector.push(block.sector); }
    const center = offset + (block.end - block.start) / 2;
    ticks.push(center); labels[String(center)] = `S${block.sector}`;
    offset += Math.max(block.end - block.start, .01) + gap;
  }
  const masks = masked.map((mask, i) => ({ ...mask, color: mask.kind === "eclipse" ? (mask.name.startsWith("Secondary") ? "#b76c94" : "#7965a8")
    : ["#3c85a5", "#459277", "#a48c38"][i % 3], available: !!mask.epochs_btjd?.length && Number.isFinite(mask.half_width_days) && mask.half_width_days! > 0 }));
  const bands: { left: number; right: number; start: number; end: number; name: string; kind: string; timing: string; color: string }[] = [];
  for (const block of blocks) for (const mask of masks) {
    if (!mask.available) continue;
    const half = mask.half_width_days!, period = mask.period_days;
    const add = (start: number, end: number) => {
      const a = Math.max(start, block.start), b = Math.min(end, block.end);
      if (a < b) bands.push({ left: block.offset + a - block.start, right: block.offset + b - block.start, start, end,
        name: mask.name, kind: mask.kind === "eclipse" ? "EB eclipse" : "Known transit", timing: mask.estimated ? "Catalog estimate" : "Search mask", color: mask.color });
    };
    for (const epoch of mask.epochs_btjd!) {
      if (!Number.isFinite(epoch)) continue;
      if (period != null && period > 0 && Number.isFinite(period)) {
        if (2 * half >= period) { add(block.start, block.end); break; }
        const first = Math.ceil((block.start - half - epoch) / period), last = Math.floor((block.end + half - epoch) / period);
        for (let cycle = first; cycle <= last; cycle++) { const mid = epoch + cycle * period; add(mid - half, mid + half); }
      } else { add(epoch - half, epoch + half); }
    }
  }
  return { x, flux, time, sector, ticks, labels, blocks, masks, bands, end: Math.max(.01, offset - gap) };
}
export function dipOverviewPosition(data: ReturnType<typeof dipOverviewData>, dip?: DipPosition | null) {
  if (!dip) return null;
  const block = data.blocks.find(b => (dip.sector == null || b.sector === dip.sector) && dip.mid_btjd >= b.start && dip.mid_btjd <= b.end);
  return block ? block.offset + dip.mid_btjd - block.start : null;
}

/** What a dip's review panels draw. */
export type HuntFigures = Pick<HuntDetail, "cutout" | "duration_hours" | "depth_ppm" | "sap_ratio" | "sector" | "mid_btjd"> & {
  overview?: DipOverviewSector[];
  masked?: HuntMask[];
  groups: (Pick<HuntGroup, "fold" | "best_period_days" | "members" | "duration_hours"> & { depth_ppm?: number })[];
};
export type HuntStatus = {
  campaigns: Record<HuntCampaign, { label: string; targets: number | null; searched: number; dips: number; review: number }>;
  running: { tic: string; campaign: HuntCampaign } | null; reviewed: { keep: number; dismiss: number }; threshold: number; reasons: string[];
};

/** Reviewer-facing words for each vetting flag. */
export const huntFlags: Record<string, string> = {
  "one-sided": "Baseline on one side only", "near-gap": "Near a data gap", "like-noise": "No stronger than this star's brightenings",
  asymmetric: "Asymmetric", noisy: "Scatter inside the dip", step: "Flux step", "not-in-sap": "Absent from SAP flux",
  "eclipse-depth": "Eclipse-deep", "binary-period": "Repeats at the binary period", "eclipse-phase": "At a masked eclipse phase",
  "known-planet": "A known planet's transit", "known-period": "Matches a known planet's period", wide: "Part of a wider dimming",
};
export const huntReasons: Record<string, string> = { systematics: "Systematics", variability: "Variability", eclipse: "Eclipse", other: "Other" };
export const huntKind = (dip: Pick<HuntDip, "category" | "grouped" | "members" | "period_days">) =>
  dip.grouped === "train" ? `${dip.members} dips${dip.period_days ? ` every ${dip.period_days.toFixed(4)} d` : ""}` : dip.grouped === "pair" ? "Two dips" : dip.category >= 3 ? "Flagged dip" : "Single dip";
/** Flagged pairs and trains keep their kind; the flags line says why they rank lower. */

export function dipName(dip: Pick<HuntDip, "tic" | "mid_btjd">) {
  return `TIC ${dip.tic} · BTJD ${dip.mid_btjd.toFixed(3)}`;
}

/** What catalogs call the star and this dip: the star is known by construction (a planet host or a
 * catalogued binary); the dip is uncategorized unless it falls on something catalogued. */
export function dipKnownAs(dip: Pick<HuntDip, "campaign" | "flags" | "catalog_assessment">, detail: Pick<HuntDetail, "masked" | "binary" | "catalog_assessment"> | null) {
  const planets = (detail?.masked ?? []).filter(item => item.kind === "transit").map(item => item.name);
  const star = dip.campaign === "binaries" ? `eclipsing binary${detail?.binary ? ` (${detail.binary.period_days.toFixed(4)} d)` : ""}`
    : planets.length ? `host of ${planets.join(", ")}` : "known planet host";
  const flags = dip.flags;
  const catalog = detail?.catalog_assessment ?? dip.catalog_assessment;
  const names = [...new Set(catalog?.matches.map(match => match.name).filter(Boolean) ?? [])];
  const found = catalog?.status === "known" && names.length ? `previously reported as ${names.join(", ")}`
    : flags.includes("known-planet") ? "a known planet's transit" : flags.includes("known-period") ? "at a known planet's period"
    : flags.includes("eclipse-phase") || flags.includes("binary-period") ? "at the binary's eclipse timing"
    : catalog?.status === "known" ? "previously reported signal" : catalog?.status === "unmatched" ? "no match in checked catalogs" : "catalog checks incomplete";
  return `Star: ${star} · This dip: ${found}`;
}

export function newDiscoveryDip(dip: Pick<HuntDip, "flags" | "catalog_assessment">) {
  return dip.catalog_assessment?.status === "unmatched"
    && !dip.flags.some(flag => ["known-planet", "known-period", "eclipse-phase", "binary-period"].includes(flag));
}

/** A train whose dips outlast any central transit around this star at its period: a sign of an
 * eclipsing binary, a larger star than catalogued, or another period. The period table's "Long". */
export function longDips(detail: Pick<HuntDetail, "groups">) {
  const group = detail.groups.find(item => item.kind === "train");
  const ratio = group?.periods.find(period => Math.abs(period.period_days - group.best_period_days) < 1e-6)?.duration_ratio;
  return ratio != null && ratio > 1.1 ? `Dips last ${ratio.toFixed(1)}× longer than any transit at this period could` : null;
}

/** What was removed before searching: catalogued transits and a binary's eclipses. */
export function maskedText(detail: Pick<HuntDetail, "masked" | "binary" | "unmasked">) {
  const named = (item: { name: string; period_days: number | null }) => `${item.name}${item.period_days ? ` (${item.period_days.toFixed(4)} d)` : ""}`;
  const transits = detail.masked.filter(item => item.kind === "transit").map(named);
  const eclipses = detail.masked.some(item => item.kind === "eclipse") && detail.binary ? [`eclipses (P = ${detail.binary.period_days.toFixed(4)} d)`] : [];
  const parts = [...eclipses, ...transits];
  const loose = (detail.unmasked ?? []).map(named);
  return [parts.length ? `Masked: ${parts.join(", ")}` : "Nothing masked", loose.length ? `timing too uncertain to mask: ${loose.join(", ")}` : null].filter(Boolean).join(" · ");
}

export function bins(points: [number, number][]): CurveBin[] {
  return points.map(([x, y]) => [x, y, 0, 1]);
}

/** A flux range showing the whole dip and most of the scatter. */
export function dipRange(points: [number, number][], depthPpm: number): [number, number] {
  const values = points.map(point => point[1]).sort((a, b) => a - b);
  const at = (q: number) => values[Math.min(values.length - 1, Math.floor(q * values.length))] ?? 1;
  const depth = Math.max(depthPpm / 1e6, 100e-6);
  return [Math.min(1 - depth * 1.5, at(.01)), Math.max(1 + depth * .6, at(.99))];
}

/** One sector at two-hour bins with the dip marked below the data. */
export function sectorPlot(points: [number, number][], mid: number, frame: Frame) {
  const xs = points.map(point => point[0]), ys = points.map(point => point[1]).sort((a, b) => a - b);
  const start = Math.min(...xs, mid), end = Math.max(...xs, mid);
  const at = (q: number) => ys[Math.min(ys.length - 1, Math.floor(q * ys.length))] ?? 1;
  const low = at(.005), high = at(.995), pad = Math.max((high - low) * .1, 50e-6);
  const range: [number, number] = [low - pad, high + pad];
  const x = (time: number) => frame.left + (end > start ? (time - start) / (end - start) : .5) * (frame.width - frame.left - frame.right);
  const y = (flux: number) => frame.top + (range[1] - flux) / (range[1] - range[0]) * (frame.height - frame.top - frame.bottom);
  const unit = fluxUnit(range[1] - range[0]);
  return {
    points: dots(points.filter(([, flux]) => flux >= range[0] && flux <= range[1]).map(([time, flux]) => [x(time), y(flux)]), 1.8),
    mark: `M${x(mid).toFixed(1)},${frame.height - frame.bottom + 3}v8`,
    xTicks: ticks(start, end, 5).map(value => ({ position: x(value), label: value.toFixed(0) })),
    yTicks: ticks((range[0] - 1) * unit.scale, (range[1] - 1) * unit.scale, 3).map(value => ({ position: y(1 + value / unit.scale), label: value === 0 ? "0" : value.toLocaleString("en-US", { maximumFractionDigits: unit.digits }) })),
    unit: unit.label,
  };
}
