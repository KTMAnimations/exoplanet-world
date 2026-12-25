// Auto mode: observations queued to be reviewed and reduced without a person, several at a time, in this tab.
// The queue only orders the work. Each observation still goes through the same review and run as any other,
// in its own worker.
import { scienceRuntimeNeedsReload } from "./api-response.ts";
import { archiveProviderOf, isArchiveSource, type ArchiveProvider } from "./archive-providers.ts";
import type { JobRecord } from "./jobs.ts";
import { reductionProgress } from "./reduction-progress.ts";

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
  /** How many times the account's assignment to a copy no browser is working on was released, to open the
   *  observation here again. */
  reclaims?: number;
  /** Saved by older rules, which released that assignment once at most: counts as one release. */
  reclaimed?: boolean;
  /** Stopped under the current rules. A stop saved without this came from older rules and is run once more. */
  rechecked?: boolean;
  /** Set once an entry stopped because the account no longer listed it as this browser's has been sent round again. */
  resynced?: boolean;
  /** Set once an entry that stopped at plate solving has been sent round again. */
  presolved?: boolean;
  /** Set once an entry that stopped because its frames had expired has been sent round again. */
  refetched?: boolean;
  /** How many times a stop that was neither the data's nor a person's to clear has sent this entry round again. */
  stops?: number;
};

export const AUTO_QUEUE_LIMIT = 200;
const finished = (state: AutoQueueState) => state === "done" || state === "review" || state === "failed";

/** Auto mode never works on more observations than this at once, however many cores the computer has. */
export const AUTO_LANES_LIMIT = 6;
/** What this browser can work on at once. `lanes` counts observations: one processor core each, with two cores
 *  left for the page and the rest of the computer. `memory` is what their workers may hold together, in GiB,
 *  judged from what the browser reports about the device. Chrome reports 8 for 8 GB and for anything larger, so
 *  the allowance for 8 is one an 8 GB computer can give; a browser that reports nothing is given less. */
export type AutoCapacity = { lanes: number; memory: number };
export function autoCapacity(cores: number | undefined, memoryGB: number | undefined): AutoCapacity {
  const usable = typeof cores === "number" && Number.isFinite(cores) && cores > 0 ? Math.floor(cores) : 2;
  const memory = typeof memoryGB !== "number" || !Number.isFinite(memoryGB) ? 2 : memoryGB >= 8 ? 4 : memoryGB >= 4 ? 2 : 0.75;
  return { lanes: Math.max(1, Math.min(AUTO_LANES_LIMIT, usable - 2)), memory };
}
const SERIAL: AutoCapacity = { lanes: 1, memory: Infinity };

/** Roughly what one observation's worker comes to hold, in GiB. EXOTIC reads each frame as 8-byte numbers and
 *  aligns it against another, so the peak follows the pixels in a frame, judged here from the bytes per frame:
 *  MicroObservatory frames are stored whole, LCO, Liverpool, ESO and NOIRLab frames compressed losslessly
 *  (counted as about one byte a pixel), and an uploaded ZIP may be packed tighter than either. The account records
 *  an archive import's size only once this browser has registered its copy, so a night not opened yet is judged by
 *  its archive: MicroObservatory and NOIRLab frames are small, LCO frames large and ESO frames mid-sized. Any other
 *  unknown size counts as mid-sized. */
export function autoWeight(job: { sourceName?: string; sourceSize?: number | null; frameCount?: number | null } | undefined): number {
  const frames = job?.frameCount ?? 0, bytes = job?.sourceSize ?? 0, archive = archiveProviderOf(job?.sourceName);
  if (!(frames > 0) || !(bytes > 0)) return archive === "microobservatory" || archive === "noirlab" ? 0.6 : archive === "lco" ? 2.5 : 1.2;
  const perFrame = bytes / frames / 1048576;
  const megapixels = archive === "microobservatory" ? perFrame / 2 : archive ? perFrame : perFrame * 2;
  return megapixels <= 1.5 ? 0.6 : megapixels <= 6 ? 1.2 : 2.5;
}
/** A run in this browser on its last try after failures that were not about its data, or one that has ended the
 *  tab twice, is run with no other observation beside it, so a shortage of memory cannot be the reason again.
 *  The first try after a failure keeps its place among the others: one outage fails every run in hand at once. */
export const autoAlone = (item: Pick<AutoQueueItem, "execution" | "attempts" | "interruptions">) =>
  item.execution === "browser" && ((item.attempts ?? 0) > 1 || (item.interruptions ?? 0) > 1);

/** The observations the queue is on: every one already started, then the oldest waiting ones whose data is
 *  ready, while a lane is free and their workers fit in memory together. One still downloading does not hold up
 *  those behind it. One that does not fit waits for room and holds back those behind it, so it is not passed
 *  over for good. What has been started is never set aside for room: its worker holds its memory either way.
 *  One to be run alone waits for the others to finish, and nothing new is begun meanwhile. A server run takes
 *  no lane and no memory here, and one at a time is sent, as the server runs one at a time. `weight` is an
 *  observation's share of memory; `skip` is the observation a person has open. */
export function currentAutoItems(items: AutoQueueItem[], ready: (item: AutoQueueItem) => boolean = () => true, capacity: AutoCapacity = SERIAL,
  weight: (item: AutoQueueItem) => number = () => 0, skip?: string): AutoQueueItem[] {
  const working = items.filter(item => item.state === "working");
  const alone = working.filter(autoAlone);
  const chosen = working.filter(item => !autoAlone(item));
  if (alone.length) return chosen.length ? chosen : [alone[0]];
  let local = 0, used = 0, server = false;
  for (const item of chosen) {
    if (item.execution === "server") server = true;
    else { local += 1; used += weight(item); }
  }
  for (const item of items) {
    if (item.state !== "waiting" || item.id === skip || !ready(item)) continue;
    if (autoAlone(item)) { if (!chosen.length) chosen.push(item); break; }
    if (item.execution === "server") {
      if (!server) { server = true; chosen.push(item); }
      continue;
    }
    const cost = weight(item);
    if (local && (local >= capacity.lanes || used + cost > capacity.memory)) break;
    local += 1; used += cost; chosen.push(item);
  }
  return chosen;
}
/** The next night to copy into this browser while the observations in hand reduce: the first waiting archive
 *  import that runs here and has no copy here yet, once every observation in hand has its own copy. `ready` says
 *  the server has finished importing it; before that its frames are copied as they arrive. */
export function autoDownloadAhead(items: AutoQueueItem[], lanes: AutoQueueItem[], jobs: readonly JobRecord[],
  openHere: ReadonlySet<string>, savedHere: ReadonlySet<string>): { id: string; ready: boolean } | null {
  if (!lanes.length || lanes.some(item => item.execution === "browser" && !openHere.has(item.id))) return null;
  const taken = new Set(lanes.map(item => item.id));
  const next = items.find(item => item.state === "waiting" && item.execution === "browser" && !taken.has(item.id) && !savedHere.has(item.id));
  const job = next && jobs.find(record => record.id === next.id);
  if (!job || !isArchiveSource(job.sourceName) || job.progress >= 19 || !["queued", "running", "ready"].includes(job.state)) return null;
  return { id: job.id, ready: job.state === "ready" };
}
/** The first of them, for a queue that works on one at a time. */
export function currentAutoItem(items: AutoQueueItem[], ready: (item: AutoQueueItem) => boolean = () => true, skip?: string): AutoQueueItem | null {
  return currentAutoItems(items, ready, SERIAL, () => 0, skip)[0] ?? null;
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

/** Why the watchdog set an observation aside. It describes that pass only: once the observation is taken up
 *  again, or finishes, the note goes. */
export const AUTO_STALL_NOTE = "Auto mode made no progress on this observation for 15 minutes, even after reloading the page.";
export const withoutStallNote = (note: string | undefined) => {
  const kept = note?.split(" · ").filter(part => part !== AUTO_STALL_NOTE).join(" · ");
  return kept || undefined;
};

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

// Stops only a person can clear: an account, a value or a file the site does not have, or the person's own choice.
const PERSON_STOPS = /^(Connect your AAVSO observer code\.|Choose the observation filter\.|Planet not identified\.|Insufficient candidate information: |Open this report to refit it\.|Left for you to review\.|Stopped\.|Open on another browser or device\.|The copy in this browser was lost )/;
// Stops that say these frames cannot give a light curve, with the short reason shown on the row.
const DATA_STOPS: [RegExp, string][] = [
  [/could not match this star field|returned no usable plate solution/, "Star field not recognised"],
  [/^The target star was not located on the solved image\./, "Target star not found"],
  [/^No comparison stars were suggested\./, "No comparison stars"],
  [/frames are flagged\. Excluding them leaves \d+, too few for EXOTIC\./, "Too few usable frames"],
  [/^No frame can serve as the reference image\./, "No usable reference frame"],
];
const dataStop = (message: string) => DATA_STOPS.find(([pattern]) => pattern.test(message))?.[1];
// What the site says while it restarts or is busy. That passes within minutes, so these runs keep trying for longer.
// "Check your connection" is how a dropped request reads once worded for the page.
const PASSING_STOP = /Service unavailable|Request timed out|Too many requests|Try again shortly|The site is updating|Failed to fetch|NetworkError|Load failed|network error|Check your connection|Wait for the current calculation to finish/i;
/** The pause before each further run of an entry that stopped for a passing reason: about 45 minutes in all. */
const PASSING_PAUSES = [60_000, 180_000, 600_000, 1_800_000];
const stopPause = (stops: number) => PASSING_PAUSES[Math.min(stops, PASSING_PAUSES.length) - 1];
/** True while an entry that stopped for a reason other than its data waits out the pause before its next run. */
export const autoStopPaused = (item: Pick<AutoQueueItem, "stops" | "retriedAt">, now = Date.now()) => Boolean(item.stops && item.retriedAt && now - item.retriedAt < stopPause(item.stops));
/** Where a review that stopped leaves its queue entry. Auto mode ends an observation as done or as bad data.
 *  Unusable data ends it as bad data. A stop only a person can clear waits for them. Anything else is the site's
 *  failure: it runs again after a pause, once, or up to four times over about 45 minutes when the site was
 *  restarting or busy. Then it shows as failed, where "Try failed again" runs it again. */
export function autoReviewStop(status: { message: string; bad?: string }, item?: Pick<AutoQueueItem, "stops">, now = Date.now()): Pick<AutoQueueItem, "state" | "note" | "bad" | "rechecked" | "stops" | "retriedAt"> {
  if (status.bad) return { state: "failed", bad: status.bad, ...(status.message ? { note: status.message } : {}) };
  const bad = dataStop(status.message);
  if (bad) return { state: "failed", bad, note: status.message };
  if (PERSON_STOPS.test(status.message)) return { state: "review", note: status.message, rechecked: true };
  const stops = item?.stops ?? 0, runs = PASSING_STOP.test(status.message) ? PASSING_PAUSES.length : 1;
  return stops >= runs ? { state: "failed", note: status.message } : { state: "waiting", note: status.message, stops: stops + 1, retriedAt: now };
}

export function autoQueueCounts(items: AutoQueueItem[]) {
  const count = (state: AutoQueueState) => items.filter(item => item.state === state).length;
  const bad = items.filter(item => item.state === "failed" && item.bad).length;
  return { waiting: count("waiting"), working: count("working"), done: count("done"), review: count("review"), failed: count("failed") - bad, bad };
}

/** What is left in the queue and what needs a person, such as "11 waiting · 1 failed". The run in progress is
 *  named on its own line, and runs that succeeded show it in their rows. */
export function autoQueueSummary(items: AutoQueueItem[], imports: AutoImport[], submitted: ReadonlySet<string> = new Set()) {
  const counts = autoQueueCounts(items.filter(item => item.state !== "done" || !submitted.has(item.id)));
  // A dataset not imported yet is in the queue like any other: it waits its turn.
  const toImport = imports.filter(item => item.state === "waiting").length, notImported = imports.length - toImport;
  const parts = ([[counts.waiting + toImport, "waiting"], [counts.review, counts.review === 1 ? "needs review" : "need review"],
    [counts.failed, "failed"], [counts.bad, "bad data"], [notImported, "not imported"]] as const).filter(([count]) => count);
  return parts.map(([count, label]) => `${count} ${label}`).join(" · ");
}

/** A failed run is tried again this many times before auto mode gives up on it. */
export const AUTO_RETRIES = 2;
/** A run cut off by a reload is restored; this many times at most, in case the run itself is what ends the tab. */
export const AUTO_INTERRUPTIONS = 8;
/** How many times the queue releases an observation's assignment to a copy no browser is working on. */
export const AUTO_RECLAIMS = 8;
/** A browser holding an observation checks in every two minutes while its tab is open. Silent this long, it has
 *  closed or slept, and the queue moves the observation here. */
export const AUTO_HOLDER_SILENT_MS = 10 * 60_000;
export const autoReclaims = (item: Pick<AutoQueueItem, "reclaims" | "reclaimed">) => item.reclaims ?? (item.reclaimed ? 1 : 0);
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
  [/EXOTIC lost the target star in \d+ of \d+ frames/, "Target lost"],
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
const EXPIRED_STOP = /^Restore this observation's inputs/;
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
          ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" as const, rechecked: item.rechecked, resynced: item.resynced, presolved: true }
        // Its frames expired before its turn. The queue now fetches an archive night again, so each runs once more.
        : item.state === "failed" && !item.refetched && EXPIRED_STOP.test(item.note ?? "")
          ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" as const, rechecked: item.rechecked, resynced: item.resynced,
            presolved: item.presolved, refetched: true }
        // Nothing else waits for a person unless only a person can clear it: the rest is bad data or a failure.
        : item.state === "review" && !PERSON_STOPS.test(item.note ?? "")
          ? { ...item, state: "failed" as const, ...(dataStop(item.note ?? "") ? { bad: dataStop(item.note ?? "") } : {}) }
        // Failed after one further run while the site restarted or was busy. These now keep trying, so each resumes.
        : item.state === "failed" && !item.bad && PASSING_STOP.test(item.note ?? "") && (item.stops ?? 1) < PASSING_PAUSES.length
          ? { ...item, state: "waiting" as const, stops: item.stops ?? 1, retriedAt: item.retriedAt ?? 0 } : item);
  } catch { return []; }
}

/** `execution` is set on an account record while a browser holds the observation. */
export type JobFacts = { state: string; progress?: number; message?: string | null; error?: string | null; synced?: boolean; syncError?: string; sourceName?: string;
  execution?: { runtime?: string; deviceId?: string; attempt?: string; lastSeenAt?: string } | null;
  /** Whether the account still holds the frames, and how they come back once let go. */
  inputs?: { expired?: boolean; restore?: string } | null };
/** Saved by older rules, which stopped on an observation another browser held. */
export const AUTO_HELD_NOTE = "Open on another browser or device. Finish it there, or open it here to move it.";
/** Another browser is working on the observation: the queue leaves it until that browser finishes or goes silent. */
export const AUTO_ELSEWHERE_NOTE = "Running on another device.";
/** The account says a browser holds this observation and nothing is working on it, so the queue can release that
 *  assignment and open the observation here: the holder is this browser, whose copy was lost when a tab closed,
 *  crashed or reloaded mid-open, or another browser that has not checked in for `AUTO_HOLDER_SILENT_MS`. */
const takeBack = (account: JobFacts | undefined, device: string | null | undefined, now: number) => {
  const held = account?.execution;
  if (!account || !held || !["ready", "failed", "cancelled"].includes(account.state) || held.runtime !== "browser" || !held.attempt) return false;
  if (device && held.deviceId === device) return true;
  const seen = Date.parse(held.lastSeenAt ?? "");
  return Number.isFinite(seen) && now - seen >= AUTO_HOLDER_SILENT_MS;
};
/** What is known about a queued observation: the copy this tab controls, the account's record, and whether
 *  this browser stores its files at all. */
export type AutoFacts = { local?: JobFacts; account?: JobFacts; stored: boolean };

/** The account let this observation's frames go after hours unused, and no browser holds a copy. */
const expired = (job: JobFacts | undefined) => Boolean(job?.inputs?.expired && ["ready", "failed"].includes(job.state) && !job.execution);

const opening = (job: JobFacts) => ["queued", "running", "uploading"].includes(job.state) && (job.progress ?? 0) < 19;
const reducing = (job: JobFacts) => ["queued", "running"].includes(job.state) && (job.progress ?? 0) >= 19;

/** A waiting observation can start once its files are in this browser or its download to the account has finished. */
export function autoReady(item: AutoQueueItem, facts: AutoFacts | undefined, device?: string | null, now = Date.now()): boolean {
  if (!facts || autoStopPaused(item, now)) return false;
  if (item.execution === "browser" && (facts.local || facts.stored)) return true;
  // Frames that expired are fetched again when the observation's turn comes, after a pause since the last try.
  if (expired(facts.account)) return !item.retriedAt || now - item.retriedAt >= RETRY_PAUSE;
  // A failed import is the queue's to try again or give up on, after a pause since the last try.
  if (facts.account?.state === "failed" && !facts.account.execution) return !item.retriedAt || now - item.retriedAt >= RETRY_PAUSE;
  return facts.account?.state === "ready" && (item.execution === "server" || !facts.account.execution
    || takeBack(facts.account, device, now) && (!item.retriedAt || now - item.retriedAt >= RETRY_PAUSE));
}

/** An observation not yet run that auto mode can take: waiting for review, not a report, and not held by another device. */
export function autoCandidate(job: JobFacts, stored: boolean, device?: string | null, now = Date.now()): boolean {
  if (job.sourceName?.toLowerCase().endsWith(".txt")) return false;
  // A run that failed for a reason other than its data is worth another try.
  if (job.state === "failed" && (stored || !job.execution)) return ["retry", "interrupted"].includes(autoFailure(job).kind);
  if (stored) return job.state === "ready" || opening(job);
  return job.state === "ready" && (!job.execution || takeBack(job, device, now));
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
    // Older rules stopped on an observation another browser held. It waits now: it runs once that browser
    // finishes or goes silent, or at once when the holder was this browser.
    if (item.state === "review" && item.note === AUTO_HELD_NOTE) return settle("waiting", known.local || known.stored || takeBack(known.account, device, now) ? undefined : AUTO_ELSEWHERE_NOTE);
    // The browser that held it has finished with it or gone silent.
    if (item.state === "waiting" && item.note === AUTO_ELSEWHERE_NOTE && (!known.account?.execution || takeBack(known.account, device, now))) return settle("waiting");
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
  | { kind: "fetch" }                     // its frames expired on the account: download the night from its archive again
  | { kind: "reclaim"; attempt: string }  // release the account's assignment to a copy nothing is working on, then open again
  | { kind: "settle"; state: "done" | "review" | "failed" | "waiting"; note?: string; bad?: string };

/** Frames the account let go: an archive night is downloaded again, a few times at most; an upload needs its file. */
function expiredStep(item: AutoQueueItem, job: JobFacts): AutoStep {
  if (job.inputs?.restore !== "archive") return { kind: "settle", state: "failed", note: "Source data expired. Upload the file again." };
  if ((item.attempts ?? 0) >= AUTO_RETRIES) return { kind: "settle", state: "failed", note: `Source data expired and could not be fetched again. Tried ${AUTO_RETRIES + 1} times.` };
  return { kind: "fetch" };
}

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

/** What a row says while its observation's files are copied into this browser: the measured transfer once the
 *  browser reports one ("Downloading frames 210 of 246"), otherwise "Opening". */
export function autoOpeningMessage(progress: string | undefined) {
  return progress && reductionProgress(progress) ? progress : "Opening";
}

export function autoStep(item: AutoQueueItem, local: JobFacts | undefined, account: JobFacts | undefined, stored = false, device?: string | null, now = Date.now()): AutoStep {
  const job = item.execution === "browser" ? local : account;
  if (item.execution === "browser" && !local) {
    if (account?.state === "succeeded") return { kind: "settle", state: "done" };
    // Files saved in this browser open from here, whatever the account knows of them.
    if (stored) return { kind: "open" };
    // Otherwise the files come from the account, which hands them over only once its own download and
    // inspection have finished. Until its record says so, wait: asking early is refused.
    if (!account) return { kind: "wait", message: "Opening" };
    if (expired(account)) return expiredStep(item, account);
    if (takeBack(account, device, now)) return autoReclaims(item) < AUTO_RECLAIMS ? { kind: "reclaim", attempt: account.execution!.attempt! }
      : { kind: "settle", state: "failed", note: `Could not open this observation in this browser. Tried ${AUTO_RECLAIMS} times.` };
    if (account.state === "cancelled") return { kind: "settle", state: "review", note: "Stopped." };
    // Another browser is working on it: give the lane to the next observation and come back once it is free.
    if (account.execution) return { kind: "settle", state: "waiting", note: AUTO_ELSEWHERE_NOTE };
    if (account.state === "failed") return failedStep(item, account, "account");
    if (account.state !== "ready") return { kind: "wait", message: account.message || (opening(account) ? "Importing" : "Running EXOTIC") };
    return { kind: "open" };
  }
  if (!job) return { kind: "wait", message: "Opening" };
  if (item.execution === "server" && expired(job)) return expiredStep(item, job);
  if (job.state === "ready") return { kind: "review" };
  if (job.state === "succeeded") {
    // The observation keeps its lane until its results are saved to the account, so its worker's memory is
    // given back before another observation takes its place.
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
export type AutoImportProvider = ArchiveProvider;
export type AutoImport = {
  key: string; provider: AutoImportProvider; runId: string; name: string; addedAt: number;
  /** The archive search that listed the run, which LCO, Liverpool, ESO and NOIRLab need to find it again. */
  query?: unknown;
  /** Shown in its Observations row until it is imported. */
  night?: string; frames?: number;
  state: "waiting" | "failed";
  /** Why it could not be imported. */
  note?: string;
  /** How many times the server has had no room for it. */
  refusals?: number;
};
/** Imports are started only this far ahead of the observations being run, so few datasets sit on the server unrun.
 *  The server opens two at a time, which this keeps supplied. */
export const AUTO_IMPORT_AHEAD = 3;
export const AUTO_IMPORT_ENDPOINT: Record<AutoImportProvider, string> = { microobservatory: "/api/microobservatory", lco: "/api/lco", liverpool: "/api/liverpool",
  eso: "/api/eso", noirlab: "/api/noirlab" };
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
export type AutoImportOutcome<Job> = { kind: "imported"; job: Job } | { kind: "present" } | { kind: "confirm" } | { kind: "later"; message: string; hold?: boolean } | { kind: "failed"; message: string };
export function autoImportOutcome<Job extends { id: string }>(status: number, body: unknown): AutoImportOutcome<Job> {
  const fields = body && typeof body === "object" ? body as { job?: Job; error?: unknown; confirmationRequired?: unknown; storageLimit?: unknown; updating?: unknown; busy?: unknown;
    history?: unknown; matches?: unknown; submissionCheckError?: unknown } : null;
  const message = typeof fields?.error === "string" && fields.error ? fields.error : typeof body === "string" && body.trim() && body.length < 300 ? body.trim() : "";
  if (status >= 200 && status < 300) return fields?.job && typeof fields.job.id === "string" ? { kind: "imported", job: fields.job } : { kind: "failed", message: "The import did not start." };
  // The queue does not import a dataset a second time; that stays a person's choice, from the archive list.
  if (status === 409 && fields?.confirmationRequired) {
    const listed = (value: unknown) => Array.isArray(value) && value.length > 0;
    // The workspace holds no copy and only AAVSO (or NASA, for the planet's other names) did not answer. The list
    // the pick came from showed no AAVSO submission of this night, so the queue imports it, as a person would by
    // pressing Import anyway. Waiting on AAVSO would stop every import until it answers.
    if (fields.submissionCheckError && !listed(fields.history) && !listed(fields.matches)) return { kind: "confirm" };
    // Already in the workspace or at AAVSO: the pick has nothing left to do and leaves the list.
    return { kind: "present" };
  }
  // The account holds its allowance of unreduced data. The queue reduces what it has, so the pick waits for as long as that takes.
  if (status === 409 && fields?.storageLimit) return { kind: "later", hold: true, message: message || "Waiting for room in your account." };
  // A deployment is letting running work finish. The pick waits for it without using up its tries.
  if (fields?.updating) return { kind: "later", hold: true, message: "Waiting for a site update." };
  // The server is downloading other nights, perhaps this account's own. That ends by itself, so the pick waits without using up its tries.
  if (status === 409 && fields?.busy) return { kind: "later", hold: true, message: message || "The server has no room for another import yet." };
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

/** What the queue as a whole is doing, for the banner above the observation list. Each observation's own
 *  progress stays in its row; this says why the queue is or is not moving. */
export type AutoActivity = { line: string; percent: number | null; active: boolean };
export function autoActivity({ items, imports, lanes, serverImports, importing, importNote, updating, moving, elsewhere }: {
  items: AutoQueueItem[]; imports: AutoImport[];
  /** The observations this tab is working on, with their names. */
  lanes: { name: string; message: string; percent: number | null }[];
  /** Imports the server is downloading or checking. */
  serverImports: { name: string; message: string }[];
  /** The dataset the server is being asked to import now. */
  importing: { name: string; night?: string } | null;
  /** Why the last request to import was put off. */
  importNote: string | null;
  updating: boolean; moving: boolean; elsewhere: boolean;
}): AutoActivity {
  const open = items.filter(item => item.state === "waiting" || item.state === "working");
  const waiting = items.filter(item => item.state === "waiting").length, working = open.length - waiting;
  const toImport = imports.filter(pick => pick.state === "waiting").length;
  const total = items.length + imports.length;
  const settled = items.length - open.length + imports.length - toImport;
  const partial = lanes.reduce((sum, lane) => sum + Math.min(Math.max(lane.percent ?? 0, 0), 100) / 100, 0);
  const percent = total ? Math.min(100, 100 * (settled + Math.min(partial, working)) / total) : null;
  if (elsewhere) return { line: "Running in another tab.", percent, active: false };
  const active = open.length > 0 || toImport > 0 || Boolean(importing) || serverImports.length > 0;
  // One statement: the run in progress, else why nothing runs. Imports show their own progress in their rows.
  const line = lanes.length === 1 ? `${lanes[0].name}: ${lanes[0].message || "running"}`
    : lanes.length > 1 ? `${lanes.length} observations running`
    : updating ? "Paused while the site updates"
    : moving ? "Moving onto the new release"
    : serverImports.length === 1 ? `Importing ${serverImports[0].name}: ${serverImports[0].message}`
    : serverImports.length > 1 ? `Importing ${serverImports.length} datasets on the server`
    : importing ? `Starting the import of ${importing.name}${importing.night ? `, ${importing.night}` : ""}`
    : waiting ? "Starting the next observation"
    : toImport && importNote ? `Next import waits: ${importNote}`
    : !active ? "Queue finished" : toImport ? "Starting the next import" : "Working";
  return { line, percent, active };
}
