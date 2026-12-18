// Auto mode: observations queued to be reviewed and reduced without a person, one at a time, in this tab.
// The queue only orders the work. Each observation still goes through the same review and run as any other.

/** waiting: not started. working: being opened, reviewed or reduced. done: EXOTIC finished.
 *  review: auto mode stopped and a person has to continue. failed: the import or the run failed. */
export type AutoQueueState = "waiting" | "working" | "done" | "review" | "failed";
export type AutoQueueItem = {
  id: string; name: string; addedAt: number; state: AutoQueueState;
  /** Where EXOTIC runs for this observation. */
  execution: "browser" | "server";
  /** Why it stopped, or what auto mode chose for it. */
  note?: string;
  /** A run cut off by a reload is restored once. */
  retried?: boolean;
  /** The account's assignment to a copy this browser lost was released once, to open the observation again. */
  reclaimed?: boolean;
};

export const AUTO_QUEUE_LIMIT = 200;
const finished = (state: AutoQueueState) => state === "done" || state === "review" || state === "failed";

/** The observation the queue is on: the one already started, else the oldest waiting one whose data is ready.
 *  One still downloading does not hold up those behind it. `skip` is the observation a person has open. */
export function currentAutoItem(items: AutoQueueItem[], ready: (item: AutoQueueItem) => boolean = () => true, skip?: string): AutoQueueItem | null {
  return items.find(item => item.state === "working") ?? items.find(item => item.state === "waiting" && item.id !== skip && ready(item)) ?? null;
}

/** Adds an observation once. A finished entry for the same observation is replaced so it runs again. */
export function enqueueAuto(items: AutoQueueItem[], added: Pick<AutoQueueItem, "id" | "name" | "execution">, now = Date.now()): AutoQueueItem[] {
  const existing = items.find(item => item.id === added.id);
  if (existing && !finished(existing.state)) return items;
  const rest = items.filter(item => item.id !== added.id);
  if (rest.filter(item => !finished(item.state)).length >= AUTO_QUEUE_LIMIT) return items;
  return [...rest, { ...added, addedAt: now, state: "waiting" }];
}

export function updateAutoItem(items: AutoQueueItem[], id: string, changes: Partial<Omit<AutoQueueItem, "id">>): AutoQueueItem[] {
  const index = items.findIndex(item => item.id === id);
  if (index < 0 || Object.entries(changes).every(([key, value]) => items[index][key as keyof AutoQueueItem] === value)) return items;
  return items.map((item, i) => i === index ? { ...item, ...changes } : item);
}

/** Adds a choice auto mode made to an observation's note, once. */
export const appendAutoNote = (existing: string | undefined, note: string | undefined) => !note || existing?.includes(note) ? existing : existing ? `${existing} · ${note}` : note;

/** Forgets where auto mode stopped, so those observations are tried again. */
export const retryStoppedAuto = (items: AutoQueueItem[]) => items.some(item => item.state === "review" || item.state === "failed")
  ? items.filter(item => item.state !== "review" && item.state !== "failed") : items;

export function autoQueueCounts(items: AutoQueueItem[]) {
  const count = (state: AutoQueueState) => items.filter(item => item.state === state).length;
  return { waiting: count("waiting"), working: count("working"), done: count("done"), review: count("review"), failed: count("failed") };
}

/** Reads a saved queue, dropping anything that is not a queue entry. */
export function parseAutoQueue(text: string | null): AutoQueueItem[] {
  if (!text) return [];
  try {
    const value: unknown = JSON.parse(text);
    if (!Array.isArray(value)) return [];
    return value.filter((item): item is AutoQueueItem => Boolean(item) && typeof item.id === "string" && typeof item.name === "string"
      && typeof item.addedAt === "number" && ["waiting", "working", "done", "review", "failed"].includes(item.state)
      && (item.execution === "browser" || item.execution === "server")).slice(0, 600);
  } catch { return []; }
}

/** `execution` is set on an account record while a browser holds the observation. */
export type JobFacts = { state: string; progress?: number; message?: string | null; error?: string | null; synced?: boolean; syncError?: string; sourceName?: string;
  execution?: { runtime?: string; deviceId?: string; attempt?: string } | null };
export const AUTO_HELD_NOTE = "Open on another browser or device. Finish it there, or open it here to move it.";
/** The account says a browser holds this observation, and it is this one. With no copy saved here, the copy
 *  was lost when a tab closed or crashed mid-open, and nothing else is working on the observation. */
const lostHere = (account: JobFacts | undefined, device: string | null | undefined) => Boolean(device && account && ["ready", "failed", "cancelled"].includes(account.state)
  && account.execution?.runtime === "browser" && account.execution.deviceId === device && account.execution.attempt);
/** What is known about a queued observation: the copy this tab controls, the account's record, and whether
 *  this browser stores its files at all. */
export type AutoFacts = { local?: JobFacts; account?: JobFacts; stored: boolean };

const opening = (job: JobFacts) => ["queued", "running", "uploading"].includes(job.state) && (job.progress ?? 0) < 19;
const reducing = (job: JobFacts) => ["queued", "running"].includes(job.state) && (job.progress ?? 0) >= 19;

/** A waiting observation can start once its files are in this browser or its download to the account has finished. */
export function autoReady(item: AutoQueueItem, facts: AutoFacts | undefined, device?: string | null): boolean {
  if (!facts) return false;
  if (item.execution === "browser" && (facts.local || facts.stored)) return true;
  return facts.account?.state === "ready" && (item.execution === "server" || !facts.account.execution || !item.reclaimed && lostHere(facts.account, device));
}

/** An observation not yet run that auto mode can take: waiting for review, not a report, and not held by another device. */
export function autoCandidate(job: JobFacts, stored: boolean, device?: string | null): boolean {
  if (job.sourceName?.toLowerCase().endsWith(".txt")) return false;
  if (stored) return job.state === "ready" || opening(job);
  return job.state === "ready" && (!job.execution || lostHere(job, device));
}

/** Brings the queue in line with the observations themselves: drops entries whose observation is gone or was
 *  started by hand, and settles ones that finished or failed outside the queue. `facts` returns undefined for
 *  an observation that no longer exists. */
export function reconcileAuto(items: AutoQueueItem[], facts: (id: string) => AutoFacts | undefined, now = Date.now(), device?: string | null): AutoQueueItem[] {
  let changed = false;
  const next = items.flatMap((item): AutoQueueItem[] => {
    const known = facts(item.id);
    // One just added may not be in the lists yet.
    if (!known) { if (now - item.addedAt < 60_000) return [item]; changed = true; return []; }
    if (item.state === "working" || item.state === "done") return [item];
    const job = known.local ?? known.account;
    if (!job) return [item];
    const settle = (state: AutoQueueState, note?: string): AutoQueueItem[] => { changed = true; return [{ ...item, state, note }]; };
    if (job.state === "succeeded") return settle("done", item.state === "waiting" ? undefined : item.note);
    // A person started it: it is no longer the queue's to run.
    if (reducing(job)) { changed = true; return []; }
    // Stopped as held elsewhere, when the holder is this browser: its copy is saved here after all (the list of
    // saved copies had not loaded), or was lost mid-open and can be taken back.
    if (item.state === "review" && item.note === AUTO_HELD_NOTE && !item.reclaimed && (known.local || known.stored || lostHere(known.account, device))) return settle("waiting");
    if (item.state === "waiting" && !known.local && !known.stored) {
      if (job.state === "failed") return settle("failed", job.error || job.message || "Import failed.");
      if (job.state === "cancelled") return settle("review", "Stopped.");
    }
    return [item];
  });
  return changed ? next : items;
}

/** What the queue does next for its current observation, from the observation's own status.
 *  `local` is this browser's copy, `account` the account's record. */
export type AutoStep =
  | { kind: "wait"; message: string }
  | { kind: "open" }                      // bring the observation into this browser and inspect it
  | { kind: "review" }                    // run the review steps
  | { kind: "restore" }                   // a run cut off by a reload: restore it once
  | { kind: "reclaim"; attempt: string }  // release the account's assignment to a copy this browser lost, then open again
  | { kind: "settle"; state: "done" | "review" | "failed"; note?: string };

export function autoStep(item: AutoQueueItem, local: JobFacts | undefined, account: JobFacts | undefined, stored = false, device?: string | null): AutoStep {
  const job = item.execution === "browser" ? local : account;
  if (item.execution === "browser" && !local) {
    if (account?.state === "succeeded") return { kind: "settle", state: "done" };
    // Files saved in this browser open from here, whatever the account knows of them.
    if (stored) return { kind: "open" };
    // Otherwise the files come from the account, which hands them over only once its own download and
    // inspection have finished. Until its record says so, wait: asking early is refused.
    if (!account) return { kind: "wait", message: "Opening" };
    if (!item.reclaimed && lostHere(account, device)) return { kind: "reclaim", attempt: account.execution!.attempt! };
    if (account.state === "failed") return { kind: "settle", state: "failed", note: account.error || account.message || "Import failed." };
    if (account.state === "cancelled") return { kind: "settle", state: "review", note: "Stopped." };
    if (account.execution) return { kind: "settle", state: "review", note: AUTO_HELD_NOTE };
    if (account.state !== "ready") return { kind: "wait", message: account.message || (opening(account) ? "Importing" : "Running EXOTIC") };
    return { kind: "open" };
  }
  if (!job) return { kind: "wait", message: "Opening" };
  if (job.state === "ready") return { kind: "review" };
  if (job.state === "succeeded") {
    // Results are saved to the account before the next observation starts, so two runs never hold memory at once.
    if (item.execution === "browser" && !job.synced && !job.syncError) return { kind: "wait", message: "Saving results" };
    return { kind: "settle", state: "done", ...(job.syncError ? { note: `Results not saved to the account: ${job.syncError}` } : {}) };
  }
  if (job.state === "failed") {
    if (item.execution === "browser" && !item.retried && job.message === "Browser run interrupted") return { kind: "restore" };
    return { kind: "settle", state: "failed", note: job.error || job.message || "The run failed." };
  }
  if (job.state === "cancelled") return { kind: "settle", state: "review", note: "Stopped." };
  if (["queued", "running", "uploading"].includes(job.state)) return { kind: "wait", message: job.message || (opening(job) ? "Opening" : "Running EXOTIC") };
  return { kind: "wait", message: job.message || "Waiting" };
}

// Archive datasets picked for the queue but not yet imported. The server takes only a few imports at a time
// (five waiting on the worker, ten unopened per account), so the queue keeps the rest here and starts each
// one as the observations ahead of it are run. Picking is never limited by the server's room.
export type AutoImportProvider = "microobservatory" | "lco" | "liverpool";
export type AutoImport = {
  key: string; provider: AutoImportProvider; runId: string; name: string; addedAt: number;
  /** The archive search that listed the run, which LCO and Liverpool need to find it again. */
  query?: unknown;
  state: "waiting" | "failed";
  /** Why it could not be imported. */
  note?: string;
  /** How many times the server has had no room for it. */
  refusals?: number;
};
/** Imports are started only this far ahead of the observation being run, so few datasets sit on the server unrun. */
export const AUTO_IMPORT_AHEAD = 3;
export const AUTO_IMPORT_ENDPOINT: Record<AutoImportProvider, string> = { microobservatory: "/api/microobservatory", lco: "/api/lco", liverpool: "/api/liverpool" };
export const AUTO_IMPORT_LIMIT = 2000;
const IMPORT_REFUSALS = 120;
export const autoImportKey = (provider: AutoImportProvider, runId: string) => `${provider}:${runId}`;

/** Adds a dataset once. One that failed before is tried again. */
export function addAutoImport(items: AutoImport[], added: Pick<AutoImport, "provider" | "runId" | "name" | "query">, now = Date.now()): AutoImport[] {
  const key = autoImportKey(added.provider, added.runId);
  if (items.some(item => item.key === key && item.state === "waiting") || items.length >= AUTO_IMPORT_LIMIT) return items;
  return [...items.filter(item => item.key !== key), { ...added, key, addedAt: now, state: "waiting" }];
}
export const removeAutoImport = (items: AutoImport[], key: string) => items.some(item => item.key === key) ? items.filter(item => item.key !== key) : items;

export function parseAutoImports(text: string | null): AutoImport[] {
  if (!text) return [];
  try {
    const value: unknown = JSON.parse(text);
    if (!Array.isArray(value)) return [];
    return value.filter((item): item is AutoImport => Boolean(item) && typeof item.runId === "string" && typeof item.name === "string" && typeof item.addedAt === "number"
      && item.provider in AUTO_IMPORT_ENDPOINT && item.key === autoImportKey(item.provider, item.runId) && (item.state === "waiting" || item.state === "failed")).slice(0, AUTO_IMPORT_LIMIT);
  } catch { return []; }
}

/** What the server's answer to an import request means for the queue. */
export type AutoImportOutcome<Job> = { kind: "imported"; job: Job } | { kind: "later"; message: string } | { kind: "failed"; message: string };
export function autoImportOutcome<Job extends { id: string }>(status: number, body: unknown): AutoImportOutcome<Job> {
  const fields = body && typeof body === "object" ? body as { job?: Job; error?: unknown; confirmationRequired?: unknown } : null;
  const message = typeof fields?.error === "string" && fields.error ? fields.error : typeof body === "string" && body.trim() && body.length < 300 ? body.trim() : "";
  if (status >= 200 && status < 300) return fields?.job && typeof fields.job.id === "string" ? { kind: "imported", job: fields.job } : { kind: "failed", message: "The import did not start." };
  // The queue does not import a dataset a second time; that stays a person's choice, from the archive list.
  if (status === 409 && fields?.confirmationRequired) return { kind: "failed", message: "Already in your workspace." };
  // No room yet, or a passing fault: the dataset keeps its place and is tried again.
  if ([408, 409, 429, 500, 502, 503, 504].includes(status)) return { kind: "later", message: message || "The server has no room for another import yet." };
  if (status === 401) return { kind: "failed", message: "Sign in again, then add it to the queue." };
  return { kind: "failed", message: message || "This dataset cannot be imported." };
}

/** Records the outcome on the waiting list: imported ones leave it, refused ones wait, the rest say why they failed. */
export function settleAutoImport(items: AutoImport[], key: string, outcome: { kind: "imported" } | { kind: "later" | "failed"; message: string }): AutoImport[] {
  if (outcome.kind === "imported") return removeAutoImport(items, key);
  return items.map(item => {
    if (item.key !== key) return item;
    const refusals = (item.refusals ?? 0) + 1;
    return outcome.kind === "later" && refusals < IMPORT_REFUSALS ? { ...item, refusals } : { ...item, state: "failed" as const, note: outcome.message, refusals: undefined };
  });
}
