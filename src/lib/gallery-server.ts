import { join, resolve } from "node:path";
import { query } from "@/lib/db";
import { aavsoSubmissionPresent } from "@/lib/aavso-submission-presence";
import { archivedOutputs, archiveUrl, recordExists } from "@/lib/aavso-archive";
import { aavsoRecordId, isPublicOutput, observationSource, primaryReport, publicGraphs, publicOutputs, publicReport, reportMetadata, residualScatterFromParams, sortGalleryContributions } from "@/lib/gallery";
import type { PublicContribution, PublicOutput } from "@/lib/gallery";
import type { AavsoSubmission, Artifact } from "@/lib/jobs";
import { fitSnr, fitSnrFromParams } from "@/lib/fit-snr";
import { ZIP_LIMITS, type ZipSource } from "@/lib/zip";
import { resultFileSource } from "@/lib/result-files";

type GalleryRow = {
  id: string;
  version?: string;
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

async function submittedJobs(id?: string, limit = 2000) {
  if (id && !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id)) return [];
  const result = await query<GalleryRow>(
    `SELECT id, updated_at::text AS version, target, telescope, source_name, observed_at, frame_count, artifacts, submission, quality
       FROM jobs
      WHERE state = 'succeeded'
        AND submission->>'state' = 'submitted'
        ${id ? "AND id = $1" : ""}
      ORDER BY submission->>'submittedAt' DESC NULLS LAST, updated_at DESC, id DESC LIMIT ${id ? "$2" : "$1"}`,
    id ? [id, limit] : [limit],
  );
  return result.rows;
}

async function scientificSource(id: string, artifact: Artifact) {
  if (!isPublicOutput(artifact)) return null;
  return resultFileSource(resolve((process.env.EXOPLANET_WORLD_WORK_ROOT ?? process.env.EXORELAY_WORK_ROOT)
    ?? join(process.cwd(), "runtime", "work"), id), artifact.path);
}

async function scientificFile(id: string, artifact: Artifact) {
  const source = await scientificSource(id, artifact);
  return source ? source.read() : null;
}

const publicFileData = (name: string, data: Buffer) => /^(?:\d+_)?(?:AID_)?AAVSO_.*\.txt$/i.test(name)
  ? Buffer.from(publicReport(data.toString("utf8"))) : data;

const visibleTelescope = (value: string | null) => value?.replace(/^MicroObservatory\s*[·:—-]?\s*/i, "").trim() || value;

const summaries = new Map<string, {version: string; expires: number; value: Promise<PublicContribution | null>}>();

async function jobContribution(row: GalleryRow, directCheck = false) {
  const record = aavsoRecordId(row.submission?.receiptUrl);
  if (!record) return null;
  const version = [row.version, record, row.submission?.submittedAt].join("/");
  let saved = summaries.get(row.id);
  if (saved && row.version && saved.version === version && saved.expires <= Date.now()) {
    // Same observation, older read: show it now and read the files again behind this visit.
    const stale = saved, fresh = {version, expires:Date.now() + 5 * 60_000, value:readContribution(row, record)};
    saved.expires = fresh.expires;
    void fresh.value.then(value => { if (summaries.get(row.id) === stale) { if (value) summaries.set(row.id, fresh); else summaries.delete(row.id); } },
      () => { if (summaries.get(row.id) === stale) summaries.delete(row.id); });
  } else if (!saved || !row.version || saved.version !== version) {
    saved = {version, expires:Date.now() + 5 * 60_000, value:readContribution(row, record)};
    if (row.version) {
      if (summaries.size >= 4096 && !summaries.has(row.id)) summaries.delete(summaries.keys().next().value!);
      summaries.set(row.id, saved);
    }
  }
  let summary;
  try { summary = await saved.value; }
  finally { /* A missing or failed file read must be retried on the next visit. */
    if (!summary && summaries.get(row.id) === saved) summaries.delete(row.id);
  }
  if (!summary) return null;
  // Group exact receipt checks by the submitted observer code for the full
  // index. The first cards and all file downloads can check a receipt directly.
  // AAVSO being unreachable never means a record was removed: a removal it reports is recorded on the row as
  // "removed", which takes the row out of this list. Until AAVSO answers, a recorded receipt stays shown.
  const exists = () => recordExists(record).catch(() => true);
  const published = directCheck ? await exists()
    : await aavsoSubmissionPresent(summary.observerCode, record) ?? await exists();
  return published ? summary : null;
}

async function readContribution(row: GalleryRow, record: string): Promise<PublicContribution | null> {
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

const PREVIEW_SIZE = 4;

export async function galleryPreview() {
  const rows = await submittedJobs(undefined, PREVIEW_SIZE);
  const items = await Promise.all(rows.slice(0, PREVIEW_SIZE).map(row => jobContribution(row, true)));
  return items.filter((item): item is PublicContribution => item !== null);
}

export async function verifiedGallery(onUnavailable?: () => void) {
  const rows = await submittedJobs();
  const unavailable = (error: unknown) => {
    if (!onUnavailable) throw error;
    onUnavailable();
    return null;
  };
  const jobs = async () => {
    const contributions: (PublicContribution | null)[] = [];
    let next = 0;
    const check = async () => {
      while (next < rows.length) {
        const index = next++;
        contributions[index] = await jobContribution(rows[index]).catch(unavailable);
      }
    };
    await Promise.all(Array.from({length:Math.min(8, rows.length)}, check));
    return contributions.filter((item): item is PublicContribution => item !== null);
  };
  const [contributions, imported] = await Promise.all([jobs(), importedContribution().catch(unavailable)]);
  if (imported && !contributions.some(item => item.receiptUrl === imported.receiptUrl)) contributions.push(imported);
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
        await source.read(signal)));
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
