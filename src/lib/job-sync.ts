import { query } from "@/lib/db";
import type { JobRow } from "@/lib/jobs";
import { refreshWorkerJob } from "@/lib/job-status";

declare global { var __exoplanetJobSync: ReturnType<typeof setInterval> | undefined; }

const LONG_QUIET_MS = 30 * 60_000;
const reported = new Set<string>();

//sweep stale running jobs from worker status
export async function syncServerJobs(now = Date.now()): Promise<{ checked: number; changed: number }> {
  const quiet = await query<JobRow>(
    `SELECT * FROM jobs WHERE execution IS NULL AND state IN ('queued', 'running')
       AND updated_at < now() - interval '45 seconds' ORDER BY updated_at LIMIT 50`);
  let changed = 0;
  for (const job of quiet.rows) {
    const result = await refreshWorkerJob(job);
    if (result.refreshed) { changed += 1; reported.delete(job.id); continue; }
    //report long quiet jobs once
    const since = new Date(job.updated_at).getTime();
    if (now - since >= LONG_QUIET_MS && !reported.has(job.id)) {
      reported.add(job.id);
      console.warn("Server run unchanged", JSON.stringify({ job: job.id, state: job.state, minutes: Math.round((now - since) / 60_000) }));
    }
  }
  return { checked: quiet.rows.length, changed };
}

export function startJobSync() {
  if (global.__exoplanetJobSync) return;
  let running = false;
  const sync = async () => {
    if (running) return;
    running = true;
    try { await syncServerJobs(); }
    catch (error) { console.error("Server run sync will retry", error); }
    finally { running = false; }
  };
  global.__exoplanetJobSync = setInterval(() => void sync(), 60_000);
  global.__exoplanetJobSync.unref();
  setTimeout(() => void sync(), 15_000).unref();
}
