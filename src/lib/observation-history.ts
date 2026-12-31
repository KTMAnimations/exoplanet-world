import { readFile, realpath, stat } from "node:fs/promises";
import { join, resolve, sep } from "node:path";
import { query } from "@/lib/db";
import { archiveDatasetKey, archiveDatasetFlagKeys, importedArchiveDataset } from "@/lib/archive-flags";
import type { ArchiveHistoryMatch, ObservationHistory } from "@/lib/microobservatory";

type HistoryRow = { id: string; target: string | null; telescope: string | null; observed_at: string | null;
  state: string; submitted: boolean; receipt_url: string | null };

export async function observationHistory(userId: string, includeFrames = true, telescope?: string | string[]): Promise<ObservationHistory[]> {
  //check ownership before reading private metadata
  const { rows } = await query<HistoryRow>(`SELECT id, target, telescope, observed_at, state,
    COALESCE(submission->>'state' = 'submitted', false) AS submitted,
    submission->>'receiptUrl' AS receipt_url
    FROM jobs WHERE user_id = $1 ORDER BY updated_at DESC LIMIT 1000`, [userId]);
  const work = includeFrames ? await realpath(/*keep turbopack from tracing this path*/ resolve(/*keep turbopack from tracing this path*/ process.env.EXOPLANET_WORLD_WORK_ROOT ?? join(process.cwd(), "runtime", "work"))).catch(() => null) : null;
  const telescopes = telescope === undefined ? null : new Set((Array.isArray(telescope) ? telescope : [telescope]).map(name => name.trim().toLowerCase()));
  const history: ObservationHistory[] = [];
  for (let offset = 0; offset < rows.length; offset += 12) {
    const batch = await Promise.all(rows.slice(offset, offset + 12).map(async row => {
      let files: string[] = [];
      //keep every owned row for receipt matches
      const compare = !telescopes || telescopes.has(row.telescope?.trim().toLowerCase() ?? "");
      if (work && compare && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(row.id)) {
        try {
          const path = await realpath(/*keep turbopack from tracing this path*/ join(work, row.id, "observation-review.json"));
          if (!path.startsWith(`${work}${sep}${row.id}${sep}`) || (await stat(/*keep turbopack from tracing this path*/ path)).size > 16 * 1024 * 1024) throw new Error("Invalid review");
          const review = JSON.parse(await readFile(/*keep turbopack from tracing this path*/ path, "utf8"));
          files = Array.isArray(review.frames) ? review.frames.slice(0, 10000).flatMap((frame: { name?: unknown }) =>
            typeof frame?.name === "string" ? [frame.name] : []) : [];
        } catch { /*removed sources still show in history*/ }
      }
      return { id: row.id, target: row.target, telescope: row.telescope, observedAt: row.observed_at,
        state: row.state, submitted: row.submitted, receiptUrl: row.submitted ? row.receipt_url : null, files };
    }));
    history.push(...batch);
  }
  return history;
}


//use import receipts, skip archive metadata
export type ArchiveImportMatch = ArchiveHistoryMatch & { datasetKey: string; receiptId?: string };

//share concurrent account queries
const readingImports = new Map<string, Promise<Map<string, ArchiveImportMatch[]>>>();

//cache immutable keys, never submission status
type ImportKeys = { datasetKey: string; keys: string[]; until: number };
const importKeys = new Map<string, ImportKeys>();

async function keysForImport(userId: string, id: string) {
  const key = `${userId}:${id}`;
  const saved = importKeys.get(key);
  if (saved && saved.until > Date.now()) return saved;
  const dataset = await importedArchiveDataset(userId, id);
  //missing receipts can appear during import
  if (!dataset) return null;
  const entry = { datasetKey: archiveDatasetKey(dataset), keys: archiveDatasetFlagKeys(dataset), until: Date.now() + 300_000 };
  if (entry.keys.length <= 128) {
    importKeys.delete(key);
    if (importKeys.size >= 8192) importKeys.delete(importKeys.keys().next().value!);
    importKeys.set(key, entry);
  }
  return entry;
}

export async function archiveImportHistory(userId: string, observations?: ObservationHistory[]): Promise<Map<string, ArchiveImportMatch[]>> {
  if (observations) return readImports(userId, observations);
  const pending = readingImports.get(userId);
  if (pending) return pending;
  const read = readImports(userId);
  readingImports.set(userId, read);
  try { return await read; }
  finally { readingImports.delete(userId); }
}

async function readImports(userId: string, observations?: ObservationHistory[]) {
  observations ??= await observationHistory(userId, false);
  const matches = new Map<string, ArchiveImportMatch[]>();
  for (let offset = 0; offset < observations.length; offset += 12) {
    const batch = await Promise.all(observations.slice(offset, offset + 12).map(async observation => ({
      observation, entry: await keysForImport(userId, observation.id),
    })));
    for (const { observation, entry } of batch) {
      if (!entry) continue;
      const { datasetKey, keys } = entry;
      const receiptId = observation.submitted && observation.receiptUrl?.match(/^https:\/\/apps\.aavso\.org\/exosite\/[gd]\/([1-9]\d*)\/?$/)?.[1] || undefined;
      for (const key of keys) {
        matches.set(key, [...matches.get(key) ?? [], { id: observation.id, submitted: false, overlap: 0, sameFrames: false, datasetKey, receiptId }]);
      }
    }
  }
  return matches;
}
