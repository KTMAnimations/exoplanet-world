import { query } from "@/lib/db";
import type { JobRow } from "@/lib/jobs";

/** The worker opens two observations at a time; a waiting one reports its place in line. */
export async function withImportQueuePosition(row: JobRow): Promise<JobRow> {
  if (row.state !== "queued" || row.progress >= 19 || row.execution) return row;
  try {
    const ahead = await query<{ ahead: string }>(
      `SELECT count(*) AS ahead FROM jobs WHERE state = 'queued' AND progress < 19 AND execution IS NULL
        AND created_at > now() - interval '1 day' AND (created_at, id) < ($1, $2)`, [row.created_at, row.id]);
    return { ...row, message: `Waiting to download · position ${Number(ahead.rows[0]?.ahead ?? 0) + 1} in queue` };
  } catch { return row; }
}
