import { query } from "@/lib/db";
import { sourceUsage } from "@/lib/worker";

const GIB = 1024 ** 3;

/** Source frames an account may hold on the server for observations it has not reduced. */
export function sourceLimitBytes() {
  const configured = Number(process.env.EXOPLANET_WORLD_SOURCE_LIMIT_BYTES);
  return Number.isFinite(configured) && configured > 0 ? configured : 3 * GIB;
}

/** Why this account cannot bring more data to the server now, or null when it can.
 *  Only observations not yet reduced count: a finished reduction's frames are released on their own. */
export async function sourceAllowanceRefusal(userId: string): Promise<string | null> {
  const jobs = await query<{ id: string }>(`SELECT id FROM jobs WHERE user_id = $1 AND state NOT IN ('succeeded', 'deleting')
    AND COALESCE(execution->>'kind', '') <> 'local' ORDER BY updated_at DESC LIMIT 500`, [userId]);
  if (!jobs.rows.length) return null;
  let held: number;
  try { held = await sourceUsage(jobs.rows.map(job => job.id)); } catch { return null; } // The import reports a worker that is down.
  if (held <= sourceLimitBytes()) return null;
  return `Your unreduced observations hold ${(held / GIB).toFixed(1)} GB of source data. Reduce or delete one to get more.`;
}
