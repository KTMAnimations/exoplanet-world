import { serializeQuality, type JobRecord, type JobRow } from "@/lib/jobs";
import { apiErrorMessage, readApiResponse, ApiResponseError, scienceRuntimeNeedsReload } from "@/lib/api-response";
import { browserReferenceImage } from "@/lib/browser-reference-image";
import { seedReviewSession, type ReviewSessionSource } from "@/lib/observation-review-draft";
import { setStoredItem } from "@/lib/draft-storage";
import { reloadForUpdateOnce, reportClientProblem, watchUncaughtProblems } from "@/lib/client-log";
import { checkBrowserArchive, browserArchiveSize } from "@/lib/browser-archive-limit";
import { browserDiskAvailable, browserStorageBudget, localStorageKey, LocalSourceUnavailable, readLocalSource, writeLocalSource, removeLocalSource, removeLocalObservation,
  removeLocalSources, removeUnreferencedObservations, localFolderNewest, type LocalSource, type LocalDirectory, type LocalDirectoryDescriptor } from "@/lib/browser-disk-storage";
import { browserStoragePlan, downloadObservation, unsavedResults, type StoredDownload, type StoredJob } from "@/lib/browser-storage-plan";
import { purgeFramePreviews } from "@/lib/frame-preview-storage";
import { downloadDirectoryFrames, frameTransferReport } from "@/lib/browser-directory-transfer";
import { archiveFrameName, directoryProvider, isArchiveSource } from "@/lib/archive-providers";
import { prefetchArchive, type ArchivePrefetch, type ArchivePrefetchStatus } from "@/lib/browser-import-prefetch";
import { backgroundTimeout } from "@/lib/background-timer";
import type { ObservationResponse } from "@/lib/execution-context";
import { claimBackgroundComputation, coresPerObservation, watchForegroundComputation } from "@/lib/local-compute-budget";
import type { FramePreparation, ObservationReview } from "@/lib/reduction-selection";
import { BrowserFramePreparation } from "./frame-preparation";

declare const __BROWSER_WORKER_URL__: string;
const workerUrl = typeof __BROWSER_WORKER_URL__ === "undefined" ? "/browser/worker.js" : __BROWSER_WORKER_URL__;

type Json = Record<string, unknown>;
function withSolverAvailability(result: Json, status?: Json) {
  for (const flag of ["configured", "astap_configured", "local_astrometry_configured", "nova_configured"]) {
    if (typeof status?.[flag] === "boolean") result[flag] = status[flag];
  }
  return result;
}

type LocalPlateSolve = { jobId: string; controller: AbortController; status: Json; requestId: string; generation?: number; assisted: boolean };
export type BrowserJob = JobRecord & { attempt: string; recoveryKey: string; metadata?: Json;
  synced: boolean; syncError: string; registered: boolean; sequence: number; previousAttempt?: string; pixelScale?: number | null; pixelScaleSource?: "header" | "solved" | "manual";
  pendingInspection?: boolean; adoptReceipt?: string; serverMode?: boolean; handoff?: Json | null; sourceUnavailable?: boolean; storageKey?: string;
  originalsReleased?: string; localGeneration?: string; takeControl?: boolean; accountResults?: boolean;
  preparedOnly?: boolean; preparedAt?: number; restoringArchive?: boolean;
  //exotic preview curve when fit unfinished
  quickLook?: unknown };
export type BrowserUser = { id: string; observerCode: string | null };
type Saved = { id: string; userId: string; job: BrowserJob; file?: File; source?: LocalSource; directory?: LocalDirectory; snapshot?: Blob };
type SavedState = Omit<Saved, "file">;
type DirectoryTransfer = { id: string; userId: string; key: string; checksum: string; updatedAt: number; files: (LocalSource | null)[] };
const generationKey = (id: string) => `exoplanet-browser-generation:${id}`;
function currentGeneration(id: string): string {
  try {
    const value = localStorage.getItem(generationKey(id));
    return value?.startsWith(`recovered:${id}:`) ? value : id;
  } catch { return id; }
}
function encodedRecord<T>(record: T): T {
  const saved = record as Saved;
  return saved?.job?.localGeneration ? { ...record, id: saved.job.localGeneration } : record;
}
function currentRecord<T>(value: T): T {
  if (Array.isArray(value)) return value.map(item => currentRecord(item)).filter(Boolean) as T;
  const record = value as Saved;
  if (!record?.job) return value;
  return (record.id === currentGeneration(record.job.id) ? { ...record, id: record.job.id } : undefined) as T;
}

//legacy tab recovery uses separate record
function observationStore(store: IDBObjectStore): IDBObjectStore {
  return new Proxy(store, { get(target, property) {
    if (property === "get" || property === "delete") return (key: IDBValidKey) => target[property](typeof key === "string" ? currentGeneration(key) : key);
    if (property === "put" || property === "add") return (record: unknown) => target[property](encodedRecord(record));
    const value = Reflect.get(target, property, target);
    return typeof value === "function" ? value.bind(target) : value;
  } });
}
const canonical = (value: unknown): string => JSON.stringify(value, (_key, item) => item && typeof item === "object" && !Array.isArray(item)
  ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a.localeCompare(b))) : item);
type Reply = { id?: number; event?: string; error?: string; fatal?: boolean; sourceUnavailable?: boolean; result?: unknown; message?: string; log?: string;
  progress?: number; completed?: number; total?: number; quickLook?: unknown };
const json = (body: unknown, status = 200) => Response.json(body, { status });

//keep notification tied to this response
function localSnapshot(body: unknown, changed: AbortSignal, status = 200): ObservationResponse {
  const response: ObservationResponse = json(body, status);
  response.whenUpdated = (lifetime, refresh, fallbackMs) => {
    if (lifetime.aborted) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const cleanup = () => {
      changed.removeEventListener("abort", wake);
      lifetime.removeEventListener("abort", cleanup);
      clearTimeout(timer);
    };
    const wake = () => {
      cleanup();
      void Promise.resolve().then(() => { if (!lifetime.aborted) refresh(); });
    };
    if (changed.aborted) { wake(); return; }
    lifetime.addEventListener("abort", cleanup, { once: true });
    changed.addEventListener("abort", wake, { once: true });
    if (fallbackMs !== undefined) timer = setTimeout(wake, fallbackMs);
  };
  return response;
}
const randomKey = () => btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32)))).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
const detail = (error: unknown) => apiErrorMessage(error, "Local computation failed");
//reduction continues when account unreachable
const syncDetail = (error: unknown) => {
  const text = apiErrorMessage(error, "Could not reach your account");
  return /timed out/i.test(text) ? "Your account did not answer in time. Work in this browser continues, and progress syncs when it responds." : text;
};
//save failures are not calculation failures
const saveDetail = (error: unknown) => apiErrorMessage(error, "Could not save the results");
//retry delays total about half hour
const SAVE_RETRY_SECONDS = [10, 20, 40, 80, 160, 300, 300, 300, 300, 300];
function pauseTransfer(delayMs: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    const abort = () => { cancel(); reject(signal.reason); };
    const cancel = backgroundTimeout(() => { signal.removeEventListener("abort", abort); resolve(); }, delayMs);
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) abort();
  });
}
const originalsReleasedMessage = "This result is saved to your account, so its original frames were removed from this browser. Results and plots are read from your account.";
//saved results do not need original frames
const releasedActions = new Set(["cancel", "stop-and-edit", "transit-model", "report", "quick-look"]);

function restoredBrowserJob(job: BrowserJob): BrowserJob {
  //convert old snake_case metrics on read
  return { ...job, quality: serializeQuality(job.quality) };
}

const PROGRESS_NOTICE_MS = 250;
//matches stopped worker message from old pages
const WORKER_STOPPED = /^The browser science worker (?:stopped|could not start)\. Retry to restore the observation\.$/;
//matched by scienceRuntimeNeedsReload for reload offer
const WORKER_REPLACED = "Scientific files unavailable. Reload this page.";
const REDUCTION_PREPARATION_IDLE_MS = 4000;
const STORAGE_OPEN_ATTEMPTS = 6;
const STORAGE_WRITE_ATTEMPTS = 3;
const STORAGE_LATE_MS = 2_000;
const STORAGE_LATE_WAITS = 3;

//wait again if storage timer fires late
function storageDeadline(ms: number, expire: () => void): () => void {
  let timer: ReturnType<typeof setTimeout>, waits = 0;
  const arm = () => {
    const started = Date.now();
    timer = setTimeout(() => {
      if (Date.now() - started > ms + STORAGE_LATE_MS && waits++ < STORAGE_LATE_WAITS) arm();
      else expire();
    }, ms);
  };
  arm();
  return () => clearTimeout(timer);
}

//commit early so tabs never block storage
function commitNow(transaction: IDBTransaction) {
  try { transaction.commit?.(); } catch { /*already finished or aborted*/ }
}

const STORAGE_READ_ATTEMPTS = 4;
const STORAGE_BUSY = "Browser storage is busy. Close other Exoplanet World tabs and retry.";
const STORAGE_SILENT = "Browser storage did not respond. Reload and retry.";
//aborted or internal write gets retried
const storageRetries = (error: unknown) => error instanceof Error
  && (error.message === STORAGE_BUSY || ["AbortError", "UnknownError"].includes((error.cause as { name?: string } | null | undefined)?.name ?? ""));

//one shared database connection per tab
let sharedDatabase: Promise<IDBDatabase> | null = null;
function database(onBlocked?: () => void): Promise<IDBDatabase> {
  if (sharedDatabase) return sharedDatabase;
  //retry opening store before reporting failure
  const opening = (async () => {
    for (let attempt = 1; ; attempt++) {
      try { return await openDatabase(onBlocked); }
      catch (error) {
        if (attempt >= STORAGE_OPEN_ATTEMPTS || !(error instanceof Error) || error.message !== STORAGE_SILENT) {
          reportClientProblem({ kind: "storage-open", message: error instanceof Error ? error.message : String(error), context: { attempt } });
          throw error;
        }
      }
    }
  })();
  const forget = () => { if (sharedDatabase === opening) sharedDatabase = null; };
  sharedDatabase = opening;
  opening.then(db => {
    //release connection when store upgrades or closes
    db.onversionchange = () => { forget(); db.close(); };
    db.onclose = forget;
  }, forget);
  return opening;
}

//drop connection after failed transaction
function discardDatabase(db: IDBDatabase) {
  sharedDatabase = null;
  try { db.close(); } catch { /*close ignored if already closed*/ }
}

async function openDatabase(onBlocked?: () => void): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open("exoplanet-browser-workspace", 3);
    let expired = false, blocked = false;
    const cancel = storageDeadline(15_000, () => {
      expired = true;
      reject(new Error(blocked ? "Browser storage is blocked. Close other Exoplanet World tabs and retry."
        : STORAGE_SILENT));
    });
    request.onupgradeneeded = () => {
      if (expired) { request.transaction?.abort(); return; }
      const store = request.result.objectStoreNames.contains("observations") ? request.transaction!.objectStore("observations") : request.result.createObjectStore("observations", { keyPath: "id" });
      if (!store.indexNames.contains("userId")) store.createIndex("userId", "userId");
      if (!request.result.objectStoreNames.contains("observation-state")) request.result.createObjectStore("observation-state", { keyPath: "id" });
    };
    request.onblocked = () => { blocked = true; onBlocked?.(); };
    request.onsuccess = () => {
      cancel();
      if (expired) { request.result.close(); return; }
      resolve(request.result);
    };
    request.onerror = () => { cancel(); reject(new Error("Browser storage unavailable. Allow site storage or choose Server.", { cause: request.error })); };
  });
}

function transactionResult<T>(transaction: IDBTransaction, result: () => T, message: string): Promise<T> {
  return new Promise((resolve, reject) => {
    const cancel = storageDeadline(30_000, () => {
      reject(new Error(STORAGE_BUSY));
      try { transaction.abort(); } catch { /*abort ignored if already ended*/ }
    });
    transaction.oncomplete = () => {
      cancel();
      //unreadable result must fail the call
      try { resolve(result()); } catch (error) { reject(new Error(message, { cause: error })); }
    };
    transaction.onerror = transaction.onabort = (event: Event) => {
      cancel();
      //request error bubbles before abort
      let failure: Error | DOMException | null = transaction.error;
      try { failure ??= (event?.target as IDBRequest | null)?.error ?? null; } catch { /*request still pending*/ }
      failure ??= Object.assign(new Error("The write was aborted"), { name: "AbortError" });
      reject(new Error(failure.name === "QuotaExceededError" ? "Browser storage is full. Free some space." : message, { cause: failure }));
    };
  });
}

async function stored<T>(mode: IDBTransactionMode, operation: (store: IDBObjectStore) => IDBRequest<T>, name = "observations", onBlocked?: () => void): Promise<T> {
  //retry after another tab holds storage
  const attempts = mode === "readonly" ? STORAGE_READ_ATTEMPTS : STORAGE_WRITE_ATTEMPTS;
  for (let attempt = 1; ; attempt++) {
    const db = await database(onBlocked);
    try {
      const transaction = db.transaction(name, mode);
      const request = operation(observationStore(transaction.objectStore(name)));
      //only commit writes early
      if (mode !== "readonly") commitNow(transaction);
      let value: T | undefined, delivered = false;
      request.onsuccess = () => { value = request.result; delivered = true; };
      return await transactionResult(transaction, () => currentRecord(delivered ? value as T : mode === "readonly" ? request.result : undefined as T),
        mode === "readonly" ? "Could not read browser data. Try again." : "Could not save browser data. Try again.");
    } catch (error) {
      //already present on retry means stored
      if (attempt > 1 && error instanceof Error && (error.cause as { name?: string } | undefined)?.name === "ConstraintError") return undefined as T;
      discardDatabase(db);
      if (attempt >= attempts || !storageRetries(error)) {
        reportClientProblem({ kind: "storage", message: error instanceof Error ? error.message : String(error),
          detail: String((error as { cause?: unknown })?.cause ?? ""), context: { mode, store: name, attempt } });
        throw error;
      }
    }
  }
}

//write both stores with same retry rules
async function storedTogether(write: (transaction: IDBTransaction) => void, message: string, deferred = false) {
  for (let attempt = 1; ; attempt++) {
    const db = await database();
    try {
      const transaction = db.transaction(["observations", "observation-state"], "readwrite");
      try { write(transaction); }
      catch (error) { transaction.abort(); throw error; }
      if (!deferred) commitNow(transaction);
      return await transactionResult(transaction, () => undefined, message);
    } catch (error) {
      discardDatabase(db);
      if (attempt >= STORAGE_WRITE_ATTEMPTS || !storageRetries(error)) throw error;
    }
  }
}

function deleteStored(id: string) {
  //capture record before awaiting cleanup
  return storedTogether(transaction => { for (const name of transaction.objectStoreNames) transaction.objectStore(name).delete(id); },
    "Could not delete browser data. Try again.");
}

function replaceOriginal(record: Saved, expected?: BrowserJob, current?: () => boolean) {
  return storedTogether(transaction => {
    const originals = observationStore(transaction.objectStore("observations"));
    const states = observationStore(transaction.objectStore("observation-state"));
    const write = () => {
      originals.put(record);
      states.put({ id: record.id, userId: record.userId, job: record.job, snapshot: record.snapshot } satisfies SavedState);
    };
    if (!expected) return write();
    //check ownership inside the replacement transaction
    const original = originals.get(record.id), state = states.get(record.id);
    state.onsuccess = () => {
      const latest = state.result ?? original.result;
      if (original.result?.userId !== record.userId || latest?.userId !== record.userId || latest.job?.id !== record.id
        || latest.job.attempt !== expected.attempt || !latest.job.serverMode || latest.job.state === "succeeded"
        || latest.job.artifacts?.length || latest.job.submission || !current?.()) { transaction.abort(); return; }
      try { write(); } catch { transaction.abort(); }
    };
  }, "Could not save the original input reference. Your previous copy is preserved.", Boolean(expected));
}

function releaseOriginalRecord(record: Saved, state: SavedState | undefined, job: BrowserJob) {
  return storedTogether(transaction => {
    const snapshot = state?.snapshot ?? record.snapshot;
    observationStore(transaction.objectStore("observations")).put({ id: record.id, userId: record.userId, job, ...(snapshot ? { snapshot } : {}) } satisfies Saved);
    observationStore(transaction.objectStore("observation-state")).put({ id: record.id, userId: record.userId, job, snapshot } satisfies SavedState);
    transaction.objectStore("observation-state").delete(`download:${record.userId}:${job.localGeneration ?? record.id}`);
  }, "Could not update browser data. Try again.");
}

async function releaseOriginals(userId: string, id: string): Promise<boolean> {
  //never remove files under open workspace
  return navigator.locks.request(`exoplanet-browser:${userId}`, { mode: "shared", ifAvailable: true }, account => !account ? false
    : navigator.locks.request(`exoplanet-browser:${userId}:${id}`, { mode: "exclusive", ifAvailable: true }, async observation => {
      if (!observation) return false;
      const record = await stored<Saved | undefined>("readonly", store => store.get(id));
      if (record?.userId !== userId) return true;
      const state = await stored<SavedState | undefined>("readonly", store => store.get(id), "observation-state");
      const job = state?.userId === userId ? state.job : record.job;
      //only completed results release their reports
      if (job.restoringArchive || !job.storageKey || job.storageKey !== await localStorageKey(userId, job.localGeneration ?? id) || job.sourceName.toLowerCase().endsWith(".txt")
        || !job.serverMode && job.state !== "succeeded") return true;
      //account copy means keep nothing local
      const accountHeld = Boolean(job.serverMode || job.synced || job.accountResults);
      const readFromAccount = accountHeld && !job.serverMode && !job.accountResults;
      const changed = !job.originalsReleased || Boolean(record.source || record.directory || record.file) || readFromAccount;
      if (changed) {
        await releaseOriginalRecord(record, state, { ...job, originalsReleased: job.originalsReleased ?? new Date().toISOString(),
          ...(readFromAccount ? { accountResults: true } : {}) });
      }
      if (accountHeld) await removeLocalObservation(job.storageKey);
      else await removeLocalSources(job.storageKey);
      if ((changed || accountHeld) && globalThis.BroadcastChannel) {
        const channel = new BroadcastChannel(`exoplanet-browser-control:${userId}`);
        channel.postMessage({ type: "changed", id }); channel.close();
      }
      //uploading results keep working files
      return accountHeld;
    }));
}

const releasing = new Map<string, Promise<void>>();
const released = new Set<string>();

//drop local copy once account holds result
export function releaseSubmittedOriginals(userId: string, jobs: readonly Pick<JobRecord, "id" | "state" | "execution">[]): Promise<void> {
  if (!browserDiskAvailable() || !navigator.locks || !globalThis.indexedDB) return Promise.resolve();
  //also check observations no longer browser-assigned
  return Promise.allSettled(jobs.filter(job => job.state === "succeeded" || !job.execution && ["ready", "failed", "cancelled"].includes(job.state))
    .map(job => {
      //queued check never blocks finished release
      const key = `${userId}:${job.id}:${job.state}`;
      if (released.has(key)) return;
      let pending = releasing.get(key);
      if (!pending) {
        pending = releaseOriginals(userId, job.id).then(done => { if (done) released.add(key); }).finally(() => releasing.delete(key));
        releasing.set(key, pending);
      }
      return pending;
    })).then(() => undefined);
}

async function checkBrowserStorage(size: number, expanded = size) {
  const estimate = await navigator.storage?.estimate();
  const available = browserStorageBudget(estimate);
  if (available !== null && available < size + expanded * 4 + 256 * 1024**2) {
    throw new Error("There is not enough browser storage. Free site storage or choose Server.");
  }
}

//sweep folders no record names
export async function removeUnreferencedStorage(idleMilliseconds?: number): Promise<string[]> {
  if (!browserDiskAvailable() || !globalThis.indexedDB) return [];
  //every account record may hold files
  const records = [...await stored<unknown[]>("readonly", store => store.getAll()),
    ...await stored<unknown[]>("readonly", store => store.getAll(), "observation-state")];
  return removeUnreferencedObservations(recordKeys(records), idleMilliseconds);
}

//storage keys named anywhere in records
function recordKeys(records: unknown[]): Set<string> {
  const known = new Set<string>();
  const collect = (value: unknown, depth = 0) => {
    if (!value || typeof value !== "object" || depth > 6 || value instanceof Blob) return;
    for (const [name, item] of Object.entries(value)) {
      if ((name === "key" || name === "storageKey") && typeof item === "string" && /^[a-f0-9]{64}$/.test(item)) known.add(item);
      else collect(item, depth + 1);
    }
  };
  records.forEach(record => collect(record));
  return known;
}

export type StorageSweep = { beforeBytes: number | null; afterBytes: number | null; forgotten: string[]; slimmed: number;
  downloads: number; folders: number; caches: string[] };
//runtime caches still in use
const LIVE_CACHES = new Set(["exoplanet-science-v2"]);
let sweeping: Promise<StorageSweep | null> | null = null;

//run work only when no tab holds it
async function whileClosed<T>(userId: string, id: string, work: () => Promise<T>): Promise<T | undefined> {
  return await navigator.locks.request(`exoplanet-browser:${userId}`, { mode: "shared", ifAvailable: true }, async account => !account ? undefined
    : await navigator.locks.request(`exoplanet-browser:${userId}:${id}`, { mode: "exclusive", ifAvailable: true },
      async observation => observation ? await work() : undefined) as T | undefined) as T | undefined;
}

const generationObservation = (generation: string) => generation.startsWith("recovered:") ? generation.split(":")[1] ?? null : generation;
const announceChange = (userId: string, id: string) => {
  if (!globalThis.BroadcastChannel) return;
  const channel = new BroadcastChannel(`exoplanet-browser-control:${userId}`);
  channel.postMessage({ type: "changed", id }); channel.close();
};

//signed in account list or nothing
async function accountJobs(userId: string): Promise<Pick<JobRecord, "id" | "state" | "execution">[] | null> {
  try {
    const response = await fetch("/api/jobs?snapshot=1", { cache: "no-store", signal: AbortSignal.timeout(30_000) });
    if (!response.ok) return null;
    const body = await response.json() as { jobs?: unknown; owner?: unknown };
    //another account signed in elsewhere
    if (body.owner !== userId || !Array.isArray(body.jobs)) return null;
    return (body.jobs as JobRecord[]).filter(job => typeof job?.id === "string" && typeof job.state === "string")
      .map(job => ({ id: job.id, state: job.state, execution: job.execution ?? null }));
  } catch { return null; }
}

//clear every copy nothing still needs
export function sweepBrowserStorage(userId: string, queued: ReadonlySet<string> = new Set()): Promise<StorageSweep | null> {
  if (sweeping) return sweeping;
  const running = (async () => {
    if (!globalThis.navigator?.locks) return null;
    //one tab sweeps at a time
    return navigator.locks.request("exoplanet-storage-sweep", { ifAvailable: true }, async lock => lock ? runSweep(userId, await accountJobs(userId), queued) : null);
  })();
  sweeping = running.finally(() => { sweeping = null; });
  return sweeping;
}

async function runSweep(userId: string, account: readonly Pick<JobRecord, "id" | "state" | "execution">[] | null,
  queued: ReadonlySet<string>): Promise<StorageSweep> {
  const usage = async () => (await navigator.storage?.estimate?.().catch(() => undefined))?.usage ?? null;
  const report: StorageSweep = { beforeBytes: await usage(), afterBytes: null, forgotten: [], slimmed: 0, downloads: 0, folders: 0, caches: [] };
  if (browserDiskAvailable() && globalThis.indexedDB) {
    if (account) await releaseSubmittedOriginals(userId, account).catch(() => {});
    const records = await stored<Saved[]>("readonly", store => store.getAll());
    const states = await stored<(SavedState | DirectoryTransfer | ArchivePrefetch)[]>("readonly", store => store.getAll(), "observation-state");
    const saved = new Map<string, { record?: Saved; state?: SavedState }>();
    for (const record of records) if (record?.job && typeof record.id === "string") saved.set(record.id, { record });
    for (const state of states) {
      const row = state as SavedState;
      if (!row?.job || typeof row.id !== "string" || row.id.includes(":")) continue;
      saved.set(row.id, { ...saved.get(row.id), state: row });
    }
    const jobs: (StoredJob & { generation: string })[] = [];
    for (const [id, { record, state }] of saved) {
      const owner = record?.userId ?? state!.userId;
      const job = state?.userId === owner && state.job ? state.job : record?.job ?? state!.job;
      jobs.push({ id, userId: owner, state: job.state, updatedAt: job.updatedAt, serverMode: job.serverMode, synced: job.synced,
        accountResults: job.accountResults, registered: job.registered, hasSnapshot: Boolean(record?.snapshot || state?.snapshot),
        generation: job.localGeneration ?? id });
    }
    const downloads: StoredDownload[] = [];
    for (const state of states) {
      const id = String(state?.id ?? ""), owner = (state as { userId?: string }).userId;
      if (!owner) continue;
      const generation = id.startsWith(`download:${owner}:`) ? id.slice(`download:${owner}:`.length) : id.startsWith("prefetch:") ? id.slice("prefetch:".length) : null;
      const observation = id.startsWith("download:") ? downloadObservation(id, owner) : generation && generationObservation(generation);
      if (!generation || !observation) continue;
      const current = jobs.find(job => job.id === observation && job.userId === owner);
      const key = (state as { key?: string }).key;
      let updatedAt = (state as { updatedAt?: number }).updatedAt ?? null;
      //old prefetch rows carry no time
      if (!updatedAt && key) updatedAt = await localFolderNewest(key).catch(() => Date.now()) || null;
      //older copy of a live observation
      const stale = Boolean(current && current.generation !== generation);
      downloads.push({ id, userId: owner, observation: stale ? `${observation}:${generation}` : observation, updatedAt });
    }
    const steps = browserStoragePlan({ jobs, downloads, userId, account, queued });
    const forgetting = new Set(steps.filter(step => step.kind === "forget").map(step => `${step.userId}:${step.id}`));
    //keys still named by kept observations
    const liveKeys = recordKeys([...saved.entries()].filter(([id, { record, state }]) => !forgetting.has(`${record?.userId ?? state?.userId}:${id}`))
      .flatMap(([, { record, state }]) => [record, state]));
    //downloads never touch a saved observation's folder
    const savedKeys = recordKeys([...saved.values()].flatMap(({ record, state }) => [record, state]));
    const removeFolder = async (key: string | undefined, protectedKeys = liveKeys) => {
      if (!key || !/^[a-f0-9]{64}$/.test(key) || protectedKeys.has(key)) return;
      await removeLocalObservation(key);
    };
    for (const step of steps) {
      try {
        if (step.kind === "forget") {
          const planned = jobs.find(job => job.id === step.id && job.userId === step.userId);
          const done = await whileClosed(step.userId, step.id, async () => {
            const record = await stored<Saved | undefined>("readonly", store => store.get(step.id));
            const state = await stored<SavedState | undefined>("readonly", store => store.get(step.id), "observation-state");
            const job = state?.job ?? record?.job;
            //changed since planning so keep
            if (job && (job.updatedAt !== planned?.updatedAt || unsavedResults(job))) return false;
            const generations = new Set([step.id, job?.localGeneration ?? step.id]);
            const rows = states.filter(row => {
              const id = String(row?.id ?? "");
              return [...generations].some(generation => id === `download:${step.userId}:${generation}` || id === `prefetch:${generation}`);
            });
            const keys = new Set<string | undefined>([job?.storageKey, record?.source?.key, record?.directory?.key, ...rows.map(row => (row as { key?: string }).key)]);
            for (const generation of generations) keys.add(await localStorageKey(step.userId, generation));
            for (const key of keys) await removeFolder(key);
            await storedTogether(transaction => {
              const stateStore = transaction.objectStore("observation-state");
              //recovered copies keep their own key
              for (const generation of generations) { transaction.objectStore("observations").delete(generation); stateStore.delete(generation); }
              for (const row of rows) stateStore.delete(String(row.id));
            }, "Could not delete browser data. Try again.");
            return true;
          });
          if (done) { report.forgotten.push(`${step.id.slice(0, 8)} ${step.why}`); announceChange(step.userId, step.id); }
        } else if (step.kind === "slim") {
          const done = await whileClosed(step.userId, step.id, async () => {
            const record = await stored<Saved | undefined>("readonly", store => store.get(step.id));
            const state = await stored<SavedState | undefined>("readonly", store => store.get(step.id), "observation-state");
            const job = state?.job ?? record?.job;
            if (!job || job.state !== "succeeded" || !(job.serverMode || job.synced || job.accountResults)) return false;
            await storedTogether(transaction => {
              if (record) observationStore(transaction.objectStore("observations")).put({ id: record.id, userId: record.userId, job: record.job } satisfies Saved);
              if (state) observationStore(transaction.objectStore("observation-state")).put({ id: state.id, userId: state.userId, job: state.job } satisfies SavedState);
            }, "Could not update browser data. Try again.");
            return true;
          });
          if (done) report.slimmed++;
        } else {
          const row = states.find(item => String(item?.id) === step.id) as { key?: string } | undefined;
          const observation = downloads.find(item => item.id === step.id)?.observation.split(":")[0] ?? step.id;
          const done = await whileClosed(step.userId, observation, async () => {
            await removeFolder(row?.key, savedKeys);
            await stored("readwrite", store => store.delete(step.id), "observation-state");
            return true;
          });
          if (done) report.downloads++;
        }
      } catch { /*next sweep retries*/ }
    }
    report.folders = (await removeUnreferencedStorage().catch(() => [])).length;
    await purgeFramePreviews().catch(() => {});
  }
  //drop caches of retired features
  for (const name of await globalThis.caches?.keys().catch(() => []) ?? []) {
    if (!name.startsWith("exoplanet-") || LIVE_CACHES.has(name)) continue;
    if (await caches.delete(name).catch(() => false)) report.caches.push(name);
  }
  report.afterBytes = await usage();
  return report;
}

export async function savedBrowserJobs(userId: string, id?: string): Promise<BrowserJob[]> {
  if (id) {
    const record = await stored<Saved | undefined>("readonly", store => store.get(id));
    if (!record?.job || record.userId !== userId || record.id !== id) return [];
    const state = await stored<SavedState | undefined>("readonly", store => store.get(id), "observation-state");
    return [restoredBrowserJob(state?.userId === userId && state.job?.id === id ? state.job : record.job)];
  }
  //two reads for the whole list
  const records = await stored<Saved[]>("readonly", store => store.index("userId").getAll(userId));
  const states = new Map((await stored<SavedState[]>("readonly", store => store.getAll(), "observation-state"))
    .filter(state => state?.job && state.userId === userId).map(state => [state.id, state]));
  return records.filter(record => record.userId === userId).map(record => restoredBrowserJob(states.get(record.id)?.job ?? record.job));
}

async function validateBrowserUpload(user: BrowserUser, file: File, onDisk: boolean) {
  if (!user.observerCode) throw new Error("Connect your AAVSO observer code first.");
  if (!globalThis.Worker || !globalThis.WebAssembly || !globalThis.indexedDB) throw new Error("Local execution unavailable in this browser. Choose Server.");
  if (!/\.(zip|txt)$/i.test(file.name) || !file.size) throw new Error("Choose a ZIP or EXOTIC report.");
  const archive = await checkBrowserArchive(file);
  if (archive !== "fits") throw new Error(archive === "too-large"
    ? "This ZIP expands beyond the browser's 768 MiB limit. Choose Server to inspect the original file."
    : "This ZIP needs server inspection. Choose Server to inspect the original file.");
  const expanded = await browserArchiveSize(file);
  await checkBrowserStorage(onDisk ? 0 : file.size, typeof expanded === "number" ? expanded : file.size);
}

//save file before leaving the site
export async function stageBrowserUpload(user: BrowserUser, file: File, imported?: { id: string; receipt: string; source?: LocalSource; preparedOnly?: boolean }, onProgress?: (percent: number) => void) {
  await validateBrowserUpload(user, file, Boolean(imported?.source));
  const now = new Date().toISOString();
  const job: BrowserJob = { id: imported?.id ?? crypto.randomUUID(), attempt: crypto.randomUUID(), recoveryKey: randomKey(),
    sourceName: file.name, sourceSize: file.size, checksumSha256: null, state: "queued", progress: 0,
    message: "Inspecting observation", target: null, telescope: null, observedAt: null, frameCount: null,
    artifacts: [], quality: null, submission: null, error: null, createdAt: now, updatedAt: now,
    synced: false, registered: false, syncError: "", sequence: 0, pendingInspection: true,
    ...(imported ? { adoptReceipt: imported.receipt, preparedOnly: imported.preparedOnly,
      ...(imported.preparedOnly ? {preparedAt:Date.now()} : {}) } : {}) };
  const existing = await stored<Saved | undefined>("readonly", store => store.get(job.id));
  if (existing) throw new Error("Observation already saved. Open its existing workspace.");
  let source = imported?.source;
  if (browserDiskAvailable()) {
    const generation = currentGeneration(job.id);
    if (generation !== job.id) job.localGeneration = generation;
    job.storageKey = await localStorageKey(user.id, generation);
    let reported = -1;
    source ??= await writeLocalSource(job.storageKey, file.name, file.stream(), file.size, undefined, undefined, false, onProgress ? received => {
      const percent = Math.min(100, Math.floor(100 * received / file.size));
      if (reported !== percent) { reported = percent; onProgress(percent); }
    } : undefined);
  }
  try {
    await stored("readwrite", store => store.add({ id: job.id, userId: user.id, job,
      ...(source ? { source } : { file }) } satisfies Saved));
  } catch (error) { if (source && !imported?.source) await removeLocalSource(source).catch(() => {}); throw error; }
  //lists show saved upload right away
  if (!job.preparedOnly && globalThis.BroadcastChannel) {
    const channel = new BroadcastChannel(`exoplanet-browser-control:${user.id}`);
    channel.postMessage({ type: "changed", id: job.id }); channel.close();
  }
  return job;
}

//cancel in tab holding the lock
export async function requestBrowserStop(userId: string, id: string): Promise<boolean> {
  if (!globalThis.BroadcastChannel) return false;
  const channel = new BroadcastChannel(`exoplanet-browser-control:${userId}`);
  const request = crypto.randomUUID();
  let timeout: ReturnType<typeof setTimeout> | undefined;
  try {
    return await new Promise<boolean>((resolve, reject) => {
      timeout = setTimeout(() => resolve(false), 5000);
      channel.onmessage = ({ data }) => {
        if (data?.request !== request || data.id !== id) return;
        if (data.type === "stop-pending") {
          clearTimeout(timeout);
          timeout = setTimeout(() => reject(new Error("Stop not confirmed. Check the running tab.")), 60_000);
          return;
        }
        if (data.type !== "stop-result") return;
        clearTimeout(timeout);
        if (data.error) reject(new Error(data.error)); else resolve(true);
      };
      channel.postMessage({ type: "stop", id, request });
    });
  } finally { clearTimeout(timeout); channel.close(); }
}

//ask owning tab to release locks
export class BrowserControlUnavailable extends Error {}
async function requestBrowserControl(userId: string, id: string, requester: string, signal: AbortSignal): Promise<void> {
  if (!globalThis.BroadcastChannel) throw new BrowserControlUnavailable("Recover the saved observation in this tab.");
  const channel = new BroadcastChannel(`exoplanet-browser-control:${userId}`);
  const request = crypto.randomUUID();
  let timeout: ReturnType<typeof setTimeout> | undefined;
  let abort: (() => void) | undefined;
  try {
    await new Promise<void>((resolve, reject) => {
      const expired = () => reject(new BrowserControlUnavailable("The other tab did not respond."));
      timeout = setTimeout(expired, 5000);
      abort = () => reject(signal.reason);
      signal.addEventListener("abort", abort, {once:true});
      channel.onmessage = ({data}) => {
        if (data?.request !== request || data.id !== id) return;
        if (data.type === "control-pending") { clearTimeout(timeout); timeout = setTimeout(expired, 60_000); }
        if (data.type === "control-result") {
          if (data.error) reject(new Error(data.error)); else resolve();
        }
      };
      channel.postMessage({type:"take-control", id, request, requester});
    });
  } finally {
    clearTimeout(timeout); channel.close();
    if (abort) signal.removeEventListener("abort", abort);
  }
}

export class BrowserWorkspace {
  //plate solve leaves execution choice stable
  executionLocation(id: string): "browser" | "server" { return !this.importing.has(id) && this.jobs.get(id)?.serverMode ? "server" : "browser"; }
  readonly network = globalThis.fetch.bind(globalThis);
  readonly jobs = new Map<string, BrowserJob>();
  readonly files = new Map<string, File>();
  private sources = new Map<string, LocalSource>();
  private directories = new Map<string, LocalDirectory>();
  readonly urls = new Map<string, string>();
  private snapshots = new Map<string, Blob>();
  private cache = new Map<string, unknown>();
  private framePreloads = new Map<string, number>();
  private framePreload: object | null = null;
  private quickLooks = new Map<string, unknown>();
  private previewUpdate = new AbortController();
  private worker: Worker | null = null;
  private warmedFor: { id: string; playback: boolean } | null = null;
  private downloadFrameWork: Promise<void> | null = null;
  private warmedSources = new Set<string>();
  private warming: Promise<void> | null = null;
  private archivePreparation: { id: string; controller: AbortController; promise: Promise<void>; staged: Promise<void>; release: (() => void) | null } | null = null;
  private startupTimer: ReturnType<typeof setTimeout> | null = null;
  private startupMessage: string | null = null;
  private mounted: string | null = null;
  private inspected: string | null = null;
  private mounting: { id: string; promise: Promise<void> } | null = null;
  private pending = new Map<number, { jobId: string; resolve: (value: unknown) => void; reject: (error: Error) => void }>();
  private serial = 0;
  private operation = 0;
  private activeId: string | null = null;
  private operationFinished = new AbortController();
  private get active() { return this.activeId; }
  private set active(id: string | null) {
    const previous = this.activeId;
    this.activeId = id;
    if (previous && previous !== id) {
      const finished = this.operationFinished;
      this.operationFinished = new AbortController();
      finished.abort();
    }
  }
  private transferring: string | null = null;
  private backgroundAnalysis: { jobId: string; key: string; ready: Promise<void> } | null = null;
  private preparation: { jobId: string; revision: string; runner: BrowserFramePreparation; done: Promise<void> } | null = null;
  private registering = new Map<string, Promise<void>>();
  private artifactLoads = new Map<string, Promise<void>>();
  private importing = new Map<string, AbortController>();
  private importSettled = new Map<string, Promise<void>>();
  private archivePrefetch: {id: string; controller: AbortController; promise: Promise<void>; recentOnly: boolean} | null = null;
  private localPlates = new Map<string, LocalPlateSolve>();
  private plateOperations = new Map<string, Promise<Json>>();
  private plateCancellations = new Map<string, Set<AbortController>>();
  private syncing = new Set<string>();
  private idleReports = new WeakMap<BrowserJob, { body: string; at: number }>();
  private resultUploads = new Map<string, Promise<void>>();
  private deviceId = "";
  private checkpointing: Promise<void> = Promise.resolve();
  //observations being deleted must not be rewritten
  private deleting = new Set<string>();
  private releaseLocks: (() => void)[] = [];
  private lockAbort = new AbortController();
  private controlChannel: BroadcastChannel | null = null;
  private statusTimer: ReturnType<typeof setInterval> | null = null;
  private workerURL = workerUrl;
  private disposed = false;
  private readonly instanceId = crypto.randomUUID();
  private ownsWorkspaceLock = false;
  private grantControl!: () => void;
  private readonly controlGranted = new Promise<void>(resolve => { this.grantControl = resolve; });
  private handingOff: Promise<void> | null = null;
  private takingControl: Promise<void> | null = null;
  private generation: string | null = null;
  private readonly generationChanged = (event: StorageEvent) => {
    if (event.key === generationKey(this.observationId ?? "")) this.hasControl();
  };
  controlTransferred = false;
  waitingForLock = false;
  message = "Opening browser storage…";
  onChange = () => {};

  isBusy(id: string) {
    return this.importing.has(id) || this.active === id || this.transferring === id || this.mounting?.id === id || [...this.cache.entries()].some(([key, value]) =>
      key.startsWith(`${id}/plate:`) && ["queued", "uploading", "solving"].includes(String((value as Json)?.state)));
  }

  //let review status outlive inspection
  canRelease(id: string) {
    return !this.isBusy(id) && !(this.syncing.has(id) && this.jobs.get(id)?.state === "ready");
  }

  constructor(readonly user: BrowserUser, readonly observationId?: string) { watchUncaughtProblems(); }

  private hasControl() {
    if (!this.disposed && this.observationId && this.generation !== null && currentGeneration(this.observationId) !== this.generation) {
      this.controlTransferred = true; this.message = "Control moved to another tab.";
      this.dispose(); this.onChange();
    }
    return !this.disposed;
  }

  private async recoverSavedObservation() {
    const id = this.observationId!;
    this.message = "Recovering saved observation…"; this.onChange();
    const generation = `recovered:${id}:${crypto.randomUUID()}`;
    const recoveryTicket = `exoplanet-browser-recovery:${id}`;
    setStoredItem(recoveryTicket, generation, id);
    const record = await stored<Saved | undefined>("readonly", store => store.get(id));
    if (record?.userId !== this.user.id) {
      //reopen server source for frozen tabs
      this.lockAbort.signal.throwIfAborted();
      if (localStorage.getItem(recoveryTicket) !== generation) throw new Error("Control moved to another tab.");
      setStoredItem(generationKey(id), generation, id);
      return;
    }
    const state = await stored<SavedState | undefined>("readonly", store => store.get(id), "observation-state");
    const saved = state?.userId === this.user.id ? state : record;
    const storageKey = browserDiskAvailable() ? await localStorageKey(this.user.id, generation) : undefined;
    const job: BrowserJob = { ...restoredBrowserJob(saved.job), localGeneration: generation, storageKey };
    if (!job.serverMode && !job.preparedOnly) Object.assign(job, {
      previousAttempt: job.attempt, attempt: crypto.randomUUID(), registered: false, takeControl: true, sequence: 0, synced: false,
    });
    if (!job.serverMode && job.state !== "succeeded" && !job.pendingInspection && job.metadata) {
      Object.assign(job, { state: "ready", progress: 18, error: null, message: "Ready for review" });
    }
    const recovered: Saved = { id, userId: this.user.id, job, snapshot: saved.snapshot, ...(record.file ? { file: record.file } : {}) };
    try {
      const copy = async (source: LocalSource) => {
        const file = await readLocalSource(source);
        return writeLocalSource(storageKey!, source.name, file.stream(), source.size, this.lockAbort.signal, source.sha256);
      };
      if (record.source) recovered.source = await copy(record.source);
      if (record.directory) {
        const files: LocalSource[] = [];
        for (const source of record.directory.files) files.push(await copy(source));
        recovered.directory = { ...record.directory, key: storageKey!, files };
      }
      this.lockAbort.signal.throwIfAborted();
      //commit saved copy before publishing pointer
      await replaceOriginal(recovered);
      this.lockAbort.signal.throwIfAborted();
      if (localStorage.getItem(recoveryTicket) !== generation) throw new Error("Control moved to another tab.");
      setStoredItem(generationKey(id), generation, id);
      //old copy goes once replaced
      const previous = saved.job.storageKey;
      if (previous && previous !== storageKey && saved.job.state !== "succeeded") void removeLocalObservation(previous).catch(() => {});
    } catch (error) {
      if (storageKey) await removeLocalObservation(storageKey).catch(() => {});
      throw error;
    }
  }

  private async lock(name: string, mode: LockMode, unavailable: string, waitForLock: boolean, steal = false) {
    if (!navigator.locks) return;
    await new Promise<void>((resolve, reject) => {
      let granted = false;
      const failed = (error: unknown) => {
        if (granted && !this.disposed) {
          this.controlTransferred = true; this.message = "Control moved to another tab.";
          this.dispose(); this.onChange();
        }
        reject(error);
      };
      const hold = async (lock: Lock | null): Promise<void> => {
        if (this.disposed) { reject(new Error("Browser workspace closed")); return; }
        if (!lock) {
          if (!waitForLock) { reject(new Error(unavailable)); return; }
          this.waitingForLock = true;
          this.message = "This observation is open in another tab.";
          this.onChange();
          //queue opening until closed tab releases locks
          void navigator.locks.request(name, { mode, signal: this.lockAbort.signal }, hold).catch(failed);
          return;
        }
        this.waitingForLock = false;
        granted = true;
        await new Promise<void>(release => { this.releaseLocks.push(release); resolve(); });
      };
      void navigator.locks.request(name, steal ? { mode, steal: true } : { mode, ifAvailable: true }, hold).catch(failed);
    });
  }

  async initialize({ waitForLock = true, forceControl = false, recoveryPrepared = false }: { waitForLock?: boolean; forceControl?: boolean; recoveryPrepared?: boolean } = {}): Promise<void> {
    if (!this.user.observerCode) throw new Error("Connect your AAVSO observer code in account settings first.");
    if (!globalThis.Worker || !globalThis.WebAssembly || !globalThis.indexedDB) throw new Error("Local execution unavailable in this browser. Choose Server.");
    if (forceControl && !recoveryPrepared) {
      if (!this.observationId || !navigator.locks) throw new Error("This browser cannot recover observation control.");
      //skip waiting on other recovery locks
      await this.recoverSavedObservation();
      return this.initialize({ waitForLock, forceControl, recoveryPrepared: true });
    }
    if (typeof __BROWSER_WORKER_URL__ === "undefined") {
      const bootstrap = await readApiResponse<{ worker: string }>(await this.network("/browser/bootstrap.json", { cache: "no-store", signal: AbortSignal.timeout(45_000) }), "Could not load the browser science runtime");
      if (!/^\/browser\/worker-[a-f0-9]{16}\.js$/.test(bootstrap.worker)) throw new Error("The browser science runtime needs an update. Reload this observation.");
      this.workerURL = bootstrap.worker;
    }
    if (this.disposed) throw new Error("Browser workspace closed");
    this.generation = this.observationId ? currentGeneration(this.observationId) : null;
    globalThis.addEventListener?.("storage", this.generationChanged);
    this.listenForStop();
    //older runtimes still take exclusive gate
    try {
      if (!this.generation?.startsWith("recovered:")) await this.lock(`exoplanet-browser:${this.user.id}`, this.observationId ? "shared" : "exclusive",
        "An older browser workspace is open. Close it after its run finishes.", waitForLock);
      if (this.observationId) await this.lock(`exoplanet-browser:${this.user.id}:${this.observationId}`, "exclusive",
        "This observation is already open in another tab.", waitForLock, forceControl);
    } catch (error) { this.dispose(); throw error; }
    if (!this.hasControl()) throw new Error("Browser workspace closed");
    this.ownsWorkspaceLock = true; this.grantControl();
    const blocked = () => {
      if (!this.disposed) { this.message = "Close older workspace tabs to update browser storage."; this.onChange(); }
    };
    //controllers own one observation only
    const id = this.observationId;
    const records = id
      ? [await stored<Saved | undefined>("readonly", store => store.get(id), "observations", blocked)]
          .filter((item): item is Saved => Boolean(item?.job && item.job.id === id))
      : await stored<Saved[]>("readonly", store => store.index("userId").getAll(this.user.id), "observations", blocked);
    for (const record of records.filter(item => item.userId === this.user.id && (!this.observationId || item.id === this.observationId))) {
      const state = await stored<SavedState | undefined>("readonly", store => store.get(record.id), "observation-state");
      const saved = state?.userId === this.user.id ? state : record;
      const job = restoredBrowserJob(saved.job);
      //reload for fresh worker then retry
      if (this.observationId === job.id && !job.serverMode && job.state === "failed" && job.progress < 18
        && !job.artifacts?.length && !job.originalsReleased && (scienceRuntimeNeedsReload(job.error ?? "") || WORKER_STOPPED.test(job.error ?? ""))
        && (record.file || record.source || record.directory)) {
        Object.assign(job, { state: "queued", pendingInspection: true, error: null, progress: 0, message: "Loading scientific libraries…" });
      }
      //page has current files so offer retry
      if (job.state === "failed" && scienceRuntimeNeedsReload(job.error ?? "")) {
        job.message = "Browser science stopped";
        job.error = "The site was updated while this observation was open. Try again to restore it.";
      }
      if (job.preparedOnly && ["running", "queued"].includes(job.state)) {
        job.state = "queued"; job.pendingInspection = true;
      } else if (!job.serverMode && ["running", "queued"].includes(job.state) && !job.pendingInspection) {
        job.state = "failed"; job.message = "Browser run interrupted";
        job.error = "The tab closed during computation. Retry to restore the observation.";
      }
      if (job.state === "failed" && this.observationId === job.id) reportClientProblem({ kind: "restored-failed", message: job.message,
        detail: job.error ?? "", jobId: job.id, build: this.workerURL, log: (job.logTail ?? "").slice(-2000), context: { progress: job.progress } });
      this.jobs.set(job.id, job);
      if (record.file) this.files.set(job.id, record.file);
      if (record.source) this.sources.set(job.id, record.source);
      if (record.directory) this.directories.set(job.id, record.directory);
      if (saved.snapshot) this.snapshots.set(job.id, saved.snapshot);
    }
    const key = `exoplanet-browser-device:${this.user.id}`;
    if (this.disposed) throw new Error("Browser workspace closed");
    const identify = () => {
      const saved = localStorage.getItem(key);
      this.deviceId = saved || crypto.randomUUID();
      if (!saved) setStoredItem(key, this.deviceId, this.observationId ?? undefined);
    };
    //two first runs can start together
    if (navigator.locks) await navigator.locks.request(key, identify); else identify();
    if (!this.hasControl()) throw new Error("Browser workspace closed");
    //fence old attempt before recovered compute
    for (const job of this.jobs.values()) if (job.takeControl && job.checksumSha256) await this.register(job);
    this.listenForStop();
    this.message = "Ready";
    this.statusTimer = setInterval(() => {
      if (!this.hasControl()) return;
      for (const job of this.jobs.values()) {
        if (job.serverMode || job.preparedOnly) continue;
        //retry registration and heartbeats after outages
        if (!job.synced && (job.registered || job.checksumSha256) && this.heartbeatDue(job)) void this.syncStatus(job);
        //offer unsaved results again while tab open
        if (job.state === "succeeded" && !job.synced && !job.accountResults && !this.finishing.has(job.id) && !this.active) void this.saveFinished(job);
        //keep activity current after review unmounts
        for (const [key, value] of this.cache) {
          if (key.startsWith(`${job.id}/plate:`) && !this.plateOperations.has(key)
            && ["queued", "uploading", "solving"].includes(String((value as Json)?.state))) {
            void this.plateSolve(job, "GET", JSON.parse(key.slice(`${job.id}/plate:`.length)))
              .then(() => this.onChange(), () => {});
          }
        }
      }
    }, 10_000);
    this.onChange();
  }

  private listenForStop() {
    if (!globalThis.BroadcastChannel || this.controlChannel) return;
    const channel = new BroadcastChannel(`exoplanet-browser-control:${this.user.id}`);
    this.controlChannel = channel;
    channel.onmessage = ({ data }) => {
      if (data?.type === "take-control" && typeof data.id === "string" && typeof data.request === "string"
        && typeof data.requester === "string" && data.requester !== this.instanceId && !this.disposed
        && (!this.observationId || this.observationId === data.id)) {
        const reply = (result: Json) => {
          //dispose releases lock and closes listener
          const response = new BroadcastChannel(`exoplanet-browser-control:${this.user.id}`);
          response.postMessage({id:data.id, request:data.request, ...result}); response.close();
        };
        if (this.takingControl && !this.ownsWorkspaceLock) return;
        const owner = this.ownsWorkspaceLock;
        if (owner) reply({type:"control-pending"});
        void this.relinquishControl(data.id).then(
          () => { if (owner) reply({type:"control-result"}); },
          error => { if (owner) reply({type:"control-result", error:detail(error)}); });
        return;
      }
      if (this.disposed || data?.type !== "stop" || typeof data.request !== "string" || typeof data.id !== "string"
        || !this.jobs.has(data.id) || this.jobs.get(data.id)?.serverMode) return;
      const reply = (result: Json) => {
        if (this.controlChannel === channel) channel.postMessage({ id: data.id, request: data.request, ...result });
      };
      reply({ type: "stop-pending" });
      void this.cancel(data.id).then(
        () => reply({ type: "stop-result" }),
        error => reply({ type: "stop-result", error: detail(error) }));
    };
  }

  takeControl(): Promise<void> {
    if (this.takingControl) return this.takingControl;
    this.takingControl = this.acquireControl().finally(() => { this.takingControl = null; });
    return this.takingControl;
  }

  private async acquireControl() {
    if (this.disposed || !this.observationId) throw new Error("Reopen this observation to take control.");
    if (this.ownsWorkspaceLock) return;
    const controller = new AbortController();
    const closed = () => controller.abort(new Error("Browser workspace closed"));
    this.lockAbort.signal.addEventListener("abort", closed, {once:true});
    let timeout: ReturnType<typeof setTimeout> | undefined;
    try {
      await Promise.race([
        this.controlGranted,
        requestBrowserControl(this.user.id, this.observationId, this.instanceId, controller.signal)
          .then(() => Promise.race([this.controlGranted, new Promise<never>((_, reject) => {
            timeout = setTimeout(() => reject(new BrowserControlUnavailable("The other tab has not released this observation.")), 10_000);
          })])),
      ]);
    } finally { clearTimeout(timeout); controller.abort(); this.lockAbort.signal.removeEventListener("abort", closed); }
  }

  private relinquishControl(id: string): Promise<void> {
    if (this.handingOff) return this.handingOff;
    this.handingOff = (async () => {
      if (this.active && this.active !== id) throw new Error("Another observation is computing in that tab. Stop it before transferring control.");
      if (this.ownsWorkspaceLock) {
        await this.cancelPrefetch();
        const opening = this.importSettled.get(id);
        if (opening) { this.importing.get(id)?.abort(); await opening; }
        const job = this.jobs.get(id);
        if (this.backgroundAnalysis?.jobId === id) await this.stopAnalysis(id);
        if (job && !job.serverMode) {
          if (job.state !== "succeeded" && (this.isBusy(id) || this.pending.size || ["running", "queued"].includes(job.state))) {
            await this.cancel(id, {preserveReview:job.state === "ready"});
          } else {
            if (this.worker && this.mounted === id) await this.checkpoint(job);
            await this.save(job);
          }
        }
        await this.checkpointing;
      }
      this.controlTransferred = true;
      this.message = "Control moved to another tab.";
      this.dispose(); this.onChange();
    })().catch(error => { this.handingOff = null; throw error; });
    return this.handingOff;
  }

  dispose() {
    this.disposed = true;
    this.operationFinished.abort();
    globalThis.removeEventListener?.("storage", this.generationChanged);
    this.lockAbort.abort(new Error("Browser workspace closed"));
    this.operation++;
    for (const controller of this.importing.values()) controller.abort();
    this.archivePrefetch?.controller.abort();
    this.archivePreparation?.controller.abort();
    for (const controllers of this.plateCancellations.values()) for (const controller of controllers) controller.abort();
    this.controlChannel?.close(); this.controlChannel = null;
    this.stopWorker();
    for (const release of this.releaseLocks.splice(0)) release();
    if (this.statusTimer) clearInterval(this.statusTimer);
    for (const url of this.urls.values()) URL.revokeObjectURL(url);
  }

  private save(job: BrowserJob) {
    if (!this.hasControl()) return Promise.resolve();
    //keep original file record stable
    const record: SavedState = { id: job.id, userId: this.user.id, job: structuredClone(job), snapshot: this.snapshots.get(job.id) };
    this.checkpointing = this.checkpointing.catch(() => {}).then(async () => {
      if (this.hasControl() && this.jobs.has(job.id) && !this.deleting.has(job.id)) {
        await stored("readwrite", store => store.put(record), "observation-state");
        this.controlChannel?.postMessage({ type: "changed", id: job.id });
      }
    });
    return this.checkpointing;
  }

  //throttle progress notices to four per second
  private progressNotice: ReturnType<typeof setTimeout> | null = null;
  private progressNotified = 0;
  private progressChanged() {
    const wait = PROGRESS_NOTICE_MS - (Date.now() - this.progressNotified);
    //hidden tabs may delay timers
    if (wait <= 0) {
      if (this.progressNotice) clearTimeout(this.progressNotice);
      this.progressNotice = null;
      this.progressNotified = Date.now(); this.onChange(); return;
    }
    if (this.progressNotice) return;
    this.progressNotice = setTimeout(() => { this.progressNotice = null; this.progressNotified = Date.now(); this.onChange(); }, wait);
  }

  private changed(job: BrowserJob, changes: Partial<BrowserJob>) {
    if (changes.state === "failed" && job.state !== "failed") {
      reportClientProblem({ kind: "local-failed", jobId: job.id, message: changes.message ?? job.message ?? "", detail: changes.error ?? job.error ?? "",
        log: (job.logTail ?? "").slice(-4000), build: this.workerURL,
        context: { progress: job.progress, previousState: job.state, source: job.sourceName, worker: Boolean(this.worker), pending: this.pending.size, mounted: this.mounted === job.id } });
    }
    if (changes.message) this.message = changes.message;
    Object.assign(job, changes, { updatedAt: new Date().toISOString() }); this.onChange();
  }

  private stopWorker(error = new Error("Browser computation stopped")) {
    this.warmedFor = null; this.warming = null; this.warmedSources.clear();
    this.startupMessage = null;
    this.preparation?.runner.cancel(); this.preparation = null;
    if (this.startupTimer) clearTimeout(this.startupTimer);
    this.startupTimer = null;
    if (this.progressNotice) { clearTimeout(this.progressNotice); this.progressNotice = null; }
    if (this.reductionPreparation) { clearTimeout(this.reductionPreparation); this.reductionPreparation = null; }
    this.reductionPrepared = null;
    this.worker?.terminate(); this.worker = null; this.mounted = null; this.inspected = null;
    for (const promise of this.pending.values()) promise.reject(error);
    this.pending.clear();
  }

  //reload after saving failure on old page
  private reloadOutdatedPage() {
    setTimeout(() => { if (!this.disposed) reloadForUpdateOnce(); }, 1500);
  }

  private recordFailure(jobId: string, error: string, stopped = false, sourceUnavailable = false) {
    const job = this.jobs.get(jobId); if (!job) return;
    this.changed(job, { logTail: ((job.logTail || "") + error + "\n").slice(-16000),
      ...(stopped && job.state !== "succeeded" ? { state: "failed", message: "Browser science stopped", error, sourceUnavailable } : {}) });
    void this.save(job).catch(() => {});
  }

  private async stopAnalysis(jobId: string, key?: string, signal?: AbortSignal | null) {
    signal?.throwIfAborted();
    const analysis = this.backgroundAnalysis;
    if (!analysis || analysis.jobId !== jobId || key && analysis.key !== key) return;
    await analysis.ready;
    signal?.throwIfAborted();
    if (this.backgroundAnalysis !== analysis) return;
    //restore checkpoint without discarding user selections
    this.operation++; this.stopWorker(); this.active = null; this.backgroundAnalysis = null;
    this.cache.set(analysis.key, { ...(this.cache.get(analysis.key) as Json), state: "cancelled", message: "Comparison check stopped" });
    this.onChange();
  }

  private rpc<T>(command: string, job: Pick<BrowserJob, "id">, body: Json = {}, transfer: Transferable[] = []): Promise<T> {
    if (!this.hasControl()) return Promise.reject(new Error("Browser workspace closed"));
    if (this.active && this.preparation) { this.preparation.runner.cancel(); this.preparation = null; }
    if (!this.worker) {
      const worker = new Worker(this.workerURL);
      this.worker = worker;
      let answered = false;
      const stopped = (message: string, advice = " Retry to restore the observation.") => {
        if (this.worker !== worker) return;
        reportClientProblem({ kind: "worker-stopped", message, build: this.workerURL, jobId: this.active ?? undefined,
          context: { answered, pending: this.pending.size, active: Boolean(this.active) } });
        const error = new Error(`${message}${advice}`);
        for (const id of new Set([...this.pending.values()].map(pending => pending.jobId))) this.recordFailure(id, error.message, true);
        this.stopWorker(error);
      };
      worker.onerror = event => {
        if (event.message || answered) { stopped(`The browser science worker stopped${event.message ? `: ${event.message}.` : "."}`); return; }
        //missing worker file after update needs reload
        void fetch(this.workerURL, { method: "HEAD", cache: "no-store" }).then(response => response.status === 404 || response.status === 410, () => false)
          .then(missing => {
            if (!missing) { stopped("The browser science worker could not start."); return; }
            stopped(WORKER_REPLACED, "");
            this.reloadOutdatedPage();
          });
      };
      worker.onmessageerror = () => stopped("The scientific runtime response could not be read.");
      //only bound startup not long operations
      const startupProgress = () => {
        if (this.startupTimer) clearTimeout(this.startupTimer);
        this.startupTimer = setTimeout(() => stopped("The scientific runtime timed out waiting for startup progress."), 180_000);
      };
      startupProgress();
      worker.onmessage = ({ data }: MessageEvent<Reply>) => {
        answered = true;
        if (this.worker !== worker) return;
        if (data.event === "startup-activity") {
          if (this.startupTimer) startupProgress();
          return;
        }
        if (data.event === "ready" || data.id !== undefined) {
          if (this.startupTimer) clearTimeout(this.startupTimer);
          this.startupTimer = null;
          this.startupMessage = null;
        }
        if (data.event) {
          if (this.startupTimer && data.message && data.message !== this.startupMessage) {
            this.startupMessage = data.message;
            startupProgress();
          }
          const current = this.active ? this.jobs.get(this.active) : null;
          //keep transfer count shown during startup
          if (data.message && (this.active || !this.importing.size)) this.message = data.message;
          const analysis = this.backgroundAnalysis;
          const analysisStatus = analysis ? this.cache.get(analysis.key) as Json | undefined : undefined;
          if (current && analysis?.jobId === current.id && analysisStatus?.phase !== "saving"
            && (analysisStatus?.state === "queued" || analysisStatus?.state === "solving")) {
            this.cache.set(analysis.key, { ...analysisStatus, state: "solving",
              ...(data.message ? { message: data.message } : {}),
              ...(analysisStatus.phase === "checking" && data.completed !== undefined ? { completed_frames: data.completed } : {}),
              ...(analysisStatus.phase === "checking" && data.total !== undefined ? { total_frames: data.total } : {}) });
          }
          for (const plate of this.localPlates.values()) {
            if (current?.id === plate.jobId && plate.generation === this.operation && !plate.controller.signal.aborted) {
              this.plateProgress(plate, data.message, data.log);
            }
          }
          if (current && data.quickLook) {
            this.quickLooks.set(current.id, data.quickLook);
            const previous = this.previewUpdate;
            this.previewUpdate = new AbortController();
            previous.abort();
          }
          if (current) Object.assign(current, { ...(data.message ? { message: data.message } : {}),
            ...(data.progress !== undefined ? { progress: data.progress } : {}),
            ...(data.log ? { logTail: ((current.logTail || "") + data.log + "\n").slice(-16000) } : {}), updatedAt: new Date().toISOString() });
          this.progressChanged(); return;
        }
        const pending = data.id === undefined ? null : this.pending.get(data.id);
        if (!pending) return;
        if (data.error) {
          this.recordFailure(pending.jobId, data.error, data.fatal || data.sourceUnavailable, data.sourceUnavailable);
          const error = new Error(data.error);
          if (scienceRuntimeNeedsReload(data.error)) this.reloadOutdatedPage();
          if (data.fatal || data.sourceUnavailable) { this.stopWorker(error); return; }
        }
        this.pending.delete(data.id!);
        if (data.error) pending.reject(new Error(data.error)); else pending.resolve(data.result);
      };
    }
    const id = ++this.serial;
    return new Promise<T>((resolve, reject) => {
      this.pending.set(id, { jobId: job.id, resolve: value => resolve(value as T), reject });
      try { this.worker!.postMessage({ ...body, id, command, jobId: job.id, origin: location.origin }, transfer); }
      catch (error) { this.pending.delete(id); reject(new Error(detail(error))); }
    });
  }

  private mount(job: BrowserJob, restoreDataset = job.state !== "succeeded", signal?: AbortSignal | null): Promise<void> {
    signal?.throwIfAborted();
    if (["failed", "cancelled"].includes(job.state)) return Promise.reject(new Error("Restore this observation before opening its review or reconnect the original file."));
    const needsDataset = restoreDataset && !job.sourceName.toLowerCase().endsWith(".txt");
    if (job.originalsReleased && (needsDataset || job.accountResults)) return Promise.reject(new Error(originalsReleasedMessage));
    if (this.mounted === job.id && (!needsDataset || this.inspected === job.id)) return Promise.resolve();
    if (this.mounting?.id === job.id) return this.mounting.promise.then(() => this.mount(job, restoreDataset, signal));
    if (this.mounting) return Promise.reject(new Error("Another browser observation is opening. Wait a moment and retry."));
    if (this.active && this.active !== job.id) throw new Error("Wait for the active browser calculation to finish or stop it.");
    const promise = (async () => {
      if (this.mounted !== job.id) {
        if (this.worker && this.warmedFor?.id !== job.id) this.stopWorker();
        this.warmedFor = null;
        if (job.originalsReleased) {
          await this.rpc("mount", job, { storageKey: job.storageKey, resultsOnly: true, snapshot: this.snapshots.get(job.id) });
        } else {
          const directory = this.directories.get(job.id);
          let directoryFiles: File[] | undefined;
          try {
            if (this.sources.has(job.id)) this.files.set(job.id, await readLocalSource(this.sources.get(job.id)!));
            if (directory) {
              this.message = `Reading ${directory.files.length.toLocaleString()} saved frames`; this.onChange();
              directoryFiles = await Promise.all(directory.files.map(readLocalSource));
            }
          } catch (error) {
            if (error instanceof LocalSourceUnavailable && !signal?.aborted && this.hasControl() && this.jobs.get(job.id) === job
              && job.state !== "cancelled" && job.state !== "succeeded") this.recordFailure(job.id, detail(error), true, true);
            throw error;
          }
          signal?.throwIfAborted();
          const mounted = await this.rpc<true | { inspected: true }>("mount", job, { file: this.files.get(job.id), storageKey: job.storageKey,
            directory: directory?.descriptor, directoryFiles,
            //sha256 per frame checked against manifest
            directoryHashes: directory?.files.map(file => file.sha256 ?? null),
            expectedSha256: job.checksumSha256,
            report: job.sourceName.toLowerCase().endsWith(".txt"), snapshot: this.snapshots.get(job.id) });
          if (typeof mounted === "object" && mounted?.inspected === true) this.inspected = job.id;
        }
        signal?.throwIfAborted();
        this.mounted = job.id;
      }
      //mounted zip gives bytes and inspection
      if (needsDataset && this.inspected !== job.id) {
        await this.rpc("inspect", job, { observerCode: this.user.observerCode, restore: this.snapshots.has(job.id) });
        signal?.throwIfAborted();
        this.inspected = job.id;
      }
    })().finally(() => { if (this.mounting?.promise === promise) { this.mounting = null; this.onChange(); } });
    this.mounting = { id: job.id, promise }; this.onChange();
    return promise;
  }

  //preload exotic tools while review is open
  private reductionPrepared: Worker | null = null;
  private reductionPreparation: ReturnType<typeof setTimeout> | null = null;
  private prepareReductionWhenIdle(job: BrowserJob, checks = 0) {
    if (this.reductionPreparation) clearTimeout(this.reductionPreparation);
    this.reductionPreparation = null;
    if (job.state !== "ready" || job.preparedOnly || this.reductionPrepared === this.worker
      || job.sourceName.toLowerCase().endsWith(".txt") || checks * REDUCTION_PREPARATION_IDLE_MS > 600_000) return;
    this.reductionPreparation = setTimeout(() => {
      this.reductionPreparation = null;
      const worker = this.worker;
      if (!worker || this.mounted !== job.id || job.state !== "ready" || this.reductionPrepared === worker || !this.hasControl()) return;
      //wait until viewing and solving go quiet
      if (this.active || this.pending.size || this.mounting || this.backgroundAnalysis || this.preparation || this.plateOperations.size) {
        this.prepareReductionWhenIdle(job, checks + 1); return;
      }
      this.reductionPrepared = worker;
      void this.rpc("prepare-reduce", job).catch(() => { if (this.reductionPrepared === worker) this.reductionPrepared = null; });
    }, REDUCTION_PREPARATION_IDLE_MS);
  }

  private async checkpoint(job: BrowserJob) {
    const data = await this.rpc<Uint8Array<ArrayBuffer>>("snapshot", job);
    this.snapshots.set(job.id, new Blob([data], { type: "application/zip" }));
    await this.save(job);
  }

  async upload(file: File) {
    if (this.observationId) throw new Error("Choose a new observation from Observations.");
    if (this.active) throw new Error("Stop the active browser operation before choosing another observation.");
    const job = await stageBrowserUpload(this.user, file);
    this.files.set(job.id, file); this.jobs.set(job.id, job);
    this.onChange(); void this.inspect(job);
    return job;
  }

  startStaged(job: BrowserJob) {
    if (job.preparedOnly) {
      job.preparedOnly = false;
      if (["failed", "cancelled"].includes(job.state)) Object.assign(job, {state:"queued",pendingInspection:true,error:null});
      void this.save(job);
      if (!job.pendingInspection && job.checksumSha256) void this.register(job).catch(() => {});
    }
    if (job.state === "succeeded" && !job.synced && !job.accountResults && !this.active) void this.saveFinished(job);
    else if (job.pendingInspection && !this.active) void this.inspect(job);
  }

  //warm during transfer inspect when published
  preparationStatus(id: string): "preparing" | "ready" | undefined {
    if (this.jobs.get(id)?.preparedOnly && this.jobs.get(id)?.state === "ready") return "ready";
    return this.archivePreparation?.id === id ? "preparing" : undefined;
  }

  //yield early checks to foreground reductions
  private async warmIdleDownload(id: string) {
    const release = await claimBackgroundComputation();
    if (!release) return;
    try {
      const task = this.archivePreparation;
      if (task?.id !== id || task.controller.signal.aborted || this.disposed || this.handingOff
        || !this.hasControl() || this.jobs.has(id) || this.worker || this.active) return;
      this.warmInterpreter(id, false);
      await this.warming;
    } finally { release(); }
  }

  //copy archive import before opening it
  async prepareObservation(id: string, sourceReady: boolean, downloadOnly: boolean | "checks-only" | "recent" = false) {
    if (!this.hasControl() || this.jobs.get(id) && !this.jobs.get(id)!.preparedOnly) return;
    if (downloadOnly === "recent") {
      if (!sourceReady && !this.archivePreparation && !this.importing.has(id)) await this.prefetchObservation(id, true);
      return;
    }
    if (!downloadOnly) this.warmInterpreter(id);
    if (downloadOnly === "checks-only" && !sourceReady) void this.warmIdleDownload(id).catch(() => {});
    if (this.archivePreparation?.id === id) return this.archivePreparation.promise;
    const controller = new AbortController(), signal = controller.signal;
    let staged!: () => void;
    const task = {id, controller, promise: Promise.resolve(), staged: new Promise<void>(resolve => { staged = resolve; }), release:null as (() => void) | null};
    task.promise = (async () => {
      if (!sourceReady) await this.prefetchObservation(id);
      signal.throwIfAborted();
      //save originals while interpreter loads
      const job = await this.importObservation(id, true, !downloadOnly);
      staged();
      if (downloadOnly) return;
      await this.warming;
      await this.downloadFrameWork;
      signal.throwIfAborted();
      if (!job.preparedOnly || this.active) return;
      const release = await claimBackgroundComputation();
      if (!release) return;
      task.release = release;
      try {
        signal.throwIfAborted();
        if (!job.preparedOnly || this.active) return;
        if (job.pendingInspection) await this.inspect(job);
        signal.throwIfAborted();
        if (job.state !== "ready") return;
        const review = await this.fetch(`/api/jobs/${id}/review`).then(response => readApiResponse<ObservationReview>(response, "Could not prepare Local"));
        signal.throwIfAborted();
        //pass lease to frame runner
        if (review.revision) {
          await this.fetch(`/api/jobs/${id}/review/preparation?${new URLSearchParams({revision:review.revision})}`);
          //detached so local open never waits
          void this.preloadFrames(job, review).catch(() => {});
        }
      } finally { task.release?.(); task.release = null; }
    })().catch(() => { /*keep inputs and retry on open*/ })
      .finally(() => {
        staged();
        if (this.archivePreparation === task) {
          this.archivePreparation = null;
          if (downloadOnly && !this.jobs.has(id) && !this.active && !this.importing.has(id)
              && this.warmedFor?.id === id && !this.warmedFor.playback) this.stopWorker();
        }
        this.onChange();
      });
    this.archivePreparation = task;
    return task.promise;
  }

  private framePreloadBytes() {
    let total = 0;
    for (const [key, bytes] of this.framePreloads) {
      if (this.cache.has(key)) total += bytes; else this.framePreloads.delete(key);
    }
    return total;
  }

  //preload images while choice is open
  private async preloadFrames(job: BrowserJob, review: ObservationReview) {
    const id = job.id, token = this.framePreload = {};
    const statusKey = `${id}/review/preparation:${canonical({revision:review.revision})}`;
    const current = () => this.framePreload === token && !this.disposed && this.jobs.get(id) === job
      && Boolean(job.preparedOnly) && job.state === "ready" && !this.active && !this.mounting;
    const preparation = this.preparation;
    if (preparation?.jobId === id && preparation.revision === review.revision) await preparation.done;
    const status = this.cache.get(statusKey) as FramePreparation | undefined;
    if (!current() || status?.state !== "succeeded") return;
    const first = review.frames.find(frame => !frame.error && status.frames[frame.path]);
    const prepared = first && status.frames[first.path];
    if (!prepared) return;
    //review shows reduction images when available
    const view = prepared.view === "calibrated" && !prepared.calibration_error ? "calibrated" : "uploaded";
    const release = await claimBackgroundComputation();
    if (!release) return;
    const unwatch = watchForegroundComputation(busy => { if (busy && this.framePreload === token) this.framePreload = null; });
    try {
      for (const [index, frame] of review.frames.entries()) {
        if (!current()) return;
        if (frame.error || !status.frames[frame.path]) continue;
        const query = {view, resolution:"preview", pixel_encoding:"lossless"};
        const key = `${id}/frames/${index}:${canonical(query)}`;
        if (this.cache.has(key)) continue;
        const response = await this.fetch(`/api/jobs/${id}/frames/${index}?${new URLSearchParams(query)}`, {priority:"low"});
        await response.body?.cancel();
        //full budget leaves rest to review
        if (!this.cache.has(key)) return;
      }
    } finally { unwatch(); release(); if (this.framePreload === token) this.framePreload = null; }
  }

  async reconnectSource(job: BrowserJob, file: File) {
    if (this.active || this.mounting) throw new Error("Wait for the current calculation to finish before reconnecting the source.");
    if (job.state !== "failed" && job.state !== "cancelled") throw new Error("Stop this observation before reconnecting its source.");
    if (file.size !== job.sourceSize || !file.name.toLowerCase().endsWith(job.sourceName.toLowerCase().endsWith(".txt") ? ".txt" : ".zip")) {
      throw new Error("Choose the original ZIP or report with the same size as the saved observation.");
    }
    const operation = ++this.operation;
    const previous = this.files.get(job.id)!;
    this.active = job.id; this.stopWorker();
    try {
      //verify bytes before replacing original input
      await this.rpc("mount", job, { file, report: job.sourceName.toLowerCase().endsWith(".txt"),
        storageKey: job.storageKey, expectedSha256: job.checksumSha256, snapshot: this.snapshots.get(job.id) });
      if (operation !== this.operation) return;
      await this.checkpointing.catch(() => {});
      const source = job.storageKey ? await writeLocalSource(job.storageKey, file.name, file.stream(), file.size) : undefined;
      try { await stored("readwrite", store => store.put({ id: job.id, userId: this.user.id, job: structuredClone(job),
        ...(source ? { source } : { file }), snapshot: this.snapshots.get(job.id) } satisfies Saved)); }
      catch (error) { if (source) await removeLocalSource(source).catch(() => {}); throw error; }
      const oldSource = this.sources.get(job.id);
      if (source) this.sources.set(job.id, source);
      if (oldSource) await removeLocalSource(oldSource).catch(() => {});
      this.files.set(job.id, file); await this.save(job);
      if (operation !== this.operation) return;
      this.mounted = job.id;
      for (const key of this.cache.keys()) if (key.startsWith(job.id + "/")) this.cache.delete(key);
      void this.inspect(job);
    } catch (error) {
      if (operation === this.operation) { this.files.set(job.id, previous); this.stopWorker(); }
      throw error;
    } finally { if (operation === this.operation) this.active = null; }
  }

  private warmInterpreter(id: string, playback = true) {
    if (!this.worker && !this.active) {
      this.warmedFor = { id, playback };
      const warming = this.rpc("warmup", {id}).then(() => {});
      this.warming = warming;
      //optional work with normal retry path
      void warming.catch(() => {});
    }
  }

  private prepareDuringDownload(id: string, signal: AbortSignal) {
    const queue: {path: string; source: LocalSource}[] = [];
    let closed = false, draining = false;
    const current = () => !closed && !signal.aborted && !this.active && this.hasControl() && this.warmedFor?.id === id;
    let cancelTimer: (() => void) | undefined;
    const cancel = () => { cancelTimer?.(); cancelTimer = undefined; };
    const idle = () => current() && !this.disposed && !this.handingOff && !!this.worker && !this.pending.size
      && !queue.length && coresPerObservation() >= 4 && ((navigator as Navigator & {deviceMemory?:number}).deviceMemory ?? 0) >= 8;
    const schedule = (sha256: string) => {
      cancel();
      const worker = this.worker;
      cancelTimer = backgroundTimeout(() => {
        cancelTimer = undefined;
        if (this.worker !== worker || !idle() || draining || this.downloadFrameWork) return;
        //new frames wait for lock release
        const work = claimBackgroundComputation().then(async release => {
          if (!release) return;
          try { if (this.worker === worker && idle() && !draining) await this.rpc("warm-registration", {id}, {sha256}); }
          finally { release(); }
        }).catch(() => { /*registration can detect stars later*/ }).finally(() => {
          if (this.downloadFrameWork === work) this.downloadFrameWork = null;
        });
        this.downloadFrameWork = work;
      }, 75);
    };
    signal.addEventListener("abort", cancel, {once:true});
    const drain = async () => {
      let release: (() => void) | null = null;
      try {
        await this.warming;
        if (!current()) return;
        release = await claimBackgroundComputation();
        if (!release) { queue.length = 0; return; }
        while (current() && queue.length) {
          const {path, source} = queue.shift()!;
          const identity = source.key + "/" + path + "/" + source.sha256;
          if (this.warmedSources.has(identity)) continue;
          const file = await readLocalSource(source);
          if (!current()) return;
          const alignment = idle() && !!source.sha256;
          if (await this.rpc("warm-archive-frame", {id}, {path, source:file, sha256:source.sha256, storageKey:source.key, alignment,
            ...(this.warmedFor?.playback ? {} : {playback:false})})) {
            this.warmedSources.add(identity);
            if (alignment && source.sha256 && idle()) schedule(source.sha256);
          }
        }
      } catch { /*manifest still takes verified preparation path*/ }
      finally { release?.(); }
    };
    return {
      frameReady: (path: string, source: LocalSource) => {
        if (!current()) return;
        cancel();
        queue.push({path, source});
        if (!draining) {
          draining = true;
          const work = (this.downloadFrameWork ?? Promise.resolve()).then(drain).finally(() => {
            draining = false;
            if (this.downloadFrameWork === work) this.downloadFrameWork = null;
          });
          this.downloadFrameWork = work;
        }
      },
      close: () => { closed = true; queue.length = 0; cancel(); signal.removeEventListener("abort", cancel); },
    };
  }

  prefetchObservation(id: string, recentOnly = false): Promise<void> {
    if (!browserDiskAvailable() || !this.hasControl() || this.jobs.has(id)) return Promise.resolve();
    if (this.archivePrefetch?.id === id) {
      if (!recentOnly) this.archivePrefetch.recentOnly = false;
      return this.archivePrefetch.promise;
    }
    const controller = new AbortController();
    this.message = "Copying downloaded inputs…"; this.onChange();
    const signal = controller.signal;
    const task = {id, controller, promise: Promise.resolve(), recentOnly};
    task.promise = (async () => {
      const generation = currentGeneration(id), key = await localStorageKey(this.user.id, generation);
      const cacheId = `prefetch:${generation}`;
      const existing = await stored<ArchivePrefetch | undefined>("readonly", store => store.get(cacheId), "observation-state");
      const saved: ArchivePrefetch = existing?.userId === this.user.id && existing.key === key ? existing
        : {id:cacheId,userId:this.user.id,key,files:{}};
      await checkBrowserStorage(0,0);
      const url = `/api/jobs/${id}/browser-prefetch`;
      const preparation = this.prepareDuringDownload(id, signal);
      await prefetchArchive({saved,signal,frameReady:preparation.frameReady, recentOnly: () => task.recentOnly,
        status: async transferSignal => readApiResponse<ArchivePrefetchStatus | {pending: true}>(await this.network(url, {cache:"no-store", signal:transferSignal}), "Could not copy downloaded inputs"),
        download: async (query, name, transferSignal, bytes, checksum) => {
          if (!this.hasControl()) throw new Error("Control moved to another tab.");
          if (bytes) await checkBrowserStorage(bytes,0);
          //bulk inputs go after page requests
          const response = await this.network(`${url}?${query}`, {cache:"no-store",signal:transferSignal,priority:"low"});
          if (!response.ok) { await readApiResponse(response,"Could not copy downloaded inputs"); throw new Error("Archive input unavailable"); }
          return writeLocalSource(key,name,response.body!,bytes,transferSignal,checksum,true);
        },
        read:readLocalSource,remove:removeLocalSource,
        checkpoint: async () => {
          signal.throwIfAborted();
          if (!this.hasControl()) throw new Error("Control moved to another tab.");
          saved.updatedAt = Date.now();
          await stored("readwrite",store=>store.put(saved),"observation-state");
        },
        pause: pauseTransfer,
      }).finally(preparation.close);
    })().catch(() => { /*optional overlap with normal transfer available*/ })
      .finally(() => { if (this.archivePrefetch === task) this.archivePrefetch = null; });
    this.archivePrefetch = task;
    return task.promise;
  }

  async cancelPrefetch() {
    const task = this.archivePrefetch;
    task?.controller.abort();
    await task?.promise;
    if (this.archivePrefetch === task) this.archivePrefetch = null;
  }

  async importObservation(id: string, preparedOnly = false, warm: boolean | "checks-only" = true) {
    if (this.disposed) throw new Error("Browser workspace closed");
    if (this.observationId && id !== this.observationId) throw new Error("Open this observation in its own workspace.");
    const preparing = this.archivePreparation, prefetch = this.archivePrefetch;
    if (prefetch?.id === id) prefetch.recentOnly = false;
    const cancelled = () => {
      const task = preparing ?? this.archivePreparation;
      return (task?.id === id && task.controller.signal.aborted) || (prefetch?.id === id && prefetch.controller.signal.aborted);
    };
    //start selected work during existing transfers
    if (!preparedOnly && warm && !this.jobs.has(id) && (preparing?.id === id || prefetch?.id === id)
      && !cancelled() && !this.handingOff && this.hasControl()) this.warmInterpreter(id, warm !== "checks-only");
    if (!preparedOnly && preparing) await preparing.staged;
    await this.archivePrefetch?.promise;
    if (cancelled()) throw new Error("Opening stopped. Your original observation is preserved.");
    if (!this.hasControl() || this.handingOff) throw new Error("Browser workspace closed");
    const controller = new AbortController(); this.importing.set(id, controller); this.onChange();
    let settled!: () => void;
    const finished = new Promise<void>(resolve => { settled = resolve; });
    this.importSettled.set(id, finished);
    try { return await this.importOriginal(id, controller.signal, preparedOnly, warm); }
    catch (error) {
      if (!preparedOnly && this.importing.get(id) === controller && this.warmedFor?.id === id && !this.active && !this.jobs.has(id)) this.stopWorker();
      if (controller.signal.aborted) throw new Error("Opening stopped. Your original observation is preserved.");
      throw error;
    }
    finally {
      if (this.importing.get(id) === controller) this.importing.delete(id);
      if (this.importSettled.get(id) === finished) this.importSettled.delete(id);
      settled(); this.onChange();
    }
  }

  private async importOriginal(id: string, signal: AbortSignal, preparedOnly = false, warm: boolean | "checks-only" = true) {
    if (!/^[a-f0-9-]{36}$/.test(id)) throw new Error("Invalid observation.");
    if (!this.jobs.has(id)) {
      const record = await stored<Saved | undefined>("readonly", store => store.get(id));
      if (record?.userId === this.user.id) {
        const state = await stored<SavedState | undefined>("readonly", store => store.get(id), "observation-state");
        const saved = state?.userId === this.user.id ? state : record;
        this.jobs.set(id, restoredBrowserJob(saved.job));
        if (record.file) this.files.set(id, record.file);
        if (record.source) this.sources.set(id, record.source);
        if (record.directory) this.directories.set(id, record.directory);
        if (saved.snapshot) this.snapshots.set(id, saved.snapshot);
        this.onChange();
      }
    }
    signal.throwIfAborted();
    const saved = this.jobs.get(id); if (saved && (!saved.serverMode || this.transferring === id)) return saved;
    if (this.active) throw new Error("Stop the active calculation before opening another observation.");
    this.message = "Downloading observation…"; this.onChange();
    const previousDirectory = this.directories.get(id);
    const prefetched = await stored<ArchivePrefetch | undefined>("readonly",store=>store.get(`prefetch:${currentGeneration(id)}`),"observation-state").catch(() => undefined);
    const prefetch = prefetched?.userId === this.user.id && prefetched.key === await localStorageKey(this.user.id,currentGeneration(id)) ? prefetched : undefined;
    let cachedAvailable = Boolean(saved && !saved.sourceUnavailable && this.files.has(id));
    if (saved && !saved.sourceUnavailable && (previousDirectory || this.sources.has(id))) {
      try {
        if (previousDirectory) await Promise.all(previousDirectory.files.map(readLocalSource));
        else await readLocalSource(this.sources.get(id)!);
        cachedAvailable = true;
      } catch { cachedAvailable = false; }
    }
    const sourceParams = new URLSearchParams({...(browserDiskAvailable() ? {disk:"true"} : {}), ...(preparedOnly ? {prepare:"true"} : {})});
    const sourceUrl = `/api/jobs/${id}/browser-source${sourceParams.size ? `?${sourceParams}` : ""}`;
    const cachedQuery = cachedAvailable && saved?.checksumSha256 ? `${sourceUrl.includes("?") ? '&' : '?'}cached=${saved.checksumSha256}&size=${saved.sourceSize}` : '';
    //observation bytes go after plots and pages
    let prefetchedZip = !saved ? prefetch?.zip : undefined;
    let prefetchedFile: File | undefined;
    let response = await this.network(sourceUrl + cachedQuery + (prefetchedZip ? `${sourceUrl.includes("?") ? "&" : "?"}metadata=true` : ""), { cache: "no-store", signal, priority: "low" });
    if (cachedQuery && response.status === 409 && (await response.clone().json().catch(() => null))?.cacheMiss) {
      await response.body?.cancel(); response = await this.network(sourceUrl, { cache: 'no-store', signal, priority: "low" });
    }
    if (!response.ok) { await readApiResponse(response, "Could not open this observation in the browser"); throw new Error("Observation unavailable"); }
    if (prefetchedZip) {
      try {
        if (prefetchedZip.key !== prefetch?.key || prefetchedZip.size !== Number(response.headers.get("x-observation-size")) || prefetchedZip.sha256 !== response.headers.get("x-browser-source-sha256")) throw new Error("Archive bytes changed");
        prefetchedFile = await readLocalSource(prefetchedZip);
      } catch {
        prefetchedZip = undefined;
        await response.body?.cancel();
        response = await this.network(sourceUrl,{cache:"no-store",signal,priority:"low"});
        if (!response.ok) { await readApiResponse(response,"Could not download this observation"); throw new Error("Observation unavailable"); }
      }
    }
    const receipt = response.headers.get("x-browser-source-receipt");
    const name = decodeURIComponent(response.headers.get("x-observation-name") ?? "observation.zip");
    const usingCachedOriginal = response.headers.get('x-browser-source-cached') === 'true';
    if (!receipt) { await response.body?.cancel(); throw new Error("The observation transfer could not be verified. Reopen it from Observations."); }
    if (saved && !cachedAvailable && (saved.sourceName !== name || saved.artifacts?.length || saved.submission || saved.state === "succeeded")) {
      await response.body?.cancel(); throw new Error("The observation changed. Your local copy and review were preserved.");
    }
    let handoff: Json | null = null;
    let savedReviewFallback = false;
    if (!name.toLowerCase().endsWith(".txt")) {
      //transfer review choices and handoff concurrently
      const choicesOnly = preparedOnly && !saved && !prefetchedZip && response.headers.get("content-type")?.includes("application/json");
      const reviewTransfer = this.network(`/api/jobs/${id}/review?prepare=false${choicesOnly ? "&handoff=true" : ""}`, {cache:"no-store",signal})
        .then(response => readApiResponse<ReviewSessionSource>(response, "Could not transfer the saved frame review"))
        .then(review => { if (!signal.aborted && this.hasControl()) seedReviewSession(id, review); })
        .catch(() => {});
      try {
        const state = await readApiResponse<{ busy: boolean; workspace: Json | null }>(await this.network(`/api/jobs/${id}/execution`, { cache: "no-store", signal }), "Could not transfer the saved workspace");
        if (state.busy) throw new Error("Wait for the active operation to finish before switching execution.");
        //prefer newer local choices during recovery
        handoff = saved?.restoringArchive ? saved.handoff ?? (this.snapshots.has(id) ? null : state.workspace) : state.workspace;
      } catch (error) {
        //reclaim local copy if worker down
        if (!usingCachedOriginal || !(error instanceof ApiResponseError) || error.status < 500) {
          await response.body?.cancel(); throw error;
        }
        savedReviewFallback = true;
      }
      await reviewTransfer;
      signal.throwIfAborted();
    }
    if (saved && cachedAvailable) {
      const directory = this.directories.get(id);
      let refreshed: LocalDirectory | undefined;
      if (directory && !usingCachedOriginal && response.headers.get('content-type')?.includes('application/json')) {
        const descriptor = await readApiResponse<LocalDirectoryDescriptor>(response, 'Could not verify the restored original sequence');
        if (descriptor.version !== 1 || !directoryProvider(descriptor.kind) || descriptor.source_size !== saved.sourceSize
          || !/^[a-f0-9]{64}$/.test(descriptor.source_sha256) || !Array.isArray(descriptor.files)
          || descriptor.files.length !== directory.descriptor.files.length || descriptor.files.some((frame, index) => {
            const old = directory.descriptor.files[index];
            return frame.index !== old.index || frame.path !== old.path || frame.bytes !== old.bytes || frame.sha256 !== old.sha256;
          })) throw new Error('The restored sequence has different original frames. Your local copy and review were preserved.');
        refreshed = { ...directory, descriptor };
      }
      if (!response.bodyUsed) await response.body?.cancel();
      this.active = id;
      try {
        const changes: Partial<BrowserJob> = { serverMode: false, registered: false, adoptReceipt: receipt, state: "running", error: null,
          sourceUnavailable: false, message: "Restoring this computer’s workspace", handoff,
          ...(refreshed ? { checksumSha256: refreshed.descriptor.source_sha256, sourceName: name } : {}) };
        if (refreshed) {
          //rebind only when every fits hash matches
          await this.checkpointing.catch(() => {});
          await replaceOriginal({ id, userId: this.user.id, job: { ...saved, ...changes }, directory: refreshed, snapshot: this.snapshots.get(id) });
          this.directories.set(id, refreshed);
        }
        this.changed(saved, changes);
        this.cache.clear();
        await this.mount(saved);
        if (handoff) {
          const restored = await this.rpc<{ pixelScale?: number }>("workspace-import", saved, { workspace: handoff });
          if (restored.pixelScale && saved.pixelScaleSource !== "manual") this.changed(saved, { pixelScale: restored.pixelScale, pixelScaleSource: "solved" });
        }
        delete saved.handoff;
        signal.throwIfAborted();
        await this.checkpoint(saved);
        signal.throwIfAborted();
        //release worker before review asks for frame
        this.active = null;
        this.changed(saved, { state: "ready", error: null, progress: 18,
          message: savedReviewFallback ? "Opened saved local review; server review unavailable" : "Ready for review" });
        await this.save(saved);
      } catch (error) { this.changed(saved, { state: signal.aborted ? "cancelled" : "failed", error: signal.aborted ? null : detail(error) }); await this.save(saved); throw error; }
      finally { this.active = null; this.onChange(); }
      return saved;
    }
    const directoryTransfer = !prefetchedZip && response.headers.get("content-type")?.includes("application/json");
    const size = Number(response.headers.get("x-observation-size") ?? response.headers.get("content-length")) || 0;
    const previousAttempt = saved?.attempt;
    const stillCurrent = () => !signal.aborted && this.hasControl() && this.jobs.get(id) === saved && saved?.serverMode === true
      && saved.attempt === previousAttempt && saved.state !== "succeeded" && !saved.submission && !saved.artifacts?.length
      && !this.deleting.has(id) && currentGeneration(id) === (saved.localGeneration ?? id);
    try { if (!directoryTransfer) await checkBrowserStorage(prefetchedZip ? 0 : size, size); }
    catch (error) { await response.body?.cancel(); throw error; }
    if (directoryTransfer) {
      const descriptor = await readApiResponse<LocalDirectoryDescriptor>(response, "Could not transfer the original frame manifest");
      if (descriptor.version !== 1 || !directoryProvider(descriptor.kind) || descriptor.source_size !== size
        || !/^[a-f0-9]{64}$/.test(descriptor.source_sha256) || !Array.isArray(descriptor.files)
        || !descriptor.files.length || descriptor.files.length > 10_000) throw new Error("Invalid original frame manifest");
      if (previousDirectory && (descriptor.files.length !== previousDirectory.descriptor.files.length || descriptor.files.some((frame, index) => {
        const old = previousDirectory.descriptor.files[index];
        return frame.index !== old.index || frame.path !== old.path || frame.bytes !== old.bytes || frame.sha256 !== old.sha256;
      }))) throw new Error('The restored sequence has different original frames. Your local copy and review were preserved.');
      const key = await localStorageKey(this.user.id, saved?.localGeneration ?? currentGeneration(id));
      const cachedFrame = (frame: LocalDirectoryDescriptor["files"][number]) => {
        const cached = prefetch?.files[frame.path];
        return cached?.key === key && cached.sha256 === frame.sha256 && cached.size === frame.bytes && cached.name === archiveFrameName(frame.path) ? cached : null;
      };
      const transferId = `download:${this.user.id}:${saved?.localGeneration ?? id}`;
      let pending = await stored<DirectoryTransfer | undefined>("readonly", store => store.get(transferId), "observation-state");
      if (pending && (pending.key !== key || pending.checksum !== descriptor.source_sha256)) {
        const preserved = new Set(previousDirectory?.files.map(file => file.file));
        await Promise.allSettled(pending.files.filter((file): file is LocalSource => !!file && !preserved.has(file.file)).map(removeLocalSource));
        pending = undefined;
      }
      const transfer: DirectoryTransfer = pending ?? { id: transferId, userId: this.user.id, key,
        checksum: descriptor.source_sha256, updatedAt: Date.now(), files: previousDirectory?.files ? [...previousDirectory.files]
          : descriptor.files.map(cachedFrame) };
      for (const frame of descriptor.files) transfer.files[frame.index] ??= cachedFrame(frame);
      await checkBrowserStorage(Math.max(0, size - transfer.files.reduce((sum, file) => sum + (file?.size ?? 0), 0)), 0);
      //commit each verified original so transfers resume
      const saveTransfer = () => { transfer.updatedAt = Date.now(); return stored("readwrite", store => store.put(transfer), "observation-state"); };
      await saveTransfer();
      {
        if (!saved && warm) this.warmInterpreter(id, warm !== "checks-only");
        const preparation = this.prepareDuringDownload(id, signal);
        let reported = "";
        const reportTransfer = (completed: number, total: number) => {
          const message = frameTransferReport(completed, total);
          if (message !== reported) { reported = message; this.message = message; this.onChange(); }
        };
        const retained = new Set(previousDirectory?.files.map(file => file.file));
        await downloadDirectoryFrames({ descriptor, key, files: transfer.files, signal, frameReady:preparation.frameReady,
          readCached: readLocalSource, remove: file => retained.has(file.file) ? Promise.resolve() : removeLocalSource(file), checkpoint: saveTransfer,
          onProgress: reportTransfer,
          download: async (frame, transferSignal) => {
            const original = await this.network(`/api/jobs/${id}/browser-source?disk=true&frame=${frame.index}&source=${descriptor.source_sha256}${preparedOnly ? "&prepare=true" : ""}`, { cache: "no-store", signal: transferSignal, priority: "low" });
            if (!original.ok) { await readApiResponse(original, "Could not download this original frame"); throw new Error("Original frame unavailable"); }
            return writeLocalSource(key, archiveFrameName(frame.path), original.body!, frame.bytes, transferSignal, frame.sha256, false);
          },
        }).finally(preparation.close);
        const files = transfer.files.filter((file): file is LocalSource => !!file);
        if (files.length !== descriptor.files.length) throw new Error("The original sequence transfer was incomplete");
        if (files.reduce((sum, file) => sum + file.size, 0) !== descriptor.source_size) throw new Error("The original sequence transfer was incomplete");
        const now = new Date().toISOString();
        const directory: LocalDirectory = { key, descriptor, files };
        const job: BrowserJob = { id, attempt: crypto.randomUUID(), recoveryKey: randomKey(), sourceName: name, sourceSize: size,
          checksumSha256: descriptor.source_sha256, storageKey: key, state: "queued", progress: 0, message: "Inspecting observation",
          target: response.headers.get("x-observation-target") ? decodeURIComponent(response.headers.get("x-observation-target")!) : null,
          telescope: null, observedAt: null, frameCount: null, artifacts: [], quality: null, submission: null, error: null,
          createdAt: now, updatedAt: now, synced: false, registered: false, syncError: "", sequence: 0,
          pendingInspection: true, adoptReceipt: receipt, handoff, preparedOnly, ...(preparedOnly ? {preparedAt:Date.now()} : {}),
          ...(currentGeneration(id) !== id ? {localGeneration:currentGeneration(id)} : {}),
          ...(saved ? { attempt: saved.attempt, recoveryKey: saved.recoveryKey, pixelScale: saved.pixelScale,
            pixelScaleSource: saved.pixelScaleSource, target: saved.target, metadata: saved.metadata, sequence: saved.sequence,
            createdAt: saved.createdAt, artifacts: saved.artifacts, quality: saved.quality, submission: saved.submission,
            previousAttempt: saved.previousAttempt, synced: saved.synced, localGeneration: saved.localGeneration } : {}), serverMode: false };
        if (saved) await replaceOriginal({ id, userId: this.user.id, job, directory, snapshot: this.snapshots.get(id) }, saved, stillCurrent);
        else await stored("readwrite", store => store.add({ id, userId: this.user.id, job, directory } satisfies Saved));
        this.directories.set(id, directory); this.jobs.set(id, job);
        await stored("readwrite", store => store.delete(transferId), "observation-state").catch(() => {});
        await stored("readwrite", store => store.delete(`prefetch:${currentGeneration(id)}`), "observation-state").catch(() => {});
        this.onChange();
        return job;
      }
    }
    const checksum = response.headers.get("x-browser-source-sha256");
    if (saved && (previousDirectory || !checksum || !/^[a-f0-9]{64}$/.test(checksum) || !Number.isSafeInteger(size) || size <= 0
      || !saved.restoringArchive && (saved.checksumSha256 !== checksum || saved.sourceSize !== size))) {
      await response.body?.cancel(); throw new Error("The restored original could not be verified. Your local copy and review were preserved.");
    }
    if (!saved && !prefetchedZip && warm && name.toLowerCase().endsWith(".zip")) this.warmInterpreter(id, warm !== "checks-only");
    let source: LocalSource | undefined;
    let file: File;
    let job: BrowserJob;
    try {
      if (prefetchedZip && prefetchedFile) {
        await response.body?.cancel(); source = prefetchedZip; file = new File([prefetchedFile], name);
      } else if (browserDiskAvailable()) {
        const bytes = saved ? size : Number(response.headers.get("content-length")) || undefined;
        let reported = -1;
        source = await writeLocalSource(await localStorageKey(this.user.id, saved?.localGeneration ?? currentGeneration(id)), name, response.body!,
          bytes, signal, saved ? checksum! : undefined, false, bytes ? received => {
            const percent = Math.min(100, Math.floor(100 * received / bytes));
            if (reported !== percent) { reported = percent; this.message = `Copying original input · ${percent}%`; this.onChange(); }
          } : undefined);
        file = await readLocalSource(source);
      } else {
        //legacy small input mode
        file = new File([await response.blob()], name);
      }
      signal.throwIfAborted();
      if (saved) {
        await validateBrowserUpload(this.user, file, Boolean(source));
        const digest = source?.sha256 ?? Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer())),
          byte => byte.toString(16).padStart(2, "0")).join("");
        if (digest !== checksum || file.size !== size) throw new Error("The restored original failed its integrity check. Your saved review was preserved.");
        job = { ...saved, sourceSize: size, checksumSha256: digest, storageKey: source?.key, adoptReceipt: receipt,
          serverMode: false, registered: false, sourceUnavailable: false, originalsReleased: undefined, restoringArchive: undefined,
          state: "queued", pendingInspection: true, progress: 0, message: "Inspecting observation", error: null, syncError: "", handoff,
          preparedOnly, preparedAt: preparedOnly ? Date.now() : undefined, updatedAt: new Date().toISOString() };
        await this.checkpointing;
        await replaceOriginal({ id, userId: this.user.id, job, ...(source ? { source } : { file }), snapshot: this.snapshots.get(id) }, saved, stillCurrent);
      } else job = await stageBrowserUpload(this.user, file, { id, receipt, source, preparedOnly });
    } catch (error) {
      if (source && source !== prefetchedZip) await removeLocalSource(source).catch(() => {});
      throw error;
    }
    if (source) this.sources.set(id, source);
    else this.sources.delete(id);
    if (signal.aborted) Object.assign(job, { state: "cancelled", pendingInspection: false, message: "Opening stopped" });
    job.handoff = handoff;
    job.target = saved?.target || (response.headers.get("x-observation-target") ? decodeURIComponent(response.headers.get("x-observation-target")!) : null);
    this.files.set(id, file); this.jobs.set(id, job); await this.save(job); this.onChange();
    await stored("readwrite", store => store.delete(`prefetch:${currentGeneration(id)}`), "observation-state").catch(() => {});
    return job;
  }

  //obtain originals without uploading browser files
  async recoverArchive(id: string, attempt: string): Promise<JobRecord> {
    const job = this.jobs.get(id), operation = this.operation;
    const current = () => this.hasControl() && this.ownsWorkspaceLock && this.observationId === id && !this.handingOff
      && this.operation === operation && this.jobs.get(id) === job && job?.attempt === attempt && job.state === "failed"
      && job.sourceUnavailable && job.adoptReceipt && isArchiveSource(job.sourceName) && !job.preparedOnly && !job.serverMode
      && !job.originalsReleased && !job.submission && !job.artifacts?.length && !this.deleting.has(id);
    if (!job || !current() || this.active || this.transferring || this.isBusy(id) || this.plateOperations.size || this.syncing.has(id))
      throw new ApiResponseError(409, "The observation changed. Reopen it before restoring the originals.");
    this.transferring = id;
    const controller = new AbortController();
    this.importing.set(id, controller);
    try {
      await this.registering.get(id)?.catch(() => {});
      await this.checkpointing;
      if (!current()) throw new ApiResponseError(409, "Control moved to another tab.");
      const { job: restored } = await readApiResponse<{ job: JobRecord }>(await this.network(`/api/jobs/${id}/execution`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(45_000)]),
        body: JSON.stringify({ execution: "restore-archive", owner: this.user.id, attempt, deviceId: this.deviceId,
          sourceName: job.sourceName, checksum: job.checksumSha256 }),
      }), "Could not restore the archive originals");
      if (!current() || restored?.id !== id || restored.sourceName !== job.sourceName || restored.execution || restored.submission
        || !["ready", "queued", "running"].includes(restored.state) || restored.progress >= 19)
        throw new ApiResponseError(409, "The archive restoration could not be confirmed.");
      this.stopWorker();
      this.cache.clear();
      const next = { ...job, registered: false, serverMode: true, restoringArchive: true, updatedAt: new Date().toISOString() };
      await this.save(next);
      if (!current()) throw new ApiResponseError(409, "Control moved to another tab.");
      Object.assign(job, next);
      return restored;
    } finally {
      if (this.importing.get(id) === controller) this.importing.delete(id);
      this.transferring = null;
      this.onChange();
    }
  }

  async returnToServer(job: BrowserJob, offload = false): Promise<JobRecord> {
    if (offload && (job.state !== "ready" || job.preparedOnly || job.serverMode || job.artifacts?.length || job.submission
      || this.jobs.get(job.id) !== job || !this.hasControl())) throw new Error("Observation is in use.");
    if (job.preparedOnly) {
      await this.cancel(job.id, {preserveReview:true});
      return (await readApiResponse<{job:JobRecord}>(await this.network(`/api/jobs/${job.id}`), "Could not open this observation on the server")).job;
    }
    if (!["ready", "failed", "cancelled"].includes(job.state) || this.active || this.isBusy(job.id) || this.plateOperations.size) throw new Error("Wait for the active operation to finish before switching execution.");
    this.transferring = job.id; this.onChange();
    try {
      await this.registering.get(job.id)?.catch(() => {});
      await this.checkpointing;
      //register metadata for browser only input
      if (!job.checksumSha256) {
        await this.mount({ ...job, state: "ready" }, false);
        const checksum = await this.rpc<string>("source-checksum", job, { report: job.sourceName.toLowerCase().endsWith(".txt") });
        if (!/^[a-f0-9]{64}$/.test(checksum)) throw new Error("Could not verify the original input.");
        this.changed(job, { checksumSha256: checksum }); await this.save(job);
      }
      await this.register(job);
      await readApiResponse(await this.server(`jobs/${job.id}/status`, this.statusBody(job)), "Could not save the current review status");
      let workspace: Json | null = null;
      if (!job.sourceName.toLowerCase().endsWith(".txt")) {
        //failed interpreter can still return to server
        if (job.state === "ready") { await this.mount(job); workspace = await this.rpc<Json>("workspace-export", job); }
        else if (this.snapshots.has(job.id)) {
          try { await this.mount({ ...job, state: "ready" }); workspace = await this.rpc<Json>("workspace-export", job); }
          catch { /*failed inspection may have no review*/ }
        }
      }
      if (job.state === "ready") await this.checkpoint(job);
      const transfer = () => offload ? this.network(`/api/jobs/${job.id}/inputs`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "offload", attempt: job.attempt, workspace }),
      }) : this.network(`/api/jobs/${job.id}/execution`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ execution: "server", attempt: job.attempt, workspace }),
      });
      let response = await transfer();
      const payload = await response.clone().json().catch(() => null);
      if (!offload && response.status === 409 && payload?.sourceRequired === true) {
        const file = this.sources.has(job.id) ? await readLocalSource(this.sources.get(job.id)!) : this.files.get(job.id);
        if (!file) throw new Error("Reconnect the original input before switching to Server.");
        this.message = "Transferring original input to the server…"; this.onChange();
        await readApiResponse(await this.network(`/api/jobs/${job.id}/execution/source`, {
          method: "PUT", headers: { "Content-Type": file.name.toLowerCase().endsWith(".txt") ? "text/plain" : "application/zip", "x-browser-attempt": job.attempt }, body: file,
        }), "Could not transfer the original input");
        response = await transfer();
      }
      const { job: serverJob } = await readApiResponse<{ job: JobRecord }>(response, "Could not switch to server execution");
      if (offload && (serverJob.id !== job.id || !serverJob.inputs?.expired || serverJob.inputs.restore !== "archive")) {
        throw new Error("Archive recovery was not confirmed.");
      }
      //failed transfer keeps worker and review
      this.stopWorker(); this.cache.clear();
      this.changed(job, { serverMode: true, registered: false });
      //local storage failure cannot undo handoff
      await this.save(job).catch(error => this.changed(job, {
        syncError: `The server accepted this observation, but its browser session could not be saved: ${detail(error)}`,
      }));
      if (offload && this.hasControl() && !this.disposed && this.jobs.get(job.id) === job) {
        //only discard acknowledged browser copies
        await this.fetch(`/api/jobs/${job.id}`, { method: "DELETE" });
      }
      return serverJob;
    } catch (error) { this.changed(job, { serverMode: false }); throw error; }
    finally { this.transferring = null; this.onChange(); }
  }

  async cancel(id: string, {preserveReview = false}: {preserveReview?:boolean} = {}) {
    const background = this.archivePreparation?.id === id ? this.archivePreparation : null;
    background?.controller.abort();
    const reviewing = preserveReview && this.jobs.get(id)?.state === "ready";
    if (this.active && this.active !== id) throw new Error("Another observation is computing. Stop it from its observation page.");
    if (this.archivePrefetch?.id === id) await this.cancelPrefetch();
    this.importing.get(id)?.abort();
    this.operation++; this.active = null; this.backgroundAnalysis = null;
    this.stopWorker(); this.mounting = null;
    const stops: Promise<unknown>[] = [];
    for (const [key, controllers] of this.plateCancellations) {
      if (key.startsWith(`${id}/plate:`)) for (const controller of controllers) controller.abort();
    }
    for (const key of new Set([...this.cache.keys(), ...this.plateOperations.keys()])) {
      const value = this.cache.get(key);
      if (key.startsWith(`${id}/plate:`) && (this.plateOperations.has(key) || ["queued", "uploading", "solving"].includes(String((value as Json)?.state)))) {
        stops.push(this.network(`/api/browser/jobs/${id}/solve?${new URLSearchParams({ context: key.slice(`${id}/plate:`.length) })}`, {
          method: "DELETE", credentials: "same-origin", headers: { "x-browser-device": this.deviceId }, signal: AbortSignal.timeout(15_000),
        }));
      }
      if (key.startsWith(`${id}/`)) this.cache.delete(key);
    }
    const job = this.jobs.get(id);
    if (job) { this.changed(job, { state: reviewing ? "ready" : job.preparedOnly ? "queued" : "cancelled", pendingInspection: Boolean(job.preparedOnly && !reviewing),
      message: reviewing ? "Ready for frame and star review" : "Reduction stopped", error: null }); await this.save(job); }
    this.onChange();
    await background?.promise;
    await Promise.allSettled(stops);
    if (job?.registered) {
      //publish later sequence over older request
      try { await readApiResponse(await this.server(`jobs/${id}/status`, this.statusBody(job)), "Could not save stopped status"); }
      catch (error) { this.changed(job, { syncError: syncDetail(error) }); }
    }
  }

  private async inspect(job: BrowserJob) {
    const operation = ++this.operation;
    this.active = job.id;
    let failureStage = "Could not open Local processing";
    this.changed(job, { state: "running", progress: 1, error: null, sourceUnavailable: false, pendingInspection: false,
      ...(this.startupMessage ? {message:this.startupMessage} : {}) });
    try {
      await this.save(job);
      if (operation !== this.operation) return;
      await this.mount(job, false);
      if (operation !== this.operation) return;
      failureStage = "Could not inspect this observation";
      const result = await this.rpc<{ metadata: Json; sourceSha256: string; pixelScale: number | null }>("inspect", job, {
        observerCode: this.user.observerCode, report: job.sourceName.toLowerCase().endsWith(".txt"), restore: this.snapshots.has(job.id) });
      if (operation !== this.operation) return;
      this.inspected = job.id;
      if (job.handoff) {
        failureStage = "Could not restore the saved review";
        const restored = await this.rpc<{ pixelScale?: number }>("workspace-import", job, { workspace: job.handoff });
        if (restored.pixelScale && job.pixelScaleSource !== "manual") this.changed(job, { pixelScale: restored.pixelScale, pixelScaleSource: "solved" });
        delete job.handoff;
      }
      this.metadata(job, result.metadata, true);
      failureStage = "Could not save this observation on the device";
      this.changed(job, { pixelScale: job.pixelScale ?? result.pixelScale, checksumSha256: result.sourceSha256, progress: 18 });
      await this.checkpoint(job);
      if (operation !== this.operation) return;
      this.active = null;
      this.changed(job, { state: "ready", message: "Ready for frame and star review" });
      if (job.registered) void this.syncStatus(job);
      await this.save(job);
      if (!job.registered) void this.register(job).catch(() => {});
    } catch (error) { if (operation === this.operation) { this.changed(job, { state: "failed", message: failureStage, error: detail(error) }); await this.save(job).catch(() => {}); } }
    finally { if (operation === this.operation) this.active = null; this.onChange(); }
  }

  private metadata(job: BrowserJob, metadata: Json, preserveTarget = false) {
    this.changed(job, { metadata, target: preserveTarget && job.target || String(metadata.target), telescope: String(metadata.telescope),
      observedAt: String(metadata.observed_at), frameCount: Number(metadata.frame_count) });
  }

  async setPixelScale(job: BrowserJob, pixelScale: number | null) {
    this.changed(job, { pixelScale, pixelScaleSource: pixelScale ? "manual" : undefined }); await this.save(job);
  }

  private async server(path: string, body?: Json, extra?: RequestInit) {
    if (!this.hasControl()) throw new Error("Control moved to another tab.");
    return this.network(`/api/browser/${path}`, { method: "POST", credentials: "same-origin",
      signal: AbortSignal.timeout(path.endsWith("/results") ? 300_000 : 45_000),
      headers: { "Content-Type": "application/json", "x-browser-device": this.deviceId },
      ...(body ? { body: JSON.stringify(body) } : {}), ...extra });
  }

  //take back files after handback overtakes tab
  private async owned(job: BrowserJob, send: () => Promise<Response>): Promise<Response> {
    const response = await send();
    if (response.status !== 404 || job.serverMode || job.preparedOnly || !job.adoptReceipt || this.jobs.get(job.id) !== job) return response;
    const refusal = await response.clone().text().catch(() => "");
    if (!refusal.includes("Local observation not found")) return response;
    this.changed(job, { registered: false });
    try { await this.register(job); } catch { return response; }
    await response.body?.cancel().catch(() => {});
    return send();
  }

  private register(job: BrowserJob): Promise<void> {
    if (job.preparedOnly) return Promise.resolve();
    if (job.registered) return Promise.resolve();
    const existing = this.registering.get(job.id); if (existing) return existing;
    const promise = (async () => {
      try {
        const attempt = job.attempt;
        const renewReceipt = async () => {
          const source = await this.network(`/api/jobs/${job.id}/browser-source?disk=true&metadata=true`);
          if (!source.ok) await readApiResponse(source, "Could not verify the prepared observation");
          const receipt = source.headers.get("x-browser-source-receipt");
          const name = source.headers.get("x-observation-name");
          await source.body?.cancel();
          if (!receipt || source.headers.get("x-browser-source-sha256") !== job.checksumSha256
            || (name !== null && decodeURIComponent(name) !== job.sourceName)
            || Number(source.headers.get("x-observation-size")) !== job.sourceSize) throw new Error("The account input changed. Reopen this observation.");
          if (this.disposed || this.jobs.get(job.id) !== job || job.attempt !== attempt || job.serverMode) throw new Error("Control moved to another tab.");
          job.adoptReceipt = receipt; job.preparedAt = Date.now();
        };
        const expired = job.preparedAt && Date.now() - job.preparedAt >= 20 * 60 * 60_000;
        if (expired) await renewReceipt();
        await readApiResponse(await this.server("session"), "Could not connect this browser to your account");
        const registerSource = async () => readApiResponse<{completed?: boolean; job?: JobRecord; attempt?: string}>(await this.server("jobs", { jobId: job.id, attempt: job.attempt, recoveryKey: job.recoveryKey,
          sourceName: job.sourceName, sourceSize: job.sourceSize, checksumSha256: job.checksumSha256,
          ...(job.previousAttempt ? { previousAttempt: job.previousAttempt } : {}),
          ...(job.takeControl ? { takeControl: true } : {}),
          ...(job.adoptReceipt ? { adoptReceipt: job.adoptReceipt } : {}) }), "Could not sync this browser observation");
        const result = await registerSource().catch(async error => {
          //older adopted copies lack preparation times
          if (expired || !job.adoptReceipt || !(error instanceof ApiResponseError) || error.status !== 409
            || !error.message.startsWith("The observation changed or its browser transfer expired.")) throw error;
          await renewReceipt();
          return registerSource();
        });
        if (result.completed && result.job) this.changed(job, { ...result.job, attempt: result.attempt!, accountResults: true, synced: true, syncError: "" });
        delete job.takeControl;
        //later attempts use the recovery key
        delete job.preparedAt;
        this.changed(job, { registered: true, ...(job.state !== "succeeded" ? { syncError: "" } : {}) }); await this.save(job);
      } catch (error) {
        if (!job.synced && (job.state !== "succeeded" || !job.syncError)) this.changed(job, { syncError: syncDetail(error) });
        throw error;
      }
      finally { this.registering.delete(job.id); }
    })();
    this.registering.set(job.id, promise); return promise;
  }

  //renew idle ownership before reclaim
  private heartbeatDue(job: BrowserJob) {
    if (!job.registered || job.syncError || (job.state !== "ready" && job.state !== "failed")) return true;
    const report = this.idleReports.get(job);
    if (!report) return true;
    const elapsed = Date.now() - report.at;
    return elapsed < 0 || elapsed >= 60_000 || report.body !== JSON.stringify(this.statusBody(job, job.sequence));
  }

  private async syncStatus(job: BrowserJob) {
    if (job.preparedOnly || job.serverMode || this.transferring === job.id || this.syncing.has(job.id)) return;
    const attempt = job.attempt;
    let inspecting = false;
    this.syncing.add(job.id);
    try {
      await this.register(job);
      let idle: string | undefined;
      const reply = await readApiResponse<{ accepted?: boolean; sequence?: number }>(await this.owned(job, () => {
        const body = this.statusBody(job);
        inspecting = (body.state === "running" || body.state === "queued") && job.progress < 19;
        idle = body.state === "ready" || body.state === "failed" ? JSON.stringify(body) : undefined;
        return this.server(`jobs/${job.id}/status`, body);
      }), "Could not sync browser progress");
      if (reply?.accepted && idle) this.idleReports.set(job, { body: idle, at: Date.now() });
      //continue from the account report count
      if (job.attempt === attempt && reply?.accepted === false && Number.isSafeInteger(reply.sequence) && reply.sequence! >= job.sequence) job.sequence = reply.sequence!;
      if (job.attempt === attempt && this.jobs.get(job.id) === job && job.state !== "succeeded" && job.syncError) {
        this.changed(job, { syncError: "" }); await this.save(job);
      }
    } catch (error) {
      if (!job.synced && (job.state !== "succeeded" || !job.syncError)) this.changed(job, { syncError: syncDetail(error) });
    }
    finally {
      this.syncing.delete(job.id);
      if (this.jobs.get(job.id) === job && job.state === "ready" && this.hasControl()) {
        //inspection finished during a heartbeat
        if (inspecting && job.attempt === attempt && job.progress === 18) void this.syncStatus(job);
        else this.onChange();
      }
    }
  }

  private statusBody(job: BrowserJob, sequence = ++job.sequence): Json {
    return { attempt: job.attempt, sequence, state: job.state, progress: job.progress,
      message: job.message, target: job.target, telescope: job.telescope, observedAt: job.observedAt,
      frameCount: job.frameCount, error: job.error,
      ...(job.state === "succeeded" && !job.synced ? { syncError: job.syncError?.slice(0, 2000) } : {}) };
  }

  syncResults(job: BrowserJob): Promise<void> {
    if (job.preparedOnly || job.synced || job.accountResults) return Promise.resolve();
    const attempt = job.attempt;
    const key = `${job.id}/${attempt}`;
    const pending = this.resultUploads.get(key);
    if (pending) return pending;
    const upload = this.publishResults(job, attempt).finally(() => this.resultUploads.delete(key));
    this.resultUploads.set(key, upload);
    return upload;
  }

  private async publishResults(job: BrowserJob, attempt: string) {
    const current = () => job.attempt === attempt && this.jobs.get(job.id) === job;
    try {
      await this.register(job);
      if (!current() || job.accountResults || job.synced) return;
      await this.mount(job);
      const data = await this.rpc<Uint8Array<ArrayBuffer>>("bundle", job, { attempt,
        sourceSha256: job.checksumSha256, metadata: job.metadata });
      const hash = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", data)), n => n.toString(16).padStart(2, "0")).join("");
      if (!current()) return;
      await readApiResponse(await this.owned(job, () => this.server(`jobs/${job.id}/results`, undefined, { body: new Blob([data]),
        headers: { "Content-Type": "application/zip", "x-browser-device": this.deviceId,
          "x-local-attempt": attempt, "x-content-sha256": hash } })), "Could not save browser results to your account");
      if (!current()) return;
      this.changed(job, { synced: true, syncError: "" }); await this.save(job);
    } catch (error) {
      if (!current()) return;
      this.changed(job, { syncError: saveDetail(error) }); await this.save(job).catch(() => {});
      await this.syncStatus(job);
    }
  }

  //save finished fit with retries
  private finishing = new Set<string>();
  private async saveFinished(job: BrowserJob) {
    if (this.finishing.has(job.id)) return;
    this.finishing.add(job.id);
    try { await this.saveFinishedRounds(job); } finally { this.finishing.delete(job.id); }
  }
  private async saveFinishedRounds(job: BrowserJob) {
    const attempt = job.attempt;
    const current = () => !this.disposed && job.attempt === attempt && this.jobs.get(job.id) === job && job.state === "succeeded";
    for (let round = 0; current(); round++) {
      try {
        await this.save(job);
        await this.syncResults(job);
      } catch (error) {
        if (current()) this.changed(job, { syncError: saveDetail(error) });
      }
      //load previews after first save attempt
      if (round === 0) void this.loadArtifacts(job).catch(() => {});
      if (!current() || job.synced || job.accountResults || round >= SAVE_RETRY_SECONDS.length) return;
      this.onChange();
      await new Promise<void>(resolve => backgroundTimeout(resolve, SAVE_RETRY_SECONDS[round] * 1000));
    }
  }

  async run(job: BrowserJob, body: Json) {
    if (job.preparedOnly) throw new Error("Open this observation locally first.");
    const ensureUnfinished = () => {
      if (job.state === "succeeded") throw new Error("Choose the source as a new observation for another reduction.");
    };
    if (job.takeControl) await this.register(job);
    ensureUnfinished();
    await this.stopAnalysis(job.id);
    if (this.active) throw new Error("Wait for comparison analysis to finish, or stop it before starting EXOTIC.");
    await this.mount(job);
    if (this.reductionPreparation) { clearTimeout(this.reductionPreparation); this.reductionPreparation = null; }
    if (!job.sourceName.toLowerCase().endsWith(".txt")) {
      const selection = body.selection as Json | undefined;
      const selectedScale = selection?.pixel_scale;
      if (typeof selectedScale === "number" && Number.isFinite(selectedScale) && selectedScale > 0 && selectedScale < 1000) {
        this.changed(job, { pixelScale: selectedScale, pixelScaleSource: "manual" });
      }
      const reference = selection?.reference_frame;
      const inferred = await this.rpc<number | null>("image-scale", job, { reference_file: reference });
      if (job.pixelScaleSource !== "manual" && typeof inferred === "number" && Number.isFinite(inferred) && inferred > 0 && inferred < 1000) this.changed(job, { pixelScale: inferred });
      if (!job.pixelScale || !Number.isFinite(job.pixelScale) || job.pixelScale <= 0 || job.pixelScale >= 1000) throw new Error("Image scale is unavailable. Plate solve the reference frame or enter its arcseconds per pixel.");
      //persist resolved pixel scale as setting
      body = { ...body, selection: { ...selection, pixel_scale: job.pixelScale } };
    }
    await this.checkpoint(job);
    //completed result is immutable so new attempt
    ensureUnfinished();
    if (this.registering.has(job.id)) await this.registering.get(job.id)?.catch(() => {});
    ensureUnfinished();
    if (job.registered) {
      this.changed(job, { previousAttempt: job.attempt, attempt: crypto.randomUUID(), registered: false, sequence: 0 });
      await this.save(job);
    }
    const operation = ++this.operation;
    this.active = job.id;
    this.quickLooks.delete(job.id);
    this.changed(job, { state: "running", progress: 19, message: "Starting EXOTIC", error: null, quickLook: undefined });
    try { await this.save(job); }
    catch (error) {
      this.active = null;
      this.changed(job, { state: "ready", message: "Ready to retry EXOTIC", error: detail(error) });
      throw error;
    }
    //publish running ownership right away
    void this.syncStatus(job);
    void (async () => {
      try {
        const result = await this.rpc<{ metadata: Json; artifacts: JobRecord["artifacts"]; quality: JobRow["quality"] }>("reduce", job,
          { ...body, fitCores: coresPerObservation(), pixelScale: job.pixelScale, sourceSha256: job.checksumSha256, observerCode: this.user.observerCode, report: job.sourceName.toLowerCase().endsWith(".txt") });
        if (operation !== this.operation) return;
        this.metadata(job, result.metadata);
        this.changed(job, { state: "succeeded", progress: 100, message: "EXOTIC completed", artifacts: result.artifacts, quality: serializeQuality(result.quality) });
        await this.checkpoint(job);
        if (operation !== this.operation) return;
        this.active = null;
        this.changed(job, { state: "succeeded", progress: 100, message: "EXOTIC completed" });
        //publishing fit must not depend on previews
        await this.saveFinished(job);
        //stop worker to free memory after sync
        if (operation === this.operation && job.synced && !this.active && !this.pending.size && !this.mounting
            && !this.backgroundAnalysis && this.mounted === job.id) this.stopWorker();
      } catch (error) { if (operation === this.operation) {
        //save failure offers retry not rerun
        if (job.state === "succeeded") {
          this.changed(job, { syncError: `EXOTIC completed, but saving its results needs retry: ${saveDetail(error)}` });
          await this.loadArtifacts(job).catch(() => {});
          await this.save(job).catch(() => {});
        } else {
          this.changed(job, { state: "failed", message: "EXOTIC could not finish this observation", error: detail(error), quickLook: this.quickLooks.get(job.id) });
          if (this.worker && this.mounted === job.id) await this.checkpoint(job).catch(() => {});
          await this.save(job).catch(() => {});
          if (operation === this.operation && job.registered && this.heartbeatDue(job)) void this.syncStatus(job);
        }
      } }
      finally { if (operation === this.operation) this.active = null; this.onChange(); }
    })();
  }

  loadArtifacts(job: BrowserJob): Promise<void> {
    const existing = this.artifactLoads.get(job.id); if (existing) return existing;
    const promise = (async () => {
      if (job.accountResults) {
        for (const artifact of job.artifacts) {
          const key = `${job.id}/${artifact.path}`; if (this.urls.has(key)) continue;
          const response = await this.network(`/api/jobs/${job.id}/artifacts/${artifact.path.split("/").map(encodeURIComponent).join("/")}`);
          if (!response.ok) throw new Error("Could not load saved results.");
          this.urls.set(key, URL.createObjectURL(await response.blob()));
        }
        this.onChange(); return;
      }
      await this.mount(job, false);
      for (const artifact of job.artifacts) {
        const key = `${job.id}/${artifact.path}`; if (this.urls.has(key)) continue;
        const bytes = await this.rpc<Uint8Array<ArrayBuffer>>("file", job, { path: artifact.path });
        const type = artifact.path.endsWith(".png") ? "image/png" : artifact.path.endsWith(".zip") ? "application/zip" : "text/plain";
        this.urls.set(key, URL.createObjectURL(new Blob([bytes], { type })));
        if (artifact.kind === "plot") this.onChange();
      }
      this.onChange();
    })().finally(() => this.artifactLoads.delete(job.id));
    this.artifactLoads.set(job.id, promise); return promise;
  }

  private plateProgress(plate: LocalPlateSolve, message?: string, log?: string) {
    const now = Date.now() / 1000;
    const progress = (plate.status.progress ?? []) as { at: number; message: string }[];
    plate.status = { ...plate.status, last_checked_at: now,
      ...(message ? { message, progress: [...progress, { at: now, message }].slice(-80) } : {}),
      ...(log ? { solver_log: `${plate.status.solver_log ?? ""}${log}\n`.slice(-16000), log_updated_at: now } : {}) };
  }

  private interruptPlate(key: string, plate: LocalPlateSolve) {
    if (this.localPlates.get(key) !== plate) return;
    if (plate.generation !== undefined && plate.generation === this.operation && this.active === plate.jobId) {
      this.operation++;
      this.stopWorker(new Error("Plate solving stopped."));
      this.active = null;
      const job = this.jobs.get(plate.jobId);
      if (job) this.changed(job, { message: "Plate solving stopped." });
    }
    plate.status = { ...plate.status, state: "cancelled", message: "Plate solving stopped.", last_checked_at: Date.now() / 1000 };
    this.cache.set(key, plate.status);
    this.onChange();
  }

  private async matchInWorker(jobId: string, input: { image: Uint8Array<ArrayBuffer>; header: string }, context: Json, signal: AbortSignal) {
    signal.throwIfAborted();
    const worker = new Worker(this.workerURL);
    let cancel: (() => void) | undefined;
    try {
      return await new Promise<Json>((resolve, reject) => {
        cancel = () => reject(signal.reason);
        signal.addEventListener("abort", cancel, { once: true });
        worker.onerror = worker.onmessageerror = () => reject(new Error("Background plate solving is unavailable."));
        worker.onmessage = ({ data }) => {
          if (data.id !== 1) return;
          if (data.error) reject(new Error(data.error)); else resolve(data.result);
        };
        worker.postMessage({ ...context, ...input, origin: location.origin, jobId, id: 1, command: "solve-copy-match" }, [input.image.buffer]);
      });
    } finally {
      if (cancel) signal.removeEventListener("abort", cancel);
      worker.terminate();
    }
  }

  private plateSolve(job: BrowserJob, method: string, request: Json, signal?: AbortSignal | null): Promise<Json> {
    const context = { reference_file: request.reference_file, revision: request.revision,
      planet_name: request.planet_name, calibrated: request.calibrated === true, attempt: job.attempt,
      solver: request.solver ?? "auto" };
    const automaticIoo = context.solver === "auto" && request.force !== true
      && (request.automatic_ioo === true || request.automatic_ioo === "true") && job.sourceName?.startsWith("Liverpool-");
    const automaticSoi = context.solver === "auto" && request.force !== true
      && (request.automatic_soi === true || request.automatic_soi === "true") && job.sourceName?.startsWith("NOIRLab-")
      && job.telescope === "SOAR 4.1 m";
    const automaticLco = context.solver === "auto" && request.force !== true && job.sourceName?.startsWith("LCO-")
      && (request.automatic_lco === true || request.automatic_lco === "true");
    //keep auto verification on this device
    const warmComparisons = context.solver === "auto" && request.force !== true && isArchiveSource(job.sourceName)
      && (request.warm_comparisons === true || request.warm_comparisons === "true");
    const localContext = { ...context, ...(automaticIoo ? { automatic_ioo: true } : automaticSoi ? { automatic_soi: true } : {}),
      ...(warmComparisons ? { warm_comparisons: true } : {}) };
    const key = `${job.id}/plate:${canonical({ ...context, solver: undefined })}`;
    const pendingPlate = this.localPlates.get(key);
    //status and stop bypass running computation
    if (pendingPlate && method === "GET") return Promise.resolve({ ...pendingPlate.status, last_checked_at: Date.now() / 1000 });
    if (pendingPlate && method === "POST") return Promise.reject(new Error("Plate solving is already in progress."));
    if (pendingPlate && method === "DELETE") {
      pendingPlate.controller.abort();
      this.interruptPlate(key, pendingPlate);
      if (!pendingPlate.assisted) return Promise.resolve(pendingPlate.status);
      const search = new URLSearchParams({ context: JSON.stringify({ ...context, request_id: pendingPlate.requestId }) });
      return this.network(`/api/browser/jobs/${job.id}/solve?${search}`, {
        method: "DELETE", credentials: "same-origin", headers: { "x-browser-device": this.deviceId }, signal,
      }).then(response => readApiResponse<Json>(response, "Could not stop plate solving")).then(result => {
        this.cache.set(key, result); this.onChange(); return result;
      }).catch(error => {
        //resume server status checks after stop
        this.cache.set(key, { ...pendingPlate.status, state: "solving", message: "Checking server plate-solving status…" });
        throw error;
      });
    }
    const previous = this.plateOperations.get(key) ?? Promise.resolve({});
    const externalSignal = signal, controller = new AbortController();
    const plate: LocalPlateSolve | undefined = method === "POST" ? { jobId: job.id, controller, assisted: false, requestId: crypto.randomUUID(),
      status: { ...context, frame_review_revision: context.revision, state: "queued", configured: true,
        solver: context.solver === "auto" ? "gaia-pattern" : context.solver, started_at: Date.now() / 1000,
        message: "Preparing reference frame…", progress: [] } } : undefined;
    if (plate) {
      this.localPlates.set(key, plate);
      controller.signal.addEventListener("abort", () => this.interruptPlate(key, plate), { once: true });
    }
    const abort = () => {
      controller.abort();
      //abandoned preload resumes when selected again
      if (plate && request.background === true && this.localPlates.get(key) === plate) this.cache.delete(key);
    };
    if (externalSignal?.aborted) controller.abort(); else externalSignal?.addEventListener("abort", abort, { once: true });
    signal = controller.signal;
    const controllers = this.plateCancellations.get(key) ?? new Set<AbortController>();
    controllers.add(controller); this.plateCancellations.set(key, controllers);
    const operation = previous.catch(() => ({})).then(async () => {
      signal?.throwIfAborted();
      const previousSolve = this.cache.get(key) as Json | undefined;
      const stale = automaticIoo ? previousSolve?.solver === "astap" && previousSolve.automatic_ioo !== true
        : automaticSoi ? previousSolve?.solver === "gaia-pattern" && previousSolve.automatic_soi !== true
        : previousSolve?.ioo_validation_version !== undefined || previousSolve?.soi_validation_version !== undefined;
      const cached = stale ? undefined : previousSolve;
      const quickStatus = method === "GET" && request.background === "true";
      if (method === "GET" && cached && (quickStatus || !cached.reference_status_only) && !["queued", "uploading", "solving"].includes(String(cached.state))) return cached;
      const matchScale = request.pixel_scale ?? job.pixelScale ?? null;
      if (method === "POST") {
        const idleReview = request.background === true && request.review_idle === true && context.solver === "auto";
        const nativeHeaderSolve = cached?.solver === "header" && (cached.astap_configured || cached.local_astrometry_configured);
        if (request.background === true && context.solver === "auto") {
          const idle = cached ?? { ...context, frame_review_revision: context.revision, state: "idle", configured: true };
          const memory = (navigator as Navigator & { deviceMemory?: number }).deviceMemory;
          if (this.active || this.mounting || job.state !== "ready" || this.mounted !== job.id) return idle;
          const generation = this.operation;
          //avoid repeating the foreground header search
          const installed = automaticLco && idleReview && nativeHeaderSolve && cached?.state === "succeeded";
          if (!installed && coresPerObservation() >= 2 && (memory === undefined || memory >= 4) && cached?.exhausted_match_scale !== matchScale) {
            this.plateProgress(plate!, "Matching reference stars on this device…");
            const input = await this.rpc<{ image: Uint8Array<ArrayBuffer>; header: string }>("solve-copy", job, context);
            signal.throwIfAborted();
            const solved = await this.matchInWorker(job.id, input, { ...context, pixel_scale: matchScale }, signal).catch(error => {
              if (!idleReview || signal.aborted) throw error;
              return { state: "failed" } as Json;
            });
            signal.throwIfAborted();
            if (this.active || this.mounted !== job.id || this.operation !== generation) return idle;
            if (solved.state === "succeeded") {
              const result = await this.rpc<Json>("solve-adopt", job, { ...localContext, solution: solved, status_only: !idleReview });
              signal.throwIfAborted();
              withSolverAvailability(result, cached);
              this.cache.set(key, result);
              await this.checkpoint(job);
              return result;
            }
            if (solved.state === "idle") this.cache.set(key, { ...idle, exhausted_match_scale: matchScale });
          }
          if (this.active || this.mounted !== job.id || this.operation !== generation) return idle;
          //limit background work to local match
          if (!idleReview || !cached?.astap_configured && !cached?.local_astrometry_configured) return idle;
        }
        if (!idleReview) await this.stopAnalysis(job.id, undefined, signal);
        signal?.throwIfAborted();
        if (this.active) throw new Error("Wait for the current calculation to finish before plate solving.");
        if (job.state !== "ready") throw new Error("Plate solve the reference frame before starting EXOTIC.");
        const generation = idleReview ? this.operation : ++this.operation;
        if (!idleReview) { plate!.generation = generation; this.active = job.id; }
        try {
          await this.register(job);
          const checkCurrent = () => {
            controller.signal.throwIfAborted();
            if (generation !== this.operation || this.jobs.get(job.id) !== job || job.attempt !== context.attempt
                || job.state !== "ready" || job.serverMode || !this.hasControl()) throw new Error("Reference-frame upload stopped.");
          };
          const retryUnavailable = async (response: Response) => {
            if (![502, 503, 504].includes(response.status) || response.headers.has("Retry-After")) return false;
            await response.body?.cancel().catch(() => {});
            await pauseTransfer(1500, controller.signal);
            checkCurrent();
            return true;
          };
          checkCurrent();
          //inspection may finish before metadata sync
          const readiness = this.statusBody(job);
          const reportReady = () => this.server(`jobs/${job.id}/status`, readiness);
          const response = await reportReady();
          //reuse sequence on a lost reply
          await readApiResponse(await retryUnavailable(response) ? await reportReady() : response, "Could not sync browser readiness");
          checkCurrent();
          await this.mount(job, true, signal);
          signal?.throwIfAborted();
          const requestedScale = request.pixel_scale;
          const scale = typeof requestedScale === "number" && Number.isFinite(requestedScale) && requestedScale > 0 && requestedScale < 1000
            ? requestedScale : job.pixelScale && Number.isFinite(job.pixelScale) && job.pixelScale > 0 && job.pixelScale < 1000 ? job.pixelScale : null;
          const alreadyMatched = cached?.exhausted_match_scale === matchScale && request.force !== true;
          if (!idleReview && context.solver === "auto" && !nativeHeaderSolve && !alreadyMatched) {
            try {
              plate!.status = { ...plate!.status, state: "solving" };
              const solved = await this.rpc<Json>("solve-local", job, { ...localContext, force: request.force === true,
                ...(scale ? { pixel_scale: scale } : {}) });
              signal?.throwIfAborted();
              if (generation !== this.operation) throw new Error("Plate solving stopped.");
              if (solved.state === "succeeded") {
                const result = { ...plate!.status, ...solved, last_checked_at: Date.now() / 1000 };
                this.cache.set(key, result); await this.checkpoint(job); signal?.throwIfAborted(); return result;
              }
            } catch (error) {
              signal?.throwIfAborted();
              if (generation !== this.operation) throw error;
              //keep one frame fallback on failure
            }
          }
          this.plateProgress(plate!, "Preparing image for installed solver…");
          const exported = await this.rpc<{ image: Uint8Array<ArrayBuffer>; hints: Json }>("solve-export", job, context);
          const image = browserReferenceImage(exported);
          const hints = { ...exported.hints };
          if (scale) { delete hints.scale_lower; delete hints.scale_upper; hints.scale_est = scale; hints.scale_err = 25; }
          signal?.throwIfAborted();
          if (generation !== this.operation) throw new Error("Reference-frame upload stopped.");
          const search = new URLSearchParams({ context: JSON.stringify({ ...context, request_id: plate!.requestId, force: request.force === true, hints }) });
          plate!.assisted = true;
          plate!.status = { ...plate!.status, state: "uploading", message: "Sending reference frame to solver…" };
          this.onChange();
          const url = `/api/browser/jobs/${job.id}/solve?${search}`;
          const body = new Blob([image], { type: "application/fits" });
          const upload = () => this.owned(job, () => this.network(url, {
            method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/fits", "x-browser-device": this.deviceId },
            body, signal,
          }));
          const sent = await upload();
          let result: Json;
          if (context.solver === "auto" && request.force !== true && await retryUnavailable(sent)) {
            //check for an accepted upload first
            const status = await readApiResponse<Json>(await this.network(url, {
              method: "GET", cache: "no-store", credentials: "same-origin", headers: { "x-browser-device": this.deviceId },
              signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]),
            }), "Could not check plate solving");
            checkCurrent();
            if (status.request_id === plate!.requestId) result = status;
            else if (status.state === "idle" && !status.request_id) result = await readApiResponse<Json>(await upload(), "Could not start plate solving");
            else throw new Error("Could not confirm the reference upload. Try again shortly.");
          } else result = await readApiResponse<Json>(sent, "Could not start plate solving");
          signal?.throwIfAborted();
          if (generation !== this.operation) throw new Error("Plate solving stopped.");
          if (result.state === "succeeded") {
            //installed solver can return existing wcs
            const adopted = await this.rpc<Json>("solve-adopt", job, { ...localContext, solution: result, status_only: false });
            signal.throwIfAborted();
            if (generation !== this.operation) throw new Error("Plate solving stopped.");
            withSolverAvailability(adopted, result);
            this.cache.set(key, adopted); await this.checkpoint(job); return adopted;
          }
          this.cache.set(key, result); return result;
        } finally { if (!idleReview && generation === this.operation) this.active = null; this.onChange(); }
      }
      let remote: Json | undefined;
      const savedMatch = method === "GET" && cached?.reference_status_only && cached.state === "succeeded" && cached.solver !== "header";
      if (!savedMatch) {
        try {
          await this.register(job);
          const search = new URLSearchParams({ context: JSON.stringify(context) });
          remote = await readApiResponse<Json>(await this.owned(job, () => this.network(`/api/browser/jobs/${job.id}/solve?${search}`, {
            method, credentials: "same-origin", headers: { "x-browser-device": this.deviceId }, signal,
          })), "Could not check plate solving");
        } catch (error) {
          if (method === "DELETE" || cached && ["queued", "uploading", "solving"].includes(String(cached.state))) throw error;
          //header wcs works if assistance offline
        }
      }
      this.onChange();
      if (remote && remote.state !== "idle" && remote.state !== "succeeded") { this.cache.set(key, remote); return remote; }
      if (remote?.state === "succeeded" && !quickStatus) await this.stopAnalysis(job.id);
      if (this.active) return cached ?? { ...context, frame_review_revision: context.revision,
        state: "idle", configured: false, message: "Wait for the current calculation to finish before loading WCS guides." };
      signal?.throwIfAborted(); await this.mount(job); signal?.throwIfAborted();
      let result: Json;
      if (remote?.state === "succeeded") {
        result = await this.rpc<Json>("solve-adopt", job, { ...localContext, solution: remote, status_only: quickStatus });
        //invalidate image only candidate results
        for (const analysisKey of this.cache.keys()) if (analysisKey.startsWith(`${job.id}/selection/suggestions`)) this.cache.delete(analysisKey);
        await this.checkpoint(job);
      } else {
        const defer = automaticLco && remote?.state === "idle" && remote.configured === true
          && (remote.astap_configured === true || remote.local_astrometry_configured === true);
        result = await this.rpc<Json>("solve", job, { ...localContext, status_only: quickStatus, ...(defer ? { defer_header_guides: true } : {}) });
      }
      if (typeof result.pixel_scale === "number" && Number.isFinite(result.pixel_scale) && result.pixel_scale > 0 && result.pixel_scale < 1000 && job.pixelScaleSource !== "manual") {
        this.changed(job, { pixelScale: result.pixel_scale, pixelScaleSource: "solved" }); await this.save(job);
      }
      withSolverAvailability(result, savedMatch ? cached : remote);
      if (cached && "exhausted_match_scale" in cached && (result.state === "idle" || result.solver === "header")) result.exhausted_match_scale = cached.exhausted_match_scale;
      this.cache.set(key, result); return result;
    }).catch(error => {
      if (plate && request.background !== true && !controller.signal.aborted && this.localPlates.get(key) === plate) {
        this.cache.set(key, { ...plate.status, state: "failed", message: detail(error), last_checked_at: Date.now() / 1000 });
      }
      throw error;
    }).finally(() => {
      if (this.localPlates.get(key) === plate) this.localPlates.delete(key);
      externalSignal?.removeEventListener("abort", abort); controllers.delete(controller);
      if (!controllers.size) this.plateCancellations.delete(key);
      if (this.plateOperations.get(key) === operation) this.plateOperations.delete(key);
    });
    this.plateOperations.set(key, operation); return operation;
  }

  readonly fetch: typeof globalThis.fetch = async (input, init) => {
    const address = new URL(typeof input === "string" ? input : input instanceof URL ? input.href : input.url, location.origin);
    if (address.origin !== location.origin || !address.pathname.startsWith("/api/jobs")) return this.network(input, init);
    //fail closed never fall to server worker
    try {
      if (!this.hasControl() || this.handingOff) return json({error:"Control moved to another tab. Use this tab to take it back."}, 409);
      const method = init?.method ?? (input instanceof Request ? input.method : "GET");
      const [, , , id, ...parts] = address.pathname.split("/");
      if (!id) return json({ jobs: [...this.jobs.values()] });
      const job = this.jobs.get(id); if (!job) return json({ error: "Browser observation not found" }, 404);
      const action = parts.join("/");
      //submitted results come from the account
      if (job.accountResults && action && (method === "GET" || job.originalsReleased)) return this.network(input, init);
      const body: Json = typeof init?.body === "string" ? JSON.parse(init.body) : {};
      const parameters = Object.fromEntries(address.searchParams);
      if (["failed", "cancelled"].includes(job.state) && action && !["retry", "cancel", "stop-and-edit", "quick-look"].includes(action)) {
        throw new Error("Restore this observation before opening its review or reconnect the original file.");
      }
      if (parts[0] === "artifacts" && method === "GET") {
        const path = parts.slice(1).map(decodeURIComponent).join("/");
        const artifact = job.artifacts.find(item => item.path === path);
        if (!artifact) return json({ error: "Result file not found" }, 404);
        const signal = init?.signal ?? (input instanceof Request ? input.signal : undefined);
        signal?.throwIfAborted();
        await this.mount(job, false);
        signal?.throwIfAborted();
        const bytes = await this.rpc<Uint8Array<ArrayBuffer>>("file", job, { path: artifact.path });
        signal?.throwIfAborted();
        const type = path.endsWith(".png") ? "image/png" : path.endsWith(".zip") ? "application/zip" : "text/plain";
        return new Response(new Blob([bytes], { type }), { headers: { "Cache-Control": "private, no-store" } });
      }
      if (job.originalsReleased && action && !releasedActions.has(action) && !(action === "review" && method === "GET")) {
        return json({ error: originalsReleasedMessage }, 410);
      }
      if (action === "selection/solve") return json(await this.plateSolve(job, method,
        { ...parameters, ...body, calibrated: body.calibrated ?? parameters.calibrated === "true" }, init?.signal));
      if (action === "selection/catalog") {
        const context = { ...body, calibrated: body.calibrated === true };
        for (const key of this.cache.keys()) if (key.startsWith(`${id}/plate:`)) this.cache.delete(key);
        await this.stopAnalysis(job.id);
        if (this.active) throw new Error("Wait for the current calculation to finish before retrying the catalog.");
        await this.mount(job);
        return json(await this.rpc("solve", job, context));
      }
      if (!action && method === "DELETE") {
        if (this.active === id) throw new Error("Stop this observation before deleting browser files.");
        //wait briefly for queued saves then delete
        this.deleting.add(id);
        try {
          await Promise.race([this.checkpointing.catch(() => {}), new Promise(resolve => setTimeout(resolve, 5000))]);
          if (this.mounted === id) this.stopWorker();
          if (job.storageKey) await removeLocalObservation(job.storageKey);
          await deleteStored(job.localGeneration ?? id);
        } catch (error) { this.deleting.delete(id); throw error; }
        this.sources.delete(id);
        this.directories.delete(id);
        this.jobs.delete(id); this.files.delete(id); this.snapshots.delete(id);
        for (const [key, url] of this.urls) if (key.startsWith(id + "/")) { URL.revokeObjectURL(url); this.urls.delete(key); }
        if (this.mounted === id) this.stopWorker(); this.onChange();
        this.controlChannel?.postMessage({ type: "changed", id });
        return json({ deleted: true });
      }
      if (!action) return json({ job });
      if (["run", "refit"].includes(action)) { await this.run(job, body); return json({ job }); }
      if (["cancel", "stop-and-edit"].includes(action)) {
        await this.cancel(id);
        return json({ job });
      }
      if (action === "retry") {
        await this.stopAnalysis(id);
        //other calculations answer busy and retry
        if (this.mounting) await this.mounting.promise.catch(() => {});
        if (this.active || this.mounting) return json({ error: "Wait for the current calculation to finish before restoring an observation." }, 409);
        this.stopWorker();
        for (const key of this.cache.keys()) if (key.startsWith(id + "/")) this.cache.delete(key);
        void this.inspect(job); return json({ job });
      }
      const key = `${id}/${action}:${canonical({ ...parameters, ...body })}`;
      if (action === "review/preparation" && (this.active || this.mounting)) return json(this.cache.get(key) ?? {
        revision: parameters.revision, state: "preparing", completed: 0, total: job.frameCount ?? 0, frames: {}, message: "Frame checks will continue after the current operation.",
      });
      if (action === "review/preparation") {
        const cached = this.cache.get(key) as FramePreparation | undefined;
        if (method !== "POST" && cached && ["succeeded", "failed"].includes(cached.state)) return json(cached);
        const revision = String(parameters.revision ?? "");
        await this.mount(job);
        if (method === "POST" || this.preparation?.jobId !== id || this.preparation.revision !== revision) {
          const background = this.archivePreparation?.id === id ? this.archivePreparation : null;
          const release = job.preparedOnly ? background?.release ?? await claimBackgroundComputation() : null;
          if (job.preparedOnly && !release) return json(cached ?? {revision, state:"queued", completed:0, total:job.frameCount ?? 0, frames:{}});
          if (background?.release === release && release) background.release = null;
          this.preparation?.runner.cancel();
          const runner: BrowserFramePreparation = new BrowserFramePreparation({jobId:id, workerURL:this.workerURL,
            rpc: (command, body, transfer) => this.rpc(command, job, body, transfer),
            current: () => this.preparation?.runner === runner && !this.disposed && !this.active && !this.mounting,
            progress: status => { this.cache.set(key, status); },
            cores: coresPerObservation,
            //hidden auto mode review shows no frames
            playback: (init?.headers as Record<string, string> | undefined)?.["x-frame-playback"] !== "none",
          });
          const preparation = this.preparation = {jobId:id, revision, runner, done: Promise.resolve()};
          const unwatch = job.preparedOnly ? watchForegroundComputation(busy => { if (busy && job.preparedOnly) runner.cancel(); }) : () => {};
          this.cache.set(key, {revision, state:"preparing", completed:cached?.completed ?? 0,
            total:job.frameCount ?? 0, frames:cached?.frames ?? {}, message:"Preparing frames…"});
          preparation.done = runner.run(revision).catch(error => {
            if (this.preparation?.runner === runner) this.cache.set(key, {...this.cache.get(key) as FramePreparation,
              state:"failed", message:detail(error)});
          }).finally(() => { unwatch(); release?.(); if (this.preparation?.runner === runner) this.preparation = null; });
        }
        return json(this.cache.get(key));
      }
      //reuse revision scoped result for reference reads
      const referenceRead = method === "POST" && body.reference_file && body.revision
        && (action === "selection/target-check" || action === "selection/calibrate");
      if ((method === "GET" || referenceRead) && this.cache.has(key)) {
        const cached = this.cache.get(key);
        //hand preloaded image over once
        if (!job.preparedOnly && this.framePreloads.delete(key)) this.cache.delete(key);
        return json(cached);
      }
      if (action === "transit-model") {
        //read model after running calculation finishes
        const signal = init?.signal ?? (input instanceof Request ? input.signal : undefined);
        while (this.active || this.mounting) {
          signal?.throwIfAborted();
          if (this.disposed) throw new Error("This browser's reduction engine has closed. Reload the page.");
          const finished = this.operationFinished.signal;
          const opening = this.active ? null : this.mounting?.promise;
          await new Promise<void>((resolve, reject) => {
            const cleanup = () => {
              signal?.removeEventListener("abort", cancel);
              finished.removeEventListener("abort", ready);
            };
            const ready = () => { cleanup(); resolve(); };
            const cancel = () => { cleanup(); reject(signal?.reason); };
            finished.addEventListener("abort", ready, { once: true });
            signal?.addEventListener("abort", cancel, { once: true });
            void opening?.then(ready, ready);
          });
        }
        signal?.throwIfAborted();
        await this.mount(job);
        return json(await this.rpc("transit-model", job, parameters));
      }
      if (action === "quick-look" && this.active === id) {
        return localSnapshot({ preview: this.quickLooks.get(id) ?? null }, this.previewUpdate.signal);
      }
      if (action === "quick-look" && job.state === "failed") return json({ preview: job.quickLook ?? null });
      if (["selection/suggestions", "diagnostics"].includes(action)) {
        const request: Json = action === "diagnostics" ? body : method === "POST" ? body : { ...parameters,
          target: [Number(parameters.target_x), Number(parameters.target_y)], calibrated: parameters.calibrated === "true",
          ...(parameters.spread_frames === "true" ? { spread_frames: true } : {}) };
        delete request.target_x; delete request.target_y;
        if (request.spread_frames !== true) delete request.spread_frames;
        const analysisKey = `${id}/${action}:${canonical(request)}`;
        const current = this.cache.get(analysisKey) as Json | undefined;
        if (parameters.stop === "true") { await this.stopAnalysis(id, analysisKey); return json({ ...current, state: "cancelled" }); }
        if (method === "GET" || parameters.status === "true") {
          if (!current && action === "diagnostics" && !this.active) {
            await this.mount(job);
            const saved = await this.rpc<Json>("diagnostics-status", job, request);
            if (saved.state === "succeeded") this.cache.set(analysisKey, saved);
            return json(saved);
          }
          if (current && this.backgroundAnalysis?.key === analysisKey) return localSnapshot(current, this.operationFinished.signal);
          return json(current ?? { ...request, frame_review_revision: request.revision, state: "idle", stars: [], message: "Ready to analyze" });
        }
        if (current && (current.state === "succeeded" || this.backgroundAnalysis?.key === analysisKey)) return json(current);
        if (this.active) throw new Error("Another browser operation is running. Wait for it or stop it first.");
        this.active = id;
        const operation = ++this.operation;
        let prepared!: () => void;
        this.backgroundAnalysis = { jobId: id, key: analysisKey, ready: new Promise(resolve => { prepared = resolve; }) };
        const queued: Json = { ...request, frame_review_revision: request.revision, state: "queued", phase: "preparing",
          started_at: Date.now() / 1000, stars: [], message: "Preparing comparison-star check…", request };
        this.cache.set(analysisKey, queued);
        try { await this.mount(job); await this.checkpoint(job); }
        catch (error) { if (operation === this.operation) { this.cache.set(analysisKey, { ...queued, state: "failed", message: detail(error) }); this.active = null; this.backgroundAnalysis = null; } throw error; }
        finally { prepared(); }
        if (operation !== this.operation) return json({ ...request, state: "cancelled" });
        const checking = { ...queued, phase: "checking", message: "Checking comparison stars…" };
        this.cache.set(analysisKey, checking);
        void this.rpc<Json>(action === "diagnostics" ? "diagnostics" : "suggestions", job, request).then(async result => {
          if (operation !== this.operation) return;
          this.cache.set(analysisKey, { ...queued, state: "solving", phase: "saving", message: "Saving comparison-star results…" });
          await this.checkpoint(job);
          if (operation === this.operation) this.cache.set(analysisKey, { ...result, started_at: queued.started_at });
        })
          .catch(error => { if (operation === this.operation) this.cache.set(analysisKey, { ...queued, state: "failed", message: detail(error) }); })
          .finally(() => { if (operation === this.operation) { this.active = null; this.backgroundAnalysis = null;
            if (job.state === "ready") this.changed(job, { message: "Ready for review and reduction" }); } this.onChange(); });
        return localSnapshot(checking, this.operationFinished.signal);
      }
      const command = action === "selection/target-check" ? "target-check" : action === "selection/calibrate" ? "calibrate" : /^frames\/\d+$/.test(action) ? "frame" : action;
      if (!["target-check", "calibrate", "solve", "frame", "review", "report", "chart", "quick-look"].includes(command)) return json({ error: "This action is unavailable in the browser workspace" }, 404);
      if (command === "target-check" && this.active) return localSnapshot({ retry: true }, this.operationFinished.signal, 409);
      const preloadingPixels = init?.priority === "low" && (command === "frame" || command === "calibrate");
      if (!preloadingPixels && (command === "frame" || command === "calibrate" || command === "review" && method === "PATCH")) {
        //viewing and editing take priority over checks
        const signal = init?.signal ?? (input instanceof Request ? input.signal : undefined);
        await this.stopAnalysis(id, undefined, signal);
        signal?.throwIfAborted();
      }
      //only user views may interrupt checks
      const queuedBehindCheck = preloadingPixels && this.backgroundAnalysis?.jobId === id && this.mounted === id;
      if (this.active && !queuedBehindCheck) throw new Error("The browser is computing. Wait for this operation to finish.");
      await this.mount(job);
      const result = await this.rpc(command, job, { ...parameters, ...body,
        ...(command === "frame" ? { index: Number(parts[1]) } : {}),
        ...(command === "solve" ? { calibrated: body.calibrated ?? parameters.calibrated === "true" } : {}) });
      //load exotic tools after review is quiet
      this.prepareReductionWhenIdle(job);
      if (command === "review" && method === "PATCH") {
        //exclusions do not affect reference pixels
        for (const held of this.cache.keys()) {
          if (held.startsWith(`${id}/review:`) || held.startsWith(`${id}/selection/suggestions:`)
              || held.startsWith(`${id}/diagnostics:`)) this.cache.delete(held);
        }
        await this.checkpoint(job);
      }
      else if (command !== "frame") this.cache.set(key, result);
      else if (!job.preparedOnly && parameters.resolution === "preview") {
        //frame review cache replaces these
        const suffix = key.slice(key.indexOf(":"));
        for (const held of this.framePreloads.keys()) {
          if (held.startsWith(`${id}/frames/`) && !held.endsWith(suffix)) { this.framePreloads.delete(held); this.cache.delete(held); }
        }
      } else if (job.preparedOnly && preloadingPixels && method === "GET") {
        const bytes = String((result as {pixels?: {data?: unknown}})?.pixels?.data ?? "").length * 2 + 4096;
        if (this.framePreloadBytes() + bytes <= 128 * 1024 ** 2) { this.cache.set(key, result); this.framePreloads.set(key, bytes); }
      }
      return json(result, command === "chart" && (result as Json)?.error ? 502 : 200);
    } catch (error) { return json({ error: detail(error) }, 422); }
  };
}
