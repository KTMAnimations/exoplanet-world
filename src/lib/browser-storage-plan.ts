//decide what browser copies can go

//unfinished copies last six hours
export const LOCAL_IDLE_MS = 6 * 60 * 60_000;
//ended runs wait an hour
export const ENDED_IDLE_MS = 60 * 60_000;
//deleted runs wait ten minutes
export const SETTLE_MS = 10 * 60_000;
//api lists at most this many
export const ACCOUNT_LIST_LIMIT = 1000;

export type StoredJob = { id: string; userId: string; state: string; updatedAt?: string | null; serverMode?: boolean; synced?: boolean;
  accountResults?: boolean; registered?: boolean; hasSnapshot?: boolean };
export type StoredDownload = { id: string; userId: string; observation: string; updatedAt?: number | null };
export type AccountJob = { id: string; state: string };
export type StorageStep =
  | { kind: "forget"; id: string; userId: string; why: string }
  | { kind: "slim"; id: string; userId: string }
  | { kind: "drop-download"; id: string; userId: string; why: string };

const FINAL = new Set(["succeeded", "failed", "cancelled"]);
const age = (now: number, at: string | number | null | undefined) => {
  const time = typeof at === "number" ? at : at ? Date.parse(at) : NaN;
  return Number.isFinite(time) ? now - time : Infinity;
};
//results only this browser holds
export const unsavedResults = (job: Pick<StoredJob, "state" | "serverMode" | "synced" | "accountResults">) => job.state === "succeeded" && !job.serverMode && !job.synced && !job.accountResults;
const accountHeld = (job: StoredJob) => Boolean(job.serverMode || job.synced || job.accountResults);

//observation id inside a download record
export function downloadObservation(id: string, userId: string): string | null {
  const prefix = `download:${userId}:`;
  if (!id.startsWith(prefix)) return null;
  const rest = id.slice(prefix.length);
  return rest.startsWith("recovered:") ? rest.split(":")[1] ?? null : rest;
}

export function browserStoragePlan({ jobs, downloads, userId, account, queued = new Set(), now = Date.now() }: {
  jobs: readonly StoredJob[]; downloads: readonly StoredDownload[]; userId: string;
  account: readonly AccountJob[] | null; queued?: ReadonlySet<string>; now?: number;
}): StorageStep[] {
  //missing from short list proves nothing
  const complete = account !== null && account.length < ACCOUNT_LIST_LIMIT;
  const server = new Map((account ?? []).map(job => [job.id, job]));
  const steps: StorageStep[] = [];
  const forgotten = new Set<string>();
  for (const job of jobs) {
    if (unsavedResults(job)) continue;
    const idle = age(now, job.updatedAt);
    const own = job.userId === userId && account !== null;
    const held = own ? server.get(job.id) : undefined;
    let why: string | null = null;
    if (idle >= LOCAL_IDLE_MS) why = "idle six hours";
    else if (own && complete && !held && idle >= SETTLE_MS && job.registered !== false) why = "deleted from account";
    else if (held?.state === "succeeded" && job.state !== "succeeded" && idle >= SETTLE_MS) why = "finished elsewhere";
    else if (held && FINAL.has(held.state) && held.state !== "succeeded" && !queued.has(job.id) && idle >= ENDED_IDLE_MS) why = "run ended";
    if (why) { steps.push({ kind: "forget", id: job.id, userId: job.userId, why }); forgotten.add(`${job.userId}:${job.id}`); continue; }
    if (job.hasSnapshot && job.state === "succeeded" && accountHeld(job)) steps.push({ kind: "slim", id: job.id, userId: job.userId });
  }
  const recorded = new Set(jobs.map(job => `${job.userId}:${job.id}`));
  for (const download of downloads) {
    const key = `${download.userId}:${download.observation}`;
    //forgetting removes its rows too
    if (forgotten.has(key) || recorded.has(key) || download.updatedAt == null) continue;
    const idle = age(now, download.updatedAt);
    const own = download.userId === userId && account !== null;
    const held = own ? server.get(download.observation) : undefined;
    let why: string | null = null;
    if (idle >= LOCAL_IDLE_MS) why = "idle six hours";
    else if (own && complete && !held && idle >= SETTLE_MS) why = "deleted from account";
    else if (held && FINAL.has(held.state) && !queued.has(download.observation) && idle >= ENDED_IDLE_MS) why = "run ended";
    if (why) steps.push({ kind: "drop-download", id: download.id, userId: download.userId, why });
  }
  return steps;
}
