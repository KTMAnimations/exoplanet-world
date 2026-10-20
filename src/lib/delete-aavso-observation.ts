import "server-only";
import { rm } from "node:fs/promises";
import { join } from "node:path";
import { query } from "@/lib/db";
import { removeWorkerUpload } from "@/lib/worker";
import { forgetArchiveImport } from "@/lib/archive-flags";
import type { JobRow } from "@/lib/jobs";

// Called only after the observer search and archive confirm AAVSO removal.
export async function deleteAavsoObservation(job: JobRow, ownerId: string): Promise<JobRow | null> {
  if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(job.id)) return job;
  const claimed = await query<JobRow>(`UPDATE jobs SET state = 'deleting'
    WHERE id = $1 AND user_id = $2 AND submission = $3::jsonb
      AND state IN ('ready', 'succeeded', 'failed', 'cancelled') RETURNING *`,
  [job.id, ownerId, JSON.stringify(job.submission)]);
  if (!claimed.rows[0]) return (await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [job.id, ownerId])).rows[0] ?? null;
  try {
    await removeWorkerUpload(job.id);
    await rm(join(/* turbopackIgnore: true */ process.env.EXORELAY_DATA_ROOT ?? join(process.cwd(), "runtime", "data"), job.id), { recursive: true, force: true });
    await query("DELETE FROM jobs WHERE id = $1 AND user_id = $2 AND state = 'deleting' AND submission = $3::jsonb", [job.id, ownerId, JSON.stringify(job.submission)]);
    await forgetArchiveImport(ownerId, job.id).catch(() => {});
    return null;
  } catch {
    await query("UPDATE jobs SET state = $3 WHERE id = $1 AND user_id = $2 AND state = 'deleting' AND submission = $4::jsonb", [job.id, ownerId, job.state, JSON.stringify(job.submission)]);
    return job;
  }
}
