import { readFile } from "node:fs/promises";
import { join, resolve } from "node:path";

export const SITE_UPDATING = "The site is updating. Try again in a few minutes.";

/** True while a deployment is letting running work finish before it restarts a service.
 *  The deployment receiver writes the time its request lapses into the worker's work folder. */
export async function siteUpdating(now = Date.now()): Promise<boolean> {
  const work = resolve(/* turbopackIgnore: true */ (process.env.EXOPLANET_WORLD_WORK_ROOT ?? process.env.EXORELAY_WORK_ROOT) ?? join(process.cwd(), "runtime", "work"));
  try {
    const until = Number((await readFile(/* turbopackIgnore: true */ join(/* turbopackIgnore: true */ work, ".draining"), "utf8")).trim()) * 1000;
    // A time too far ahead is not a deployment's request.
    return now < until && until <= now + 3_600_000;
  } catch { return false; }
}
