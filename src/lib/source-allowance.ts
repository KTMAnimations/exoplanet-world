import { statfs } from "node:fs/promises";
import { isArchiveSource } from "@/lib/archive-providers";
import { query, transaction } from "@/lib/db";
import type { JobRow } from "@/lib/jobs";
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

//only redundant copies of idle archives
const idleBrowser = `state IN ('failed','ready') AND submission IS NULL AND reviewed_by IS DISTINCT FROM 'person'
  AND execution->>'kind'='local' AND execution->>'runtime'='browser' AND execution->>'phase'='computing'
  AND COALESCE(execution->>'attempt','') <> '' AND COALESCE(artifacts,'[]'::jsonb)='[]'::jsonb
  AND updated_at < now() - interval '10 minutes'`;

//preserve browser ownership and saved results
export async function reclaimForAutoRetry(userId: string, job: JobRow) {
  const root = process.env.EXOPLANET_WORLD_WORK_ROOT;
  if (!root || job.state !== "failed" || job.progress >= 19 || job.execution || job.submission
      || !isArchiveSource(job.source_name)) return;
  const match = /^This complete sequence needs about (\d+\.\d) GB free for import, review and reduction; \d+\.\d GB is available\.$/.exec(job.error ?? "");
  if (!match) return;
  //include rounding in reported disk estimates
  const required = (Number(match[1]) + .05) * GIB;
  const short = async () => {
    const disk = await statfs(root);
    return disk.bavail * disk.bsize < required && required <= disk.blocks * disk.bsize;
  };
  if (!await short()) return;
  const result = await query<Pick<JobRow, "id" | "state" | "source_name"> & { attempt: string }>(
    `SELECT id, state, source_name, execution->>'attempt' AS attempt FROM jobs
      WHERE user_id=$1 AND id<>$2 AND ${idleBrowser}
      ORDER BY (state='failed') DESC, updated_at LIMIT 100`, [userId, job.id]);
  const copies = result.rows.filter(copy => isArchiveSource(copy.source_name));
  if (!copies.length) return;
  const status = await observationInputStatuses(copies.map(copy => copy.id));
  for (const { id, state, attempt } of copies) {
    if (status[id]?.restore !== "archive" || status[id].expired) continue;
    if (!await short()) break;
    await transaction(async client => {
      const current = await client.query(`SELECT id FROM jobs WHERE user_id=$1 AND id=$2 AND state=$3
        AND execution->>'attempt'=$4 AND ${idleBrowser} FOR UPDATE SKIP LOCKED`, [userId, id, state, attempt]);
      if (current.rows.length) await observationInputs(id, "reclaim");
    }).catch(() => {});
  }
}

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
