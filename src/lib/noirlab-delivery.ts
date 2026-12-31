import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import type { NoirlabCorrections } from "./noirlab-corrections";

const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

function directory(owner: string) {
  if (!uuid.test(owner)) throw new Error("Invalid account.");
  return join(process.env.EXOPLANET_WORLD_DATA_ROOT ?? join(process.cwd(), "runtime", "data"), "account-settings", owner + ".archive");
}

async function read(path: string) {
  try { return await readFile(path, "utf8"); }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    return null;
  }
}

//operator stages one batch per account
export async function pendingCorrections(owner: string): Promise<NoirlabCorrections | undefined> {
  const path = directory(owner);
  const raw = await read(join(path, "noirlab-corrections.json"));
  if (!raw) return;
  const batch: NoirlabCorrections = JSON.parse(raw);
  if (!uuid.test(batch.revision)) throw new Error("Invalid revision.");
  //all browsers remove stale selections
  if (await read(join(path, batch.revision + ".received"))) batch.imports = [];
  return batch;
}

//one browser restores the combined observations
export async function claimCorrections(owner: string, revision: string, device: string, received: boolean) {
  if (!uuid.test(revision) || !uuid.test(device)) return false;
  const batch = await pendingCorrections(owner);
  if (!batch?.imports.length || batch.revision !== revision) return false;
  const base = join(directory(owner), revision);
  if (!received) {
    try { await writeFile(base + ".claim", device, { flag: "wx", mode: 0o600 }); }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error; }
  }
  if (await read(base + ".claim") !== device) return false;
  if (received) await writeFile(base + ".received", device, { mode: 0o600 });
  return true;
}
