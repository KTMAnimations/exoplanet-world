import { lstat, rm } from "node:fs/promises";
import { join } from "node:path";
import { transaction } from "@/lib/db";
import { expiredInputUploads, observationInputs } from "@/lib/worker";
import type { JobRow } from "@/lib/jobs";

declare global { var __exoplanetInputMaintenance: ReturnType<typeof setInterval> | undefined; }

export async function expireUploadedInputs() {
  const root = (process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? join(process.cwd(), "runtime", "data");
  let removed = 0;
  for (const item of await expiredInputUploads()) {
    if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(item.job_id)) continue;
    await transaction(async client => {
      const job = (await client.query<JobRow>("SELECT * FROM jobs WHERE id=$1 FOR UPDATE", [item.job_id])).rows[0];
      if (!job || ["queued", "running", "uploading", "deleting"].includes(job.state) || job.submission?.state === "submitting") return;
      const inputs = await observationInputs(job.id);
      if (!inputs.expired || inputs.expires_at === null || Date.now() < inputs.expires_at * 1000) return;
      const directory = join(/*keep turbopack from tracing this path*/ root, job.id);
      const info = await lstat(directory).catch(() => null);
      if (!info?.isDirectory() || info.isSymbolicLink()) return;
      for (const name of ["input.zip", "input.txt"]) {
        const file = join(/*keep turbopack from tracing this path*/ directory, name), stat = await lstat(file).catch(() => null);
        if (stat?.isFile() && !stat.isSymbolicLink()) { await rm(file); removed += stat.size; }
      }
    });
  }
  return removed;
}

export function startInputMaintenance() {
  if (global.__exoplanetInputMaintenance) return;
  let running = false;
  const clean = async () => {
    if (running) return;
    running = true;
    try { await expireUploadedInputs(); }
    catch (error) { console.error("Input expiry will retry", error); }
    finally { running = false; }
  };
  global.__exoplanetInputMaintenance = setInterval(() => void clean(), 300_000);
  global.__exoplanetInputMaintenance.unref();
  setTimeout(() => void clean(), 10_000).unref();
}
