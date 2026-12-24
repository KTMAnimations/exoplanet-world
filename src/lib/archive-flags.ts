import { createHash } from "node:crypto";
import { mkdir, readFile, readdir, realpath, rm, stat, writeFile } from "node:fs/promises";
import { dirname, join, resolve, sep } from "node:path";
import type { ArchiveRun } from "@/lib/microobservatory";
import { ARCHIVE_PROVIDERS, isDirectoryProvider } from "./archive-providers.ts";

type Dataset = Pick<ArchiveRun, "target" | "night" | "telescope" | "site" | "camera" | "exposure" | "filter" | "provider" | "dataset_scope" | "request_ids">;
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
/** The worker's record of each import's selected run. */
const SOURCE_MANIFESTS = ARCHIVE_PROVIDERS.map(provider => `${provider}-source.json`);

function dataset(value: Dataset): Dataset {
  const { target, night, telescope, site, camera, exposure, filter } = value;
  if (![target, telescope, site, camera, filter].every(item => typeof item === "string" && item.trim().length > 0 && item.length <= 200)
    || !/^\d{4}-\d{2}-\d{2}$/.test(night) || !Number.isFinite(exposure) || exposure <= 0) throw new Error("Invalid archive dataset.");
  return { target, night, telescope, site, camera, exposure, filter,
    // Directory archives scope a flag to their own dataset; LCO also records the requests a night combines.
    ...(isDirectoryProvider(value.provider) ? { provider: value.provider, dataset_scope: String(value.dataset_scope ?? "").slice(0, 100),
      ...(value.provider === "lco" && value.request_ids ? { request_ids: value.request_ids.filter(id => typeof id === "string" && /^[1-9][0-9]{0,14}$/.test(id)).slice(0, 10000) } : {}) } : {}) };
}

/** Whether a listed night has the name, setup and exposure its flags and import history are keyed by. */
export function isArchiveDataset(value: Dataset) {
  try { dataset(value); return true; } catch { return false; }
}

// The listing ID changes as frames/darks arrive or expire. Keep the flag on
// this observing night and instrument setup, rather than that mutable ID.
export function archiveDatasetKey(value: Dataset) {
  const run = dataset(value);
  return createHash("sha256").update(JSON.stringify([run.night, run.target, run.telescope, run.site, run.camera, run.exposure, run.filter,
    ...(isDirectoryProvider(run.provider) ? [run.provider, run.dataset_scope] : [])]
    .map(item => typeof item === "string" ? item.trim().toLowerCase() : item))).digest("hex");
}

export function archiveDatasetFlagKeys(value: Dataset) {
  return [archiveDatasetKey(value), ...(value.provider === "lco" && value.dataset_scope === "night"
    ? (value.request_ids ?? []).map(id => archiveDatasetKey({ ...value, dataset_scope: id })) : [])];
}

export function isBadArchiveDataset(value: Dataset, flags: Set<string>) {
  return archiveDatasetFlagKeys(value).some(key => flags.has(key));
}

function accountDirectory(userId: string) {
  if (!uuid.test(userId)) throw new Error("Invalid account.");
  return join((process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? join(process.cwd(), "runtime", "data"), "account-settings", `${userId}.archive`);
}

export async function badArchiveDatasets(userId: string): Promise<Set<string>> {
  try {
    const names = await readdir(join(accountDirectory(userId), "bad"));
    return new Set(names.filter(name => /^[a-f0-9]{64}\.json$/.test(name)).map(name => name.slice(0, -5)));
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return new Set();
    throw error;
  }
}

export async function flagArchiveDataset(userId: string, run: Dataset, bad: boolean) {
  const destination = join(accountDirectory(userId), "bad", `${archiveDatasetKey(run)}.json`);
  if (!bad) {
    await Promise.all(archiveDatasetFlagKeys(run).map(key => rm(join(accountDirectory(userId), "bad", key + ".json"), { force: true })));
    return;
  }
  await mkdir(dirname(destination), { recursive: true, mode: 0o700 });
  await writeFile(destination, JSON.stringify(dataset(run)), { mode: 0o600 });
}

function importPath(userId: string, jobId: string) {
  if (!uuid.test(jobId)) throw new Error("Invalid observation.");
  return join(accountDirectory(userId), "imports", `${jobId}.json`);
}

export async function rememberArchiveImport(userId: string, jobId: string, run: Dataset) {
  const destination = importPath(userId, jobId);
  await mkdir(dirname(destination), { recursive: true, mode: 0o700 });
  await writeFile(destination, JSON.stringify(dataset(run)), { mode: 0o600 });
}

// Call only after establishing job ownership. Older imports have a worker
// manifest; new ones also keep a receipt if importing fails before it is made.
export async function importedArchiveDataset(userId: string, jobId: string): Promise<Dataset | null> {
  try { return dataset(JSON.parse(await readFile(importPath(userId, jobId), "utf8"))); }
  catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
  const work = await realpath(/* turbopackIgnore: true */ resolve(/* turbopackIgnore: true */ (process.env.EXOPLANET_WORLD_WORK_ROOT ?? process.env.EXORELAY_WORK_ROOT) ?? join(process.cwd(), "runtime", "work"))).catch(() => null);
  if (!work) return null;
  for (const manifest of SOURCE_MANIFESTS) {
    try {
      const path = await realpath(/* turbopackIgnore: true */ join(/* turbopackIgnore: true */ work, jobId, manifest));
      if (!path.startsWith(`${work}${sep}${jobId}${sep}`) || (await stat(/* turbopackIgnore: true */ path)).size > 2 * 1024 * 1024) continue;
      return dataset(JSON.parse(await readFile(/* turbopackIgnore: true */ path, "utf8")));
    } catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
  }
  return null;
}

/** The dataset of an import the worker never received: it has a receipt here and no worker manifest. */
export async function unstartedArchiveImport(userId: string, jobId: string): Promise<Dataset | null> {
  let receipt: Dataset;
  try { receipt = dataset(JSON.parse(await readFile(importPath(userId, jobId), "utf8"))); }
  catch { return null; }
  const work = resolve(/* turbopackIgnore: true */ (process.env.EXOPLANET_WORLD_WORK_ROOT ?? process.env.EXORELAY_WORK_ROOT) ?? join(process.cwd(), "runtime", "work"));
  for (const manifest of SOURCE_MANIFESTS) {
    if (await stat(/* turbopackIgnore: true */ join(/* turbopackIgnore: true */ work, jobId, manifest)).then(() => true, error => (error as NodeJS.ErrnoException).code !== "ENOENT")) return null;
  }
  return receipt;
}

export async function forgetArchiveImport(userId: string, jobId: string) {
  await rm(importPath(userId, jobId), { force: true });
}

// What the last full AAVSO check found for each dataset. A listing shows this at once while the
// next check runs, so submitted datasets do not sit among new ones until AAVSO answers.
type SubmittedRecord = { id: string; target: string; star: string; observedAt: string; observerCode: string; url: string };
const submitted = new Map<string, Promise<Map<string, SubmittedRecord[]>>>();
const submittedPath = (userId: string) => join(accountDirectory(userId), "submitted.json");

export function knownSubmittedDatasets(userId: string): Promise<Map<string, SubmittedRecord[]>> {
  let saved = submitted.get(userId);
  if (!saved) {
    saved = readFile(submittedPath(userId), "utf8").then(text => {
      const entries = Object.entries(JSON.parse(text) as Record<string, SubmittedRecord[]>)
        .filter(([key, records]) => /^[a-f0-9]{64}$/.test(key) && Array.isArray(records) && records.length > 0 && records.length <= 50);
      return new Map(entries);
    }).catch(() => new Map<string, SubmittedRecord[]>());
    submitted.set(userId, saved);
  }
  return saved;
}

/** Record one completed check: datasets with AAVSO records are remembered, the others forgotten. */
export async function rememberSubmittedDatasets(userId: string, results: readonly (readonly [string, readonly SubmittedRecord[]])[]) {
  const known = await knownSubmittedDatasets(userId);
  let changed = false;
  for (const [key, records] of results) {
    if (records.length) {
      if (JSON.stringify(known.get(key)) !== JSON.stringify(records)) { known.set(key, [...records]); changed = true; }
    } else if (known.delete(key)) changed = true;
  }
  if (!changed) return;
  await mkdir(accountDirectory(userId), { recursive: true, mode: 0o700 });
  await writeFile(submittedPath(userId), JSON.stringify(Object.fromEntries([...known].slice(-2000))), { mode: 0o600 });
}
