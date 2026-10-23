import { readFile, realpath, stat } from "node:fs/promises";
import { join, resolve, sep } from "node:path";
import { query } from "@/lib/db";
import { archivedOutputs, archiveUrl, recordExists } from "@/lib/aavso-archive";
import { aavsoRecordId, isPublicOutput, observationSource, primaryReport, publicGraphs, publicOutputs, publicReport, reportMetadata, residualScatterFromParams, sortGalleryContributions } from "@/lib/gallery";
import type { PublicContribution, PublicOutput } from "@/lib/gallery";
import type { AavsoSubmission, Artifact } from "@/lib/jobs";
import { fitSnr, fitSnrFromParams } from "@/lib/fit-snr";
import { ZIP_LIMITS, type ZipSource } from "@/lib/zip";

type GalleryRow = {
  id: string;
  target: string | null;
  telescope: string | null;
  source_name: string | null;
  observed_at: string | null;
  frame_count: number | null;
  artifacts: Artifact[] | null;
  submission: AavsoSubmission | null;
  quality: { radius_ratio?: number | null; radius_ratio_uncertainty?: number | null; residual_scatter_percent?: number | null } | null;
};

// This original NASA Colab submission predates website jobs. Verify it against
// the public archive, rather than unconditionally inserting a client-side card.
const IMPORTED_RECORD = "18518";

async function submittedJobs(id?: string) {
  if (id && !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id)) return [];
  const result = await query<GalleryRow>(
    `SELECT id, target, telescope, source_name, observed_at, frame_count, artifacts, submission, quality
       FROM jobs
      WHERE state = 'succeeded'
        AND submission->>'state' = 'submitted'
        ${id ? "AND id = $1" : ""}
      ORDER BY updated_at DESC LIMIT 100`,
    id ? [id] : [],
  );
  return result.rows;
}

async function scientificSource(id: string, artifact: Artifact) {
  if (!isPublicOutput(artifact)) return null;
  const root = await realpath(/* turbopackIgnore: true */ resolve((process.env.EXOPLANET_WORLD_WORK_ROOT ?? process.env.EXORELAY_WORK_ROOT) ?? join(process.cwd(), "runtime", "work"), id));
  const absolute = await realpath(/* turbopackIgnore: true */ resolve(root, artifact.path));
  if (!absolute.startsWith(`${root}${sep}`)) return null;
  const info = await stat(/* turbopackIgnore: true */ absolute);
  if (!info.isFile() || info.size > 32 * 1024 * 1024) return null;
  return { absolute, size: info.size };
}

async function scientificFile(id: string, artifact: Artifact) {
  const source = await scientificSource(id, artifact);
  return source ? readFile(/* turbopackIgnore: true */ source.absolute) : null;
}

const publicFileData = (name: string, data: Buffer) => /^(?:\d+_)?(?:AID_)?AAVSO_.*\.txt$/i.test(name)
  ? Buffer.from(publicReport(data.toString("utf8"))) : data;

const visibleTelescope = (value: string | null) => value?.replace(/^MicroObservatory\s*[·:—-]?\s*/i, "").trim() || value;

async function jobContribution(row: GalleryRow): Promise<PublicContribution | null> {
  const record = aavsoRecordId(row.submission?.receiptUrl);
  if (!record || !await recordExists(record)) return null;
  const artifacts = row.artifacts ?? [];
  const report = primaryReport(artifacts);
  if (!report) return null;
  const data = await scientificFile(row.id, report);
  if (!data) return null;
  const metadata = reportMetadata(data.toString("utf8"));
  if (!metadata.observerCode || !metadata.target) return null;
  const outputs = publicOutputs(row.id, artifacts);
  const graphs = publicGraphs(outputs, `https://apps.aavso.org/exosite/g/${record}/`);
  let snr = fitSnr({ radiusRatio: row.quality?.radius_ratio, radiusRatioUncertainty: row.quality?.radius_ratio_uncertainty });
  const savedScatter = row.quality?.residual_scatter_percent;
  let scatter = typeof savedScatter === "number" && Number.isFinite(savedScatter) && savedScatter >= 0 ? savedScatter : null;
  // Older jobs may predate persisted fit metrics. Read their original
  // target fit, never a comparison diagnostic or an AAVSO report's input priors.
  if (snr === null || scatter === null) {
    const params = artifacts.filter(item => isPublicOutput(item) && /^FinalParams_.*\.json$/i.test(item.name)
      && !/\/comp\d+\/|\/variables\//i.test(item.path))
      .sort((a, b) => Number(!a.path.startsWith("output/temp/")) - Number(!b.path.startsWith("output/temp/")))[0];
    const original = params && await scientificFile(row.id, params).catch(() => null);
    if (original) {
      const text = original.toString("utf8");
      snr ??= fitSnrFromParams(text);
      scatter ??= residualScatterFromParams(text);
    }
  }
  return {
    id: row.id, target: metadata.target, telescope: visibleTelescope(row.telescope),
    observedAt: row.observed_at, frameCount: row.frame_count, pointCount: metadata.pointCount, fitSnr: snr, residualScatterPercent: scatter,
    observerCode: metadata.observerCode, secondaryObserverCode: metadata.secondaryObserverCode,
    dataSource: observationSource(row.source_name, row.telescope, metadata.secondaryObserverCode),
    submittedAt: row.submission?.submittedAt ?? null,
    receiptUrl: `https://apps.aavso.org/exosite/g/${record}/`, sourceUrl: archiveUrl(record),
    plotUrl: graphs[0].source === "exotic" ? graphs[0].url : null, recordLabel: `AAVSO RECORD ${record}`, directRecord: true,
    source: "exoplanet-world", graphs, outputs,
  };
}

function importedFiles(entries: Map<string, Buffer>): PublicOutput[] {
  return [...entries].filter(([path]) => /\/(?:\d+_)?(?:FOV_.*\.png|AAVSO_.*\.txt|Dmag\.txt|Rnflux\.txt)$/i.test(path))
    .map(([path, data]) => ({
      path, name: path.split("/").at(-1)!, size: data.length,
      url: `/api/gallery/aavso-${IMPORTED_RECORD}/artifacts/${path.split("/").map(encodeURIComponent).join("/")}`,
    }));
}

async function importedContribution(): Promise<PublicContribution | null> {
  const entries = await archivedOutputs(IMPORTED_RECORD);
  if (!entries) return null;
  const report = [...entries].find(([path]) => /\/(?:\d+_)?AAVSO_.*\.txt$/i.test(path));
  if (!report) return null;
  const metadata = reportMetadata(report[1].toString("utf8"));
  if (!metadata.observerCode || !metadata.target) return null;
  const date = report[0].match(/_(\d{4})(\d{2})(\d{2})__/);
  const receiptUrl = `https://apps.aavso.org/exosite/g/${IMPORTED_RECORD}/`;
  const outputs = importedFiles(entries);
  const graphs = publicGraphs(outputs, receiptUrl);
  const params = [...entries].find(([path]) => /(?:^|\/)(?:\d+_)?FinalParams_.*\.json$/i.test(path)
    && !/\/comp\d+\/|\/variables\//i.test(path));
  const original = params?.[1].toString("utf8");
  return {
    id: `aavso-${IMPORTED_RECORD}`, target: metadata.target, telescope: "Cecilia",
    observedAt: date ? `${date[1]}-${date[2]}-${date[3]}` : null,
    frameCount: null, pointCount: metadata.pointCount, fitSnr: original ? fitSnrFromParams(original) : null,
    residualScatterPercent: original ? residualScatterFromParams(original) : null,
    observerCode: metadata.observerCode, secondaryObserverCode: metadata.secondaryObserverCode,
    dataSource: observationSource(null, null, metadata.secondaryObserverCode),
    submittedAt: null, receiptUrl, sourceUrl: archiveUrl(IMPORTED_RECORD),
    plotUrl: null, recordLabel: `AAVSO RECORD ${IMPORTED_RECORD}`, directRecord: true,
    source: "imported", graphs, outputs,
  };
}

export async function verifiedGallery() {
  const rows = await submittedJobs();
  const contributions: PublicContribution[] = [];
  for (let offset = 0; offset < rows.length; offset += 8) {
    const batch = await Promise.all(rows.slice(offset, offset + 8).map(jobContribution));
    contributions.push(...batch.filter((item): item is PublicContribution => Boolean(item)));
  }
  const imported = await importedContribution();
  if (imported && !contributions.some((item) => item.receiptUrl === imported.receiptUrl)) contributions.push(imported);
  return sortGalleryContributions(contributions);
}

export async function publicFile(id: string, path: string) {
  if (id === `aavso-${IMPORTED_RECORD}`) {
    const entries = await archivedOutputs(IMPORTED_RECORD);
    const data = entries && importedFiles(entries).some((file) => file.path === path) ? entries.get(path) ?? null : null;
    return data ? publicFileData(path.split("/").at(-1)!, data) : null;
  }
  const [row] = await submittedJobs(id);
  const record = aavsoRecordId(row?.submission?.receiptUrl);
  if (!row || !record || !await recordExists(record)) return null;
  const artifact = row.artifacts?.find((item) => item.path === path && isPublicOutput(item));
  const data = artifact ? await scientificFile(id, artifact) : null;
  return data ? publicFileData(artifact!.name, data) : null;
}

/** Bundle exactly the published download allowlist; private submission ZIPs stay private. */
export async function publicDownload(id: string, signal?: AbortSignal) {
  const files: ZipSource[] = [];
  let total = 0;
  const add = (name: string, size: number, read: ZipSource["read"]) => {
    total += size;
    if (size > ZIP_LIMITS.fileBytes || total > ZIP_LIMITS.totalBytes || files.length >= ZIP_LIMITS.entries) {
      throw new Error("Published download is too large.");
    }
    files.push({ name, read });
  };
  if (id === `aavso-${IMPORTED_RECORD}`) {
    const entries = await archivedOutputs(IMPORTED_RECORD);
    if (!entries) return null;
    for (const file of importedFiles(entries)) {
      const data = entries.get(file.path)!;
      add(file.path, data.length, async () => publicFileData(file.name, data));
    }
  } else {
    const [row] = await submittedJobs(id);
    const record = aavsoRecordId(row?.submission?.receiptUrl);
    if (!row || !record || !await recordExists(record)) return null;
    const seen = new Set<string>();
    for (const artifact of row.artifacts ?? []) {
      if (!isPublicOutput(artifact) || seen.has(artifact.path)) continue;
      seen.add(artifact.path);
      const source = await scientificSource(id, artifact);
      if (!source) throw new Error("Published output is unavailable.");
      add(artifact.path, source.size, async () => publicFileData(artifact.name,
        await readFile(/* turbopackIgnore: true */ source.absolute, { signal })));
    }
  }
  return files.length ? { filename: `exoplanet-world-${id}.zip`, files } : null;
}

export async function primaryPlot(id: string) {
  const [row] = await submittedJobs(id);
  if (!row) return null;
  return publicGraphs(publicOutputs(id, row.artifacts ?? []))[0]?.url ?? null;
}

// These originals stay server-side. The worker returns only allowlisted
// measurements and the native Model column, never the report's private headers.
export async function publicTransitInputs(id: string) {
  let report: Buffer | null = null, params: Buffer | null = null, curve: Buffer | null = null;
  const native = (path: string) => !/\/(?:comp\d+|variables)\//i.test(path);
  if (id === `aavso-${IMPORTED_RECORD}`) {
    const entries = await archivedOutputs(IMPORTED_RECORD);
    if (!entries) return null;
    const files = [...entries].filter(([path]) => native(path))
      .sort(([a], [b]) => Number(/\/Diagnostics\//i.test(a)) - Number(/\/Diagnostics\//i.test(b)) || a.localeCompare(b));
    const find = (pattern: RegExp) => files.find(([path]) => pattern.test(path.split("/").at(-1)!.replace(/^\d+_/, "")))?.[1] ?? null;
    report = find(/^AAVSO_.*\.txt$/i);
    params = find(/^FinalParams_.*\.json$/i);
    curve = find(/^FinalLightCurve_.*\.csv$/i);
  } else {
    const [row] = await submittedJobs(id);
    const record = aavsoRecordId(row?.submission?.receiptUrl);
    if (!row || !record || !await recordExists(record)) return null;
    const artifacts = (row.artifacts ?? []).filter(item => isPublicOutput(item) && native(item.path));
    const targetReport = primaryReport(artifacts);
    if (!targetReport) return null;
    const find = (pattern: RegExp) => artifacts.filter(item => pattern.test(item.name))
      .sort((a, b) => Number(!a.path.startsWith("output/temp/")) - Number(!b.path.startsWith("output/temp/"))
        || Number(a.path.startsWith("output/Diagnostics/")) - Number(b.path.startsWith("output/Diagnostics/")) || a.path.localeCompare(b.path))[0];
    const targetParams = find(/^FinalParams_.*\.json$/i), targetCurve = find(/^FinalLightCurve_.*\.csv$/i);
    [report, params, curve] = await Promise.all([
      scientificFile(id, targetReport),
      targetParams ? scientificFile(id, targetParams).catch(() => null) : null,
      targetCurve ? scientificFile(id, targetCurve).catch(() => null) : null,
    ]);
  }
  if (!report || report.length > 5 * 1024 * 1024) return null;
  const metadata = reportMetadata(report.toString("utf8"));
  if (!metadata.observerCode || !metadata.target || metadata.target.length > 80) return null;
  return { planet_name: metadata.target, report: report.toString("utf8"),
    params: params && params.length <= 128 * 1024 ? params.toString("utf8") : null,
    curve: curve && curve.length <= 5 * 1024 * 1024 ? curve.toString("utf8") : null };
}
