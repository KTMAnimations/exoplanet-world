import type { Artifact } from "./jobs";

/** One identity for a planet however its name is spaced or hyphenated. Gallery search and planet pages share it. */
export function planetKey(name: string) {
  return name.normalize("NFKC").trim().toLowerCase().replace(/[\u2010-\u2015]/g, "-")
    .replace(/([jb]\d{4,}(?:\.\d+)?)-(?=\d)/g, "$1−").replace(/^(bd|cd|cpd)\s*-\s*(?=\d)/, "$1−").replace(/[\s_\-]/g, "");
}

export function matchesGallerySearch(contribution: Pick<PublicContribution,"target"|"observerCode"|"secondaryObserverCode"> & { dataSource?: PublicContribution["dataSource"] }, search:string, verifiedAliases: string[] = []) {
  const normalized=(value:string)=>value.normalize("NFKC").toLowerCase().replace(/[^a-z0-9]/g,"");
  if (verifiedAliases.some(alias => planetKey(alias) === planetKey(contribution.target))) return true;
  const values=[contribution.target,contribution.observerCode,contribution.secondaryObserverCode ?? "",contribution.dataSource ?? ""].map(normalized);
  return search.trim().split(/\s+/).map(normalized).filter(Boolean).every(term=>values.some(value=>value.includes(term)));
}

export type PublicOutput = {
  name: string;
  path: string;
  url: string;
  size: number;
};

export type PublicGraph = {
  key: "lightcurve" | "field" | "corner" | "quality";
  label: string;
  url: string | null;
  source: "exotic" | "aavso";
};

export type PublicContribution = {
  id: string;
  target: string;
  telescope: string | null;
  observedAt: string | null;
  frameCount: number | null;
  pointCount: number | null;
  fitSnr: number | null;
  residualScatterPercent: number | null;
  observerCode: string;
  secondaryObserverCode: string | null;
  dataSource: "LCO" | "MOBS" | "LT" | "ESO" | "NOIRLab" | null;
  submittedAt: string | null;
  receiptUrl: string;
  sourceUrl: string | null;
  plotUrl: string | null;
  recordLabel: string;
  directRecord: boolean;
  source: "exoplanet-world" | "imported";
  graphs: PublicGraph[];
  outputs: PublicOutput[];
};

export type GalleryCard = Pick<PublicContribution, "id" | "target" | "observedAt" | "submittedAt" | "fitSnr"
  | "residualScatterPercent" | "observerCode" | "secondaryObserverCode" | "dataSource" | "receiptUrl" | "graphs"> & { hasDownload: boolean };

export function galleryCard(item: PublicContribution): GalleryCard {
  const {id, target, observedAt, submittedAt, fitSnr, residualScatterPercent, observerCode,
    secondaryObserverCode, dataSource, receiptUrl, graphs} = item;
  return {id, target, observedAt, submittedAt, fitSnr, residualScatterPercent, observerCode,
    secondaryObserverCode, dataSource, receiptUrl, graphs, hasDownload:item.outputs.length > 0};
}

type PlanetCard = Pick<GalleryCard, "target" | "observedAt" | "submittedAt" | "fitSnr" | "observerCode">;
export type GalleryPlanet<T extends PlanetCard = GalleryCard> = {
  key: string; slug: string; name: string; cards: T[]; observers: number;
  firstObserved: string | null; lastObserved: string | null; bestSnr: number | null;
};

// "+" is spelled out so a northern and a southern designation never share a slug.
const planetSlugText = (name: string) => name.normalize("NFKC").toLowerCase().replace(/\+/g, " plus ").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
const planetSlugKey = (slug: string) => planetKey(slug.toLowerCase().replace(/-plus-/g, "+"));
const shortHash = (value: string) => {
  let hash = 0x811c9dc5;
  for (const char of value) hash = Math.imul(hash ^ char.codePointAt(0)!, 0x01000193) >>> 0;
  return hash.toString(36).padStart(7, "0");
};

/** Planets with their light curves newest first, ordered by number of light curves, then name. */
export function galleryPlanets<T extends PlanetCard>(cards: T[]): GalleryPlanet<T>[] {
  const groups = new Map<string, T[]>();
  for (const card of cards) {
    const key = planetKey(card.target);
    if (key) groups.set(key, [...(groups.get(key) ?? []), card]);
  }
  const time = (card: T) => Date.parse(card.observedAt ?? "") || Date.parse(card.submittedAt ?? "") || 0;
  const planets = [...groups].map(([key, items]): GalleryPlanet<T> => {
    const sorted = [...items].sort((left, right) => time(right) - time(left));
    // The most used spelling names the planet; the newest light curve settles a tie.
    const spellings = new Map<string, number>();
    for (const card of sorted) {
      const spelling = card.target.normalize("NFKC").trim().replace(/\s+/g, " ");
      spellings.set(spelling, (spellings.get(spelling) ?? 0) + 1);
    }
    const name = [...spellings].sort((left, right) => right[1] - left[1])[0][0];
    const dates = sorted.flatMap(card => /^\d{4}-\d{2}-\d{2}/.test(card.observedAt ?? "") ? [card.observedAt!.slice(0, 10)] : []).sort();
    const snrs = sorted.flatMap(card => typeof card.fitSnr === "number" && Number.isFinite(card.fitSnr) ? [card.fitSnr] : []);
    return { key, name, slug: planetSlugText(name), cards: sorted, observers: new Set(sorted.map(card => card.observerCode)).size,
      firstObserved: dates[0] ?? null, lastObserved: dates.at(-1) ?? null, bestSnr: snrs.length ? Math.max(...snrs) : null };
  });
  // Two planets can reduce to one slug only when punctuation other than spaces and
  // hyphens tells them apart. The planet the slug reads back to keeps it.
  const uses = new Map<string, number>();
  for (const planet of planets) uses.set(planet.slug, (uses.get(planet.slug) ?? 0) + 1);
  for (const planet of planets) {
    if (!planet.slug || uses.get(planet.slug)! > 1 && planetSlugKey(planet.slug) !== planet.key) planet.slug = `${planet.slug || "planet"}-${shortHash(planet.key)}`;
  }
  return planets.sort((left, right) => right.cards.length - left.cards.length || left.name.localeCompare(right.name, "en", { numeric: true }));
}

/** The planet a slug names. Other spellings of its slug ("wasp-12b", "WASP-12-b") find it too. */
export function planetBySlug<T extends PlanetCard>(planets: GalleryPlanet<T>[], slug: string) {
  const key = planetSlugKey(slug);
  return planets.find(planet => planet.slug === slug) ?? (key ? planets.find(planet => planet.key === key) : undefined);
}

/** "5 light curves from 3 observers, observed 2017-02-25 to 2026-07-22". Naming the planet gives the page description's wording. */
export function planetSummary(planet: Pick<GalleryPlanet<PlanetCard>, "cards" | "observers" | "firstObserved" | "lastObserved">, of?: string) {
  const count = planet.cards.length, dates = !planet.firstObserved ? "" : planet.firstObserved === planet.lastObserved
    ? `, observed ${planet.firstObserved}` : `, observed ${planet.firstObserved} to ${planet.lastObserved}`;
  return `${count} ${of ? "verified transit " : ""}light curve${count === 1 ? "" : "s"}${of ? ` of ${of}` : ""} from ${planet.observers} observer${planet.observers === 1 ? "" : "s"}${dates}`;
}

export function sortGalleryContributions(contributions: PublicContribution[]) {
  const submittedTime = (value: string | null) => Date.parse(value ?? "") || 0;
  return [...contributions].sort((left, right) => submittedTime(right.submittedAt) - submittedTime(left.submittedAt));
}

// Provenance is separate from the observer credits in the submitted report.
export function observationSource(sourceName?: string | null, telescope?: string | null, secondary?: string | null): PublicContribution["dataSource"] {
  if (/^LCO-/i.test(sourceName ?? "") || /^(?:LCO\b|Las Cumbres\b)/i.test(telescope ?? "")) return "LCO";
  if (/^Liverpool-/i.test(sourceName ?? "") || /^Liverpool Telescope\b/i.test(telescope ?? "")) return "LT";
  if (/^MicroObservatory-/i.test(sourceName ?? "") || /^MicroObservatory\b/i.test(telescope ?? "") || secondary?.split(/[, ]+/).includes("MOBS")) return "MOBS";
  if (/^ESO-/i.test(sourceName ?? "") || /^ESO\b/i.test(telescope ?? "")) return "ESO";
  if (/^NOIRLab-/i.test(sourceName ?? "") || /^NOIRLab\b/i.test(telescope ?? "")) return "NOIRLab";
  return null;
}

export function observerAttribution(contribution: Pick<PublicContribution, "observerCode" | "secondaryObserverCode" | "dataSource">) {
  const credits = [contribution.observerCode, ...(contribution.secondaryObserverCode?.split(/[, ]+/).filter(Boolean) ?? [])];
  if (contribution.dataSource && !credits.includes(contribution.dataSource)) credits.push(contribution.dataSource);
  return [...new Set(credits)].join(" · ");
}

export function aavsoRecordId(value: string | undefined) {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (url.protocol !== "https:" || !["apps.aavso.org", "app.aavso.org"].includes(url.hostname)
      || url.port || url.username || url.password) return null;
    return url.pathname.match(/^\/exosite\/(?:g|d)\/([1-9]\d*)\/?$/)?.[1] ?? null;
  } catch {
    return null;
  }
}

// Publish scientific outputs, never uploaded FITS, configuration, credentials or logs.
export function isPublicOutput(artifact: Artifact) {
  const parts = artifact.path.split("/");
  if (parts[0] !== "output" || parts.some((part) => !part || part === "." || part === "..")
    || artifact.path.includes("\\") || parts.at(-1) !== artifact.name) return false;
  const name = artifact.name;
  if (/\.(?:png|jpe?g|pdf|eps|csv)$/i.test(name)) return true;
  if (/^FinalParams_.*\.json$/i.test(name)) return true;
  return /^(?:AAVSO_|AID_AAVSO_|NormalizedFlux_|PSFdata).*\.txt$/i.test(name);
}

export function publicOutputs(id: string, artifacts: Artifact[]): PublicOutput[] {
  return artifacts.filter(isPublicOutput).map((artifact) => ({
    name: artifact.name,
    path: artifact.path,
    url: `/api/gallery/${encodeURIComponent(id)}/artifacts/${artifact.path.split("/").map(encodeURIComponent).join("/")}`,
    size: artifact.size,
  }));
}

export function primaryReport(artifacts: Artifact[]) {
  return artifacts.filter((artifact) => artifact.kind === "report" && isPublicOutput(artifact)
    && !/\/comp\d+\/|\/variables\//i.test(artifact.path)).sort((left, right) => {
    const rank = (artifact: Artifact) => artifact.path.startsWith("output/AAVSO_Files/") ? 0 : artifact.path.startsWith("output/Diagnostics/") ? 2 : 1;
    return rank(left) - rank(right) || left.path.localeCompare(right.path);
  })[0] ?? null;
}

export function publicGraphs(outputs: PublicOutput[], archivedCurveUrl?: string): PublicGraph[] {
  const definitions: [PublicGraph["key"], string, RegExp][] = [
    ["lightcurve", "Light curve", /^FinalLightCurve_(?!.*HighRes).*\.png$/i],
    ["field", "Field of view", /^FOV_.*(?:Squared|Linear|Sqrt)Stretch.*\.png$/i],
    ["corner", "Corner plot", /^(?:Final)?Triangle_.*(?<!HighRes)\.png$/i],
    ["quality", "Quality", /^KTMF_QC_.*\.png$/i],
  ];
  return definitions.map(([key, label, pattern]) => {
    const candidates = outputs.filter((output) => pattern.test(output.name.replace(/^\d+_/, ""))
      && !/\/comp\d+\/|\/variables\//i.test(output.path));
    candidates.sort((a, b) => {
      const score = (output: PublicOutput) =>
        (output.path.startsWith("output/AAVSO_Files/") ? 0 : output.path.startsWith("output/Diagnostics/") ? 2 : 1)
        // EXOTIC draws the field in several stretches. Show the squared one, then linear, then square-root.
        + (key !== "field" || output.name.includes("SquaredStretch") ? 0 : output.name.includes("LinearStretch") ? 0.1 : 0.2);
      return score(a) - score(b) || a.path.localeCompare(b.path);
    });
    const native = candidates[0];
    return {
      key, label,
      url: native?.url ?? (key === "lightcurve" ? archivedCurveUrl ?? null : null),
      source: !native && key === "lightcurve" && archivedCurveUrl ? "aavso" : "exotic",
    };
  });
}

export function publicReport(report: string) {
  // Public scientific reports expose observer codes, never account/contact data.
  const headers = new Set(["TYPE", "OBSCODE", "SECONDARY_OBSCODES", "EXOPLANET_NAME", "DELIM", "DATE_TYPE", "OBSTYPE", "FILTER", "PRIORS", "RESULTS"]);
  return report.split(/\r?\n/).filter((line) => {
    const key = line.match(/^#([A-Z_]+)=/)?.[1];
    return key ? headers.has(key) : /^\s*\d+(?:\.\d+)?,/.test(line);
  }).join("\n") + "\n";
}

export function reportMetadata(report: string) {
  const header = (key: string) => report.match(new RegExp(`^#${key}=(.*)$`, "m"))?.[1].trim() ?? null;
  const rawCode = header("OBSCODE");
  const rawSecondary = header("SECONDARY_OBSCODES");
  return {
    observerCode: rawCode && /^[A-Z0-9]{1,10}$/i.test(rawCode) ? rawCode.toUpperCase() : null,
    secondaryObserverCode: rawSecondary && /^[A-Z0-9, ]{1,60}$/i.test(rawSecondary) ? rawSecondary.toUpperCase() : null,
    target: header("EXOPLANET_NAME"),
    pointCount: report.split(/\r?\n/).filter((line) => /^\s*\d+(?:\.\d+)?,/.test(line)).length,
  };
}

export function residualScatterFromParams(text: string) {
  try {
    const values = JSON.parse(text)?.["FINAL PLANETARY PARAMETERS"];
    const value: unknown = values?.["Scatter in the residuals of the lightcurve fit is"] ?? values?.["Scatter in the residuals"];
    if (typeof value === "number") return Number.isFinite(value) && value >= 0 ? value : null;
    if (typeof value !== "string") return null;
    const match = value.trim().match(/^([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*%?$/);
    const scatter = match ? Number(match[1]) : NaN;
    return Number.isFinite(scatter) && scatter >= 0 ? scatter : null;
  } catch { return null; }
}
