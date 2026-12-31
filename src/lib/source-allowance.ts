import { isArchiveSource } from "@/lib/archive-providers";
import { query, transaction } from "@/lib/db";
import { observationInputs, observationInputStatuses, sourceUsage } from "@/lib/worker";

const GIB = 1024 ** 3;

//source frames an account may hold
export function sourceLimitBytes() {
  const configured = Number(process.env.EXOPLANET_WORLD_SOURCE_LIMIT_BYTES);
  return Number.isFinite(configured) && configured > 0 ? configured : 3 * GIB;
}

type Source = { id: string; state: string; source_name: string; idle: boolean };
const idleSource = `state IN ('failed','ready') AND execution IS NULL AND submission IS NULL
  AND updated_at < now() - CASE WHEN state='failed' THEN interval '1 minute' ELSE interval '5 minutes' END`;

//release only restorable inactive server copies
async function makeRoom(userId: string, sources: Source[], held: number) {
  const candidates = sources.filter(job => job.idle && isArchiveSource(job.source_name)).reverse()
    .sort((a, b) => Number(b.state === "failed") - Number(a.state === "failed"));
  if (!candidates.length) return held;
  const status = await observationInputStatuses(candidates.map(job => job.id));
  for (const { id, state } of candidates) {
    if (status[id]?.restore !== "archive" || status[id].expired) continue;
    const released = await transaction(async client => {
      //recheck ownership and activity under lock
      const current = await client.query(`SELECT id FROM jobs WHERE user_id=$1 AND id=$2 AND state=$3 AND ${idleSource}
        FOR UPDATE SKIP LOCKED`, [userId, id, state]);
      if (!current.rows.length) return false;
      const inputs = await observationInputs(id, "reclaim");
      return inputs.expired && inputs.restore === "archive";
    }).catch(() => false);
    if (!released) continue;
    //measure real usage after each release
    held = await sourceUsage(sources.map(job => job.id));
    if (held <= sourceLimitBytes()) break;
  }
  return held;
}

//why account cannot add more data
export async function sourceAllowanceRefusal(userId: string, auto = false): Promise<string | null> {
  const jobs = await query<Source>(`SELECT id, state, source_name, (${idleSource}) AS idle
    FROM jobs WHERE user_id = $1 AND state NOT IN ('succeeded', 'deleting')
    AND COALESCE(execution->>'kind', '') <> 'local' ORDER BY updated_at DESC LIMIT 500`, [userId]);
  if (!jobs.rows.length) return null;
  let held: number;
  try { held = await sourceUsage(jobs.rows.map(job => job.id)); } catch { return null; } //import reports a worker that is down
  if (auto && held > sourceLimitBytes()) {
    held = await makeRoom(userId, jobs.rows, held).catch(() => held);
  }
  if (held <= sourceLimitBytes()) return null;
  return `Your unreduced observations hold ${(held / GIB).toFixed(1)} GB of source data. Reduce or delete one to get more.`;
}
