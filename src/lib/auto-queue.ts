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
};

export const AUTO_QUEUE_LIMIT = 50;
const finished = (state: AutoQueueState) => state === "done" || state === "review" || state === "failed";

/** The observation the queue is on: the one already started, else the oldest still waiting. */
export function currentAutoItem(items: AutoQueueItem[]): AutoQueueItem | null {
  return items.find(item => item.state === "working") ?? items.find(item => item.state === "waiting") ?? null;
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

export const removeAutoItem = (items: AutoQueueItem[], id: string) => items.some(item => item.id === id) ? items.filter(item => item.id !== id) : items;
export const clearFinishedAuto = (items: AutoQueueItem[]) => items.some(item => finished(item.state)) ? items.filter(item => !finished(item.state)) : items;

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
      && (item.execution === "browser" || item.execution === "server")).slice(0, 200);
  } catch { return []; }
}

/** `execution` is set on an account record while a browser holds the observation. */
type JobFacts = { state: string; progress?: number; message?: string | null; error?: string | null; synced?: boolean; syncError?: string; execution?: unknown };

/** What the queue does next for its current observation, from the observation's own status.
 *  `local` is this browser's copy, `account` the account's record. */
export type AutoStep =
  | { kind: "wait"; message: string }
  | { kind: "open" }                      // bring the observation into this browser and inspect it
  | { kind: "review" }                    // run the review steps
  | { kind: "restore" }                   // a run cut off by a reload: restore it once
  | { kind: "settle"; state: "done" | "review" | "failed"; note?: string };

export function autoStep(item: AutoQueueItem, local: JobFacts | undefined, account: JobFacts | undefined): AutoStep {
  const opening = (job: JobFacts) => ["queued", "running", "uploading"].includes(job.state) && (job.progress ?? 0) < 19;
  const job = item.execution === "browser" ? local : account;
  if (item.execution === "browser" && !local) {
    if (account?.state === "succeeded") return { kind: "settle", state: "done" };
    // The archive is still being downloaded to the account; it comes to this browser when that finishes.
    if (account && !account.execution) {
      if (opening(account)) return { kind: "wait", message: account.message || "Importing" };
      if (account.state === "failed") return { kind: "settle", state: "failed", note: account.error || account.message || "Import failed." };
      if (account.state === "cancelled") return { kind: "settle", state: "review", note: "Stopped." };
    }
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
