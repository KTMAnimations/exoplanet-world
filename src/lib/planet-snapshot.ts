import "server-only";
import { randomUUID } from "node:crypto";
import { readFile, rename, writeFile } from "node:fs/promises";
import { join } from "node:path";
import type { planetListings } from "@/lib/gallery";

type Snapshot = { at: number; rows: ReturnType<typeof planetListings> };
const path = () => join(/*keep turbopack from tracing this path*/ process.env.EXOPLANET_WORLD_DATA_ROOT
  ?? join(process.cwd(), "runtime", "data"), "gallery-planets-v1.json");
let saved: Snapshot | undefined;
let reading: Promise<void> | undefined;

//check for a newer background verification
async function restore() {
  try {
    const found: Snapshot = JSON.parse(await readFile(path(), "utf8"));
    if (Array.isArray(found?.rows) && Number.isSafeInteger(found.at) && found.at <= Date.now()
      && (!saved || found.at > saved.at)) saved = found;
  } catch { /*first visit after installation*/ }
}

export async function planetSnapshot() {
  if (!saved || Date.now() - saved.at >= 30_000) {
    await (reading ??= restore().finally(() => { reading = undefined; }));
  }
  //cover two scheduled gallery checks
  return saved && Date.now() - saved.at < 35 * 60_000 ? saved : undefined;
}

//only persist verified public listings
export async function savePlanetSnapshot(rows: Snapshot["rows"]) {
  saved = { rows, at: Date.now() };
  const file = path(), temp = `${file}.${randomUUID()}.tmp`;
  try {
    await writeFile(temp, JSON.stringify(saved), { mode: 0o600 });
    await rename(temp, file);
  } catch { /*memory copy still works*/ }
}
