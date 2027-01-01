import { join, resolve } from "node:path";
import { query } from "@/lib/db";
import { aavsoObservations, type AavsoObservation } from "@/lib/aavso-observations";
import { aavsoSubmissionPresent } from "@/lib/aavso-submission-presence";
import { archivedOutputs, archiveUrl, recordExists } from "@/lib/aavso-archive";
import { archivedFrameCount, reportHashes, stagedFrameCount } from "@/lib/archived-frame-counts";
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

//colab submission predates website jobs
const IMPORTED_RECORD = "18518";

async function submittedJobs(id?: string, limit?: number) {
  if (id && !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id)) return [];
  const result = await query<GalleryRow>(
    `SELECT id, updated_at::text AS version, target, telescope, source_name, observed_at, frame_count, artifacts, submission, quality
       FROM jobs
      WHERE state = 'succeeded'
        AND submission->>'state' = 'submitted'
        ${id ? "AND id = $1" : ""}
      ORDER BY submission->>'submittedAt' DESC NULLS LAST, updated_at DESC, id DESC LIMIT ${id ? "$2" : "$1"}`,
    id ? [id, 1] : [limit ?? null],
  );
  return result.rows;
}

const resultDirectory = (id: string) => resolve(process.env.EXOPLANET_WORLD_WORK_ROOT
  ?? join(process.cwd(), "runtime", "work"), id);

async function scientificSource(id: string, artifact: Artifact) {
  if (!isPublicOutput(artifact)) return null;
  return resultFileSource(resultDirectory(id), artifact.path);
}

async function scientificFile(id: string, artifact: Artifact) {
  const source = await scientificSource(id, artifact);
  return source ? source.read() : null;
}

type FrameRow = Pick<GalleryRow, "id" | "frame_count" | "source_name" | "artifacts">;

async function reductionFrames(row: FrameRow, record: string, report: Buffer) {
  //report refits process no images
  if (/\.txt$/i.test(row.source_name ?? "")) return null;
  if (row.frame_count !== null && Number.isSafeInteger(row.frame_count) && row.frame_count > 0) return row.frame_count;
  const archived = archivedFrameCount(record, report);
  if (archived !== null) return archived;
  try {
    const file = await resultFileSource(resultDirectory(row.id), "reduction-selection.json");
    return file ? stagedFrameCount(await file.read()) : null;
  } catch {
    return null;
  }
}

//receipts can arrive after upload timeouts
async function linkedFrames(listing: AavsoObservation, report: Buffer) {
  if (report.length > 8 * 1024 * 1024) return null;
  const hashes = reportHashes(report);
  const { rows } = await query<FrameRow>(
    `SELECT j.id, j.frame_count, j.source_name, j.artifacts
       FROM jobs j JOIN users u ON u.id = j.user_id
      WHERE j.state = 'succeeded' AND upper(u.observer_code) = $1
        AND j.source_name !~* '[.]txt$'
        AND EXISTS (
          SELECT 1 FROM jsonb_array_elements(j.artifacts) AS artifact
           WHERE artifact->>'kind' = 'report'
             AND (artifact->>'sha256' = ANY($2::text[])
               OR (artifact->>'sha256' IS NULL AND j.observed_at = $3)))`,
    [listing.observerCode, [...hashes], listing.observedAt],
  );
  const counts = new Set<number>();
  for (const row of rows) {
    const primary = primaryReport(row.artifacts ?? []);
    if (!primary) continue;
    if (primary.sha256) {
      if (!hashes.has(primary.sha256)) continue;
    } else {
      //older reports lack stored hashes
      const saved = await scientificFile(row.id, primary).catch(() => null);
      if (!saved || saved.length > 8 * 1024 * 1024 || ![...reportHashes(saved)].some(hash => hashes.has(hash))) continue;
    }
    const frames = await reductionFrames(row, listing.id, report);
    if (frames !== null) counts.add(frames);
  }
  return counts.size === 1 ? [...counts][0] : null;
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
    //show stale read, reread files behind it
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
  finally { /*retry failed file read next visit*/
    if (summary?.frameCount == null && summaries.get(row.id) === saved) summaries.delete(row.id);
  }
  if (!summary) return null;
  //aavso outage never removes recorded receipts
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
  //older jobs lack saved fit metrics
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
    observedAt: row.observed_at,
    frameCount: await reductionFrames(row, record, data),
    pointCount: metadata.pointCount, fitSnr: snr, residualScatterPercent: scatter,
    observerCode: metadata.observerCode, secondaryObserverCode: metadata.secondaryObserverCode,
    dataSource: observationSource(row.source_name, row.telescope, metadata.secondaryObserverCode),
    submittedAt: row.submission?.submittedAt ?? null,
    receiptUrl: `https://apps.aavso.org/exosite/g/${record}/`, sourceUrl: archiveUrl(record),
    plotUrl: graphs[0].source === "exotic" ? graphs[0].url : null, recordLabel: `AAVSO RECORD ${record}`, directRecord: true,
    source: "exoplanet-world", graphs, outputs,
  };
}

async function readLinkedRecords() {
  const { rows } = await query<{ observer_code: string }>(
    `SELECT DISTINCT upper(observer_code) AS observer_code FROM aavso_accounts
       WHERE observer_code ~ '^[a-zA-Z0-9]{1,10}$'`);
  const records = new Map<string, AavsoObservation>();
  let next = 0, partial = false;
  async function read() {
    while (next < rows.length) {
      const code = rows[next++].observer_code;
      if (!code) continue;
      try {
        const history = await aavsoObservations(code, 5 * 60_000);
        for (const item of history) if (item.observerCode === code) records.set(item.id, item);
      } catch {
        partial = true;
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(rows.length, 3) }, read));
  return { records, partial };
}

//share lookups across gallery requests
let linked: { until: number; request: ReturnType<typeof readLinkedRecords> } | undefined;
function linkedRecords() {
  if (!linked || linked.until <= Date.now()) {
    const request = readLinkedRecords();
    linked = { request, until: Date.now() + 60_000 };
    void request.catch(() => { if (linked?.request === request) linked = undefined; });
  }
  return linked.request;
}

async function importedEntries(record: string, listing?: AavsoObservation) {
  if (record === IMPORTED_RECORD) return archivedOutputs(record);
  if (!/^[1-9]\d{0,9}$/.test(record)) return null;
  const item = listing ?? (await linkedRecords()).records.get(record);
  if (!item) return null;
  const entries = await archivedOutputs(record);
  if (!entries) return null;
  const report = [...entries].find(([path]) => /\/(?:\d+_)?AAVSO_.*\.txt$/i.test(path))?.[1].toString("utf8");
  if (!report || !/^#NOTES=.*\bReduced with Exoplanet World\./im.test(report)
      || reportMetadata(report).observerCode !== item.observerCode) return null;
  return entries;
}

function importedFiles(entries: Map<string, Buffer>, record: string): PublicOutput[] {
  return [...entries].filter(([path]) => /\/(?:\d+_)?(?:FOV_.*\.png|AAVSO_.*\.txt|Dmag\.txt|Rnflux\.txt)$/i.test(path))
    .map(([path, data]) => ({
      path, name: path.split("/").at(-1)!, size: data.length,
      url: `/api/gallery/aavso-${record}/artifacts/${path.split("/").map(encodeURIComponent).join("/")}`,
    }));
}

async function importedContribution(listing?: AavsoObservation): Promise<PublicContribution | null> {
  const record = listing?.id ?? IMPORTED_RECORD;
  const entries = await importedEntries(record, listing);
  if (!entries) return null;
  const report = [...entries].find(([path]) => /\/(?:\d+_)?AAVSO_.*\.txt$/i.test(path));
  if (!report) return null;
  const text = report[1].toString("utf8");
  const metadata = reportMetadata(text);
  if (!metadata.observerCode || !metadata.target) return null;
  const notes = text.match(/^#NOTES=(.*)$/im)?.[1] ?? "";
  const dataSource = /Public LCO archival data/i.test(notes) ? "LCO"
    : /Original filter: MObs\b/i.test(notes) ? "MOBS" : observationSource(null, null, metadata.secondaryObserverCode);
  const date = report[0].match(/_(\d{4})(\d{2})(\d{2})__/);
  const receiptUrl = `https://apps.aavso.org/exosite/g/${record}/`;
  const outputs = importedFiles(entries, record);
  const graphs = publicGraphs(outputs, receiptUrl);
  const params = [...entries].find(([path]) => /(?:^|\/)(?:\d+_)?FinalParams_.*\.json$/i.test(path)
    && !/\/comp\d+\/|\/variables\//i.test(path));
  const original = params?.[1].toString("utf8");
  return {
    id: `aavso-${record}`, target: metadata.target, telescope: listing ? null : "Cecilia",
    observedAt: listing?.observedAt ?? (date ? `${date[1]}-${date[2]}-${date[3]}` : null),
    frameCount: archivedFrameCount(record, report[1]) ?? (listing ? await linkedFrames(listing, report[1]).catch(() => null) : null),
    pointCount: metadata.pointCount, fitSnr: original ? fitSnrFromParams(original) : null,
    residualScatterPercent: original ? residualScatterFromParams(original) : null,
    observerCode: metadata.observerCode, secondaryObserverCode: metadata.secondaryObserverCode,
    dataSource,
    submittedAt: null, receiptUrl, sourceUrl: archiveUrl(record),
    plotUrl: null, recordLabel: `AAVSO RECORD ${record}`, directRecord: true,
    source: "imported", graphs, outputs,
  };
}

//share results until observer history refreshes
const recovered = new WeakMap<AavsoObservation, Promise<PublicContribution | null>>();
function recoverContribution(item: AavsoObservation) {
  const cached = recovered.get(item);
  if (cached) return cached;
  const request = importedContribution(item);
  recovered.set(item, request);
  //retry unresolved counts on next read
  void request.then(value => { if (value?.frameCount === null) recovered.delete(item); }, () => recovered.delete(item));
  return request;
}

function uniqueReceipts(items: (PublicContribution | null)[]) {
  const seen = new Set<string>();
  return items.filter((item): item is PublicContribution => {
    if (!item || seen.has(item.receiptUrl)) return false;
    seen.add(item.receiptUrl);
    return true;
  });
}

const PREVIEW_SIZE = 4;

export async function galleryPreview() {
  const rows = await submittedJobs(undefined, PREVIEW_SIZE);
  const items = await Promise.all(rows.slice(0, PREVIEW_SIZE).map(row => jobContribution(row, true)));
  return uniqueReceipts(items);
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
  const [contributions, imported, history] = await Promise.all([
    jobs(), importedContribution().catch(unavailable), linkedRecords().catch(unavailable),
  ]);
  if (imported) contributions.push(imported);
  if (history?.partial) onUnavailable?.();
  const known = new Set(contributions.map(item => aavsoRecordId(item.receiptUrl)));
  const missing = [...(history?.records.values() ?? [])].filter(item => !known.has(item.id) && item.id !== IMPORTED_RECORD);
  for (let offset = 0; offset < missing.length; offset += 2) {
    const batch = await Promise.all(missing.slice(offset, offset + 2).map(item => recoverContribution(item).catch(unavailable)));
    for (const item of batch) if (item) contributions.push(item);
  }
  return sortGalleryContributions(uniqueReceipts(contributions));
}

export async function publicFile(id: string, path: string) {
  if (id.startsWith("aavso-")) {
    const record = id.slice(6);
    const entries = await importedEntries(record);
    const data = entries && importedFiles(entries, record).some((file) => file.path === path) ? entries.get(path) ?? null : null;
    return data ? publicFileData(path.split("/").at(-1)!, data) : null;
  }
  const [row] = await submittedJobs(id);
  const record = aavsoRecordId(row?.submission?.receiptUrl);
  if (!row || !record || !await recordExists(record)) return null;
  const artifact = row.artifacts?.find((item) => item.path === path && isPublicOutput(item));
  const data = artifact ? await scientificFile(id, artifact) : null;
  return data ? publicFileData(artifact!.name, data) : null;
}

//bundle only the published allowlist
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
  if (id.startsWith("aavso-")) {
    const record = id.slice(6);
    const entries = await importedEntries(record);
    if (!entries) return null;
    for (const file of importedFiles(entries, record)) {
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

//originals stay server side, allowlisted only
export async function publicTransitInputs(id: string) {
  let report: Buffer | null = null, params: Buffer | null = null, curve: Buffer | null = null;
  const native = (path: string) => !/\/(?:comp\d+|variables)\//i.test(path);
  if (id.startsWith("aavso-")) {
    const record = id.slice(6);
    const entries = await importedEntries(record);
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
