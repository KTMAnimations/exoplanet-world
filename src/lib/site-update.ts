import { readFile } from "node:fs/promises";
import { join, resolve } from "node:path";

export const SITE_UPDATING = "The site is updating. Try again in a few minutes.";

//true while deploy lets work finish
export async function siteUpdating(now = Date.now()): Promise<boolean> {
  const work = resolve(/*keep turbopack from tracing this path*/ (process.env.EXOPLANET_WORLD_WORK_ROOT ?? process.env.EXORELAY_WORK_ROOT) ?? join(process.cwd(), "runtime", "work"));
  try {
    const until = Number((await readFile(/*keep turbopack from tracing this path*/ join(/*keep turbopack from tracing this path*/ work, ".draining"), "utf8")).trim()) * 1000;
    //far future time is not a deploy
    return now < until && until <= now + 3_600_000;
  } catch { return false; }
}
