// Auto mode: observations queued to be reviewed and reduced without a person, one at a time, in this tab.
// The queue only orders the work. Each observation still goes through the same review and run as any other.
import { scienceRuntimeNeedsReload } from "./api-response.ts";

/** waiting: not started. working: being opened, reviewed or reduced. done: EXOTIC finished.
 *  review: auto mode stopped and a person has to continue. failed: the import or the run failed. */
export type AutoQueueState = "waiting" | "working" | "done" | "review" | "failed";
export type AutoQueueItem = {
  id: string; name: string; addedAt: number; state: AutoQueueState;
  /** Where EXOTIC runs for this observation. */
  execution: "browser" | "server";
  /** Why it stopped, or what auto mode chose for it. */
  note?: string;
  /** How many times auto mode has run it again after a failure that was not about its data. */
  attempts?: number;
  /** When it was last run again, so the next try of a failed import waits a little. */
  retriedAt?: number;
  /** How many times a run cut off by a reload or a closed tab has been restored. */
  interruptions?: number;
  /** Failed because of the data itself: the short reason. Such a run is not tried again. */
  bad?: string;
  /** The account's assignment to a copy this browser lost was released once, to open the observation again. */
  reclaimed?: boolean;
  /** Stopped under the current rules. A stop saved without this came from older rules and is run once more. */
  rechecked?: boolean;
  /** Set once an entry stopped because the account no longer listed it as this browser's has been sent round again. */
  resynced?: boolean;
  /** Set once an entry that stopped at plate solving has been sent round again. */
  presolved?: boolean;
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

/** A person asked for what failed to be run again. Each goes back to waiting with a fresh count of tries.
 *  Bad data stays failed: the same frames give the same answer. */
export const retryFailedAuto = (items: AutoQueueItem[]): AutoQueueItem[] => items.some(item => item.state === "failed" && !item.bad)
  ? items.map(item => item.state === "failed" && !item.bad ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" } : item) : items;
/** The same for datasets the server would not import. */
export const retryFailedImports = (items: AutoImport[]): AutoImport[] => items.some(item => item.state === "failed")
  ? items.map(({ note, refusals, ...item }) => item.state === "failed" ? { ...item, state: "waiting" } : { ...item, ...(note === undefined ? {} : { note }), ...(refusals === undefined ? {} : { refusals }) }) : items;

/** Where a review that stopped leaves its queue entry. Unusable data ends it there; anything else waits for a person. */
export const autoReviewStop = (status: { message: string; bad?: string }): Pick<AutoQueueItem, "state" | "note" | "bad" | "rechecked"> =>
  status.bad ? { state: "failed", bad: status.bad, ...(status.message ? { note: status.message } : {}) } : { state: "review", note: status.message, rechecked: true };

export function autoQueueCounts(items: AutoQueueItem[]) {
  const count = (state: AutoQueueState) => items.filter(item => item.state === state).length;
  const bad = items.filter(item => item.state === "failed" && item.bad).length;
  return { waiting: count("waiting"), working: count("working"), done: count("done"), review: count("review"), failed: count("failed") - bad, bad };
}

/** A failed run is tried again this many times before auto mode gives up on it. */
export const AUTO_RETRIES = 2;
/** A run cut off by a reload is restored; this many times at most, in case the run itself is what ends the tab. */
export const AUTO_INTERRUPTIONS = 8;
const RETRY_PAUSE = 60_000;

/** Why a run failed, as far as auto mode is concerned.
 *  data: the frames cannot give a light curve, so running again changes nothing.
 *  person: someone has to supply or choose something.
 *  reload: this page holds outdated program files and must be reloaded.
 *  interrupted: the tab closed or reloaded mid-run.
 *  retry: anything else, such as a dropped connection or a stopped worker. */
export type AutoFailure = { kind: "data"; reason: string } | { kind: "person" } | { kind: "reload" } | { kind: "interrupted" } | { kind: "retry" };
const DATA_FAILURES: [RegExp, string][] = [
  [/No usable target measurement was found in any retained frame|could not measure the selected target in any frame/, "Target not measurable"],
  [/predicted mid-transit is outside these frames/, "No transit in these frames"],
  [/Fewer than \d+ usable measurements remain/, "Too few usable measurements"],
  [/Flux, uncertainty and airmass must be positive/, "Unusable measurements"],
  [/EXOTIC needs at least \d+ retained science frames|At least five frames are needed/, "Too few frames"],
  [/missing an observation timestamp|invalid exposure timing metadata/, "Frame times unusable"],
];
const PERSON_FAILURES = /no transiting-planet parameter row|Insufficient candidate information: |Report lacks refit metadata|requires comma-separated BJD_TDB|Ambiguous NASA target|Connect your AAVSO observer code/;
/** `note` is what auto mode recorded while reviewing, which says whether it accepted a saturation warning. */
export function autoFailure(job: Pick<JobFacts, "error" | "message">, note?: string): AutoFailure {
  const text = job.error ?? "";
  const data = DATA_FAILURES.find(([pattern]) => pattern.test(text));
  if (data) return { kind: "data", reason: data[1] === "Target not measurable" && /saturated/i.test(note ?? "") ? "Target saturated" : data[1] };
  if (PERSON_FAILURES.test(text)) return { kind: "person" };
  if (scienceRuntimeNeedsReload(text)) return { kind: "reload" };
  if (job.message === "Browser run interrupted") return { kind: "interrupted" };
  return { kind: "retry" };
}
/** The reason a failed observation's data is unusable, for its status label; null for any other failure. */
export function badDataReason(job: { state: string; error?: string | null; message?: string | null }, note?: string): string | null {
  if (job.state !== "failed") return null;
  const failure = autoFailure(job, note);
  return failure.kind === "data" ? failure.reason : null;
}

const OLDER_STOP = /^(Planet not identified\. Enter the full planet designation\.$|No predicted mid-transit of |These frames end about |NASA’s entry pairs .* use an observation that includes it\.$)/;
const UNASSIGNED_STOP = /Local observation not found\./;
const SOLVE_STOP = /^(Plate solving failed\.|Plate solving did not finish\.|The target star was not located on the solved image\.)/;
/** Reads a saved queue, dropping anything that is not a queue entry. */
export function parseAutoQueue(text: string | null): AutoQueueItem[] {
  if (!text) return [];
  try {
    const value: unknown = JSON.parse(text);
    if (!Array.isArray(value)) return [];
    return value.filter((item): item is AutoQueueItem => Boolean(item) && typeof item.id === "string" && typeof item.name === "string"
      && typeof item.addedAt === "number" && ["waiting", "working", "done", "review", "failed"].includes(item.state)
      && (item.execution === "browser" || item.execution === "server")).slice(0, 600)
      // These stops were for a person under older rules. The current ones settle most of them, so each runs once more.
      .map(item => item.state === "review" && !item.rechecked && OLDER_STOP.test(item.note ?? "")
        ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" as const, rechecked: true }
        // The account had stopped listing this as the browser's. The browser now takes it back, so it runs once more.
        : item.state === "review" && !item.resynced && UNASSIGNED_STOP.test(item.note ?? "")
          ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" as const, rechecked: item.rechecked, resynced: true }
        // Stopped at plate solving before the frames were judged. A sequence too short for a transit is now closed
        // before the solve, so each of these runs once more.
        : item.state === "review" && !item.presolved && SOLVE_STOP.test(item.note ?? "")
          ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" as const, rechecked: item.rechecked, resynced: item.resynced, presolved: true } : item);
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
export function autoReady(item: AutoQueueItem, facts: AutoFacts | undefined, device?: string | null, now = Date.now()): boolean {
  if (!facts) return false;
  if (item.execution === "browser" && (facts.local || facts.stored)) return true;
  // A failed import is the queue's to try again or give up on, after a pause since the last try.
  if (facts.account?.state === "failed" && !facts.account.execution) return !item.retriedAt || now - item.retriedAt >= RETRY_PAUSE;
  return facts.account?.state === "ready" && (item.execution === "server" || !facts.account.execution || !item.reclaimed && lostHere(facts.account, device));
}

/** An observation not yet run that auto mode can take: waiting for review, not a report, and not held by another device. */
export function autoCandidate(job: JobFacts, stored: boolean, device?: string | null): boolean {
  if (job.sourceName?.toLowerCase().endsWith(".txt")) return false;
  // A run that failed for a reason other than its data is worth another try.
  if (job.state === "failed" && (stored || !job.execution)) return ["retry", "interrupted"].includes(autoFailure(job).kind);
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
    // A person started it: it is no longer the queue's to run. For one the queue has stopped on, only a run this
    // tab can see counts: after a reload the account still calls an interrupted run "running".
    if (reducing(job) && (item.state === "waiting" || known.local || !known.stored)) { changed = true; return []; }
    // Stopped as held elsewhere, when the holder is this browser: its copy is saved here after all (the list of
    // saved copies had not loaded), or was lost mid-open and can be taken back.
    if (item.state === "review" && item.note === AUTO_HELD_NOTE && !item.reclaimed && (known.local || known.stored || lostHere(known.account, device))) return settle("waiting");
    if (item.state === "waiting" && !known.local && !known.stored && job.state === "cancelled") return settle("review", "Stopped.");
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
  | { kind: "restore"; count: "attempts" | "interruptions" } // a failed run in this browser: restore it and run it again
  | { kind: "again" }                     // a failed import or server run: ask the account to try it again
  | { kind: "reclaim"; attempt: string }  // release the account's assignment to a copy this browser lost, then open again
  | { kind: "settle"; state: "done" | "review" | "failed"; note?: string; bad?: string };

/** What to do with a failed run: try it again unless its data is the reason or a person is needed. */
function failedStep(item: AutoQueueItem, job: JobFacts, where: "local" | "account"): AutoStep {
  const failure = autoFailure(job, item.note), note = job.error || job.message || (where === "account" && (job.progress ?? 0) < 19 ? "Import failed." : "The run failed.");
  if (failure.kind === "data") return { kind: "settle", state: "failed", note, bad: failure.reason };
  if (failure.kind === "person") return { kind: "settle", state: "review", note };
  if (failure.kind === "reload") return { kind: "wait", message: "Reload this page to continue" };
  if (failure.kind === "interrupted" && where === "local") {
    return (item.interruptions ?? 0) < AUTO_INTERRUPTIONS ? { kind: "restore", count: "interruptions" } : { kind: "settle", state: "failed", note };
  }
  if ((item.attempts ?? 0) >= AUTO_RETRIES) return { kind: "settle", state: "failed", note: `${note} Tried ${AUTO_RETRIES + 1} times.` };
  return where === "local" ? { kind: "restore", count: "attempts" } : { kind: "again" };
}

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
    if (account.state === "cancelled") return { kind: "settle", state: "review", note: "Stopped." };
    if (account.execution) return { kind: "settle", state: "review", note: AUTO_HELD_NOTE };
    if (account.state === "failed") return failedStep(item, account, "account");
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
  if (job.state === "failed") return failedStep(item, job, item.execution === "browser" ? "local" : "account");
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
  /** Shown in its Observations row until it is imported. */
  night?: string; frames?: number;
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
export function addAutoImport(items: AutoImport[], added: Pick<AutoImport, "provider" | "runId" | "name" | "query" | "night" | "frames">, now = Date.now()): AutoImport[] {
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
      && item.provider in AUTO_IMPORT_ENDPOINT && item.key === autoImportKey(item.provider, item.runId) && (item.state === "waiting" || item.state === "failed")
      // An older version kept a pick whose dataset was already in the workspace as a failure.
      && !(item.state === "failed" && item.note === "Already in your workspace.")).slice(0, AUTO_IMPORT_LIMIT);
  } catch { return []; }
}

/** What the server's answer to an import request means for the queue. */
export type AutoImportOutcome<Job> = { kind: "imported"; job: Job } | { kind: "present" } | { kind: "later"; message: string; hold?: boolean } | { kind: "failed"; message: string };
export function autoImportOutcome<Job extends { id: string }>(status: number, body: unknown): AutoImportOutcome<Job> {
  const fields = body && typeof body === "object" ? body as { job?: Job; error?: unknown; confirmationRequired?: unknown; storageLimit?: unknown; updating?: unknown;
    history?: unknown; matches?: unknown; submissionCheckError?: unknown } : null;
  const message = typeof fields?.error === "string" && fields.error ? fields.error : typeof body === "string" && body.trim() && body.length < 300 ? body.trim() : "";
  if (status >= 200 && status < 300) return fields?.job && typeof fields.job.id === "string" ? { kind: "imported", job: fields.job } : { kind: "failed", message: "The import did not start." };
  // The queue does not import a dataset a second time; that stays a person's choice, from the archive list.
  if (status === 409 && fields?.confirmationRequired) {
    const listed = (value: unknown) => Array.isArray(value) && value.length > 0;
    // The check for an earlier copy did not finish, so nothing is known yet.
    if (fields.submissionCheckError && !listed(fields.history) && !listed(fields.matches)) return { kind: "later", message: "Checking for an earlier copy." };
    // Already in the workspace or at AAVSO: the pick has nothing left to do and leaves the list.
    return { kind: "present" };
  }
  // The account holds its allowance of unreduced data. The queue reduces what it has, so the pick waits for as long as that takes.
  if (status === 409 && fields?.storageLimit) return { kind: "later", hold: true, message: message || "Waiting for room in your account." };
  // A deployment is letting running work finish. The pick waits for it without using up its tries.
  if (fields?.updating) return { kind: "later", hold: true, message: "Waiting for a site update." };
  // No room yet, or a passing fault: the dataset keeps its place and is tried again.
  if ([408, 409, 429, 500, 502, 503, 504].includes(status)) return { kind: "later", message: message || "The server has no room for another import yet." };
  if (status === 401) return { kind: "failed", message: "Sign in again, then add it to the queue." };
  return { kind: "failed", message: message || "This dataset cannot be imported." };
}

/** Records the outcome on the waiting list: imported ones leave it, refused ones wait, the rest say why they failed. */
export function settleAutoImport(items: AutoImport[], key: string, outcome: { kind: "imported" } | { kind: "present" } | { kind: "later" | "failed"; message: string; hold?: boolean }): AutoImport[] {
  if (outcome.kind === "imported" || outcome.kind === "present") return removeAutoImport(items, key);
  if (outcome.kind === "later" && outcome.hold) return items;
  return items.map(item => {
    if (item.key !== key) return item;
    const refusals = (item.refusals ?? 0) + 1;
    return outcome.kind === "later" && refusals < IMPORT_REFUSALS ? { ...item, refusals } : { ...item, state: "failed" as const, note: outcome.message, refusals: undefined };
  });
}
