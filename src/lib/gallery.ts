import type { Artifact } from "./jobs";

export function matchesGallerySearch(contribution: Pick<PublicContribution,"target"|"observerCode"|"secondaryObserverCode"> & { dataSource?: PublicContribution["dataSource"] }, search:string, verifiedAliases: string[] = []) {
  const normalized=(value:string)=>value.normalize("NFKC").toLowerCase().replace(/[^a-z0-9]/g,"");
  const identityKey = (value: string) => value.normalize("NFKC").toLowerCase().replace(/[\u2010-\u2015]/g, "-")
    .replace(/([jb]\d{4,}(?:\.\d+)?)-(?=\d)/g, "$1−").replace(/^(bd|cd|cpd)\s*-\s*(?=\d)/, "$1−").replace(/[\s_\-]/g, "");
  if (verifiedAliases.some(alias => identityKey(alias) === identityKey(contribution.target))) return true;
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
  dataSource: "LCO" | "MOBS" | "LT" | null;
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

export function sortGalleryContributions(contributions: PublicContribution[]) {
  const submittedTime = (value: string | null) => Date.parse(value ?? "") || 0;
  return [...contributions].sort((left, right) => submittedTime(right.submittedAt) - submittedTime(left.submittedAt));
}

// Provenance is separate from the observer credits in the submitted report.
export function observationSource(sourceName?: string | null, telescope?: string | null, secondary?: string | null): PublicContribution["dataSource"] {
  if (/^LCO-/i.test(sourceName ?? "") || /^(?:LCO\b|Las Cumbres\b)/i.test(telescope ?? "")) return "LCO";
  if (/^Liverpool-/i.test(sourceName ?? "") || /^Liverpool Telescope\b/i.test(telescope ?? "")) return "LT";
  if (/^MicroObservatory-/i.test(sourceName ?? "") || /^MicroObservatory\b/i.test(telescope ?? "") || secondary?.split(/[, ]+/).includes("MOBS")) return "MOBS";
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
    ["field", "Field of view", /^FOV_.*(?:Linear|Sqrt)Stretch.*\.png$/i],
    ["corner", "Corner plot", /^(?:Final)?Triangle_.*(?<!HighRes)\.png$/i],
    ["quality", "Quality", /^KTMF_QC_.*\.png$/i],
  ];
  return definitions.map(([key, label, pattern]) => {
    const candidates = outputs.filter((output) => pattern.test(output.name.replace(/^\d+_/, ""))
      && !/\/comp\d+\/|\/variables\//i.test(output.path));
    candidates.sort((a, b) => {
      const score = (output: PublicOutput) =>
        (output.path.startsWith("output/AAVSO_Files/") ? 0 : output.path.startsWith("output/Diagnostics/") ? 2 : 1)
        + (key === "field" && !output.name.includes("LinearStretch") ? 0.1 : 0);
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
