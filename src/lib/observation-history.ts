import { readFile, realpath, stat } from "node:fs/promises";
import { join, resolve, sep } from "node:path";
import { query } from "@/lib/db";
import { archiveDatasetKey, archiveDatasetFlagKeys, importedArchiveDataset } from "@/lib/archive-flags";
import type { ArchiveHistoryMatch, ObservationHistory } from "@/lib/microobservatory";

type HistoryRow = { id: string; target: string | null; telescope: string | null; observed_at: string | null;
  state: string; submitted: boolean; receipt_url: string | null };

export async function observationHistory(userId: string, includeFrames = true): Promise<ObservationHistory[]> {
  // Ownership is established before reading private source metadata. No public
  // gallery or other observer's reductions participate in this check.
  const { rows } = await query<HistoryRow>(`SELECT id, target, telescope, observed_at, state,
    COALESCE(submission->>'state' = 'submitted', false) AS submitted,
    submission->>'receiptUrl' AS receipt_url
    FROM jobs WHERE user_id = $1 ORDER BY updated_at DESC LIMIT 1000`, [userId]);
  const work = includeFrames ? await realpath(/* turbopackIgnore: true */ resolve(/* turbopackIgnore: true */ (process.env.EXOPLANET_WORLD_WORK_ROOT ?? process.env.EXORELAY_WORK_ROOT) ?? join(process.cwd(), "runtime", "work"))).catch(() => null) : null;
  const history: ObservationHistory[] = [];
  for (let offset = 0; offset < rows.length; offset += 12) {
    const batch = await Promise.all(rows.slice(offset, offset + 12).map(async row => {
      let files: string[] = [];
      if (work && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(row.id)) {
        try {
          const path = await realpath(/* turbopackIgnore: true */ join(work, row.id, "observation-review.json"));
          if (!path.startsWith(`${work}${sep}${row.id}${sep}`) || (await stat(/* turbopackIgnore: true */ path)).size > 16 * 1024 * 1024) throw new Error("Invalid review");
          const review = JSON.parse(await readFile(/* turbopackIgnore: true */ path, "utf8"));
          files = Array.isArray(review.frames) ? review.frames.slice(0, 10000).flatMap((frame: { name?: unknown }) =>
            typeof frame?.name === "string" ? [frame.name] : []) : [];
        } catch { /* Removed or report-only sources still appear in submitted history. */ }
      }
      return { id: row.id, target: row.target, telescope: row.telescope, observedAt: row.observed_at,
        state: row.state, submitted: row.submitted, receiptUrl: row.submitted ? row.receipt_url : null, files };
    }));
    history.push(...batch);
  }
  return history;
}


// The compact LCO index has no frame list. Use owned import receipts instead of
// downloading archive metadata or reading every observation's frame review.
export type ArchiveImportMatch = ArchiveHistoryMatch & { datasetKey: string; receiptId?: string };

export async function archiveImportHistory(userId: string, observations?: ObservationHistory[]): Promise<Map<string, ArchiveImportMatch[]>> {
  observations ??= await observationHistory(userId, false);
  const matches = new Map<string, ArchiveImportMatch[]>();
  for (let offset = 0; offset < observations.length; offset += 12) {
    const batch = await Promise.all(observations.slice(offset, offset + 12).map(async observation => ({
      observation, dataset: await importedArchiveDataset(userId, observation.id),
    })));
    for (const { observation, dataset } of batch) {
      if (!dataset) continue;
      const datasetKey = archiveDatasetKey(dataset);
      const receiptId = observation.submitted && observation.receiptUrl?.match(/^https:\/\/apps\.aavso\.org\/exosite\/[gd]\/([1-9]\d*)\/?$/)?.[1] || undefined;
      for (const key of archiveDatasetFlagKeys(dataset)) {
        matches.set(key, [...matches.get(key) ?? [], { id: observation.id, submitted: false, overlap: 0, sameFrames: false, datasetKey, receiptId }]);
      }
    }
  }
  return matches;
}
