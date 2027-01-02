//queue orders work, each observation runs normally
import { detectorGainReview, fitIssue, limbReview, orbitReview, scienceRuntimeNeedsReload } from "./api-response.ts";
import { archiveProviderOf, isArchiveSource, type ArchiveProvider } from "./archive-providers.ts";
import type { AutoStage } from "./auto-mode";
import type { JobRecord } from "./jobs.ts";
import { isCandidate } from "./planet-parameters.ts";
import { reductionProgress } from "./reduction-progress.ts";
import { canPrefetchArchive } from "./reduction-execution.ts";
import { autoOutcome, autoQueueCounts, confirmedBadData, needsReview, retryableFailure } from "./auto-outcome.ts";

export { autoQueueCounts, retryableFailure };

//queue entry states
export type AutoQueueState = "waiting" | "working" | "done" | "review" | "failed";
export type AutoQueueItem = {
  id: string; name: string; addedAt: number; state: AutoQueueState;
  //where exotic runs for this observation
  execution: "browser" | "server";
  //why it stopped or what auto chose
  note?: string;
  //retry count after non data failures
  attempts?: number;
  //separate outages from reduction failures
  deliveryAttempts?: number;
  //time of last retry
  retriedAt?: number;
  //browser opening retries precede reduction
  openAttempts?: number;
  openAfter?: number;
  //finished fit awaiting account storage
  saving?: boolean;
  //restores after reload or closed tab
  interruptions?: number;
  //short reason data failed
  bad?: string;
  //keep failures separate from bad frames
  reviewReason?: string;
  exhausted?: boolean;
  //one fresh automatic selection
  recovery?: "reference" | "first" | "coverage" | "mask" | "registration" | "locate" | "gain";
  annularChecked?: boolean;
  ringFitChecked?: boolean;
  alternateChecked?: boolean;
  profileChecked?: boolean;
  timingChecked?: boolean;
  referenceRechecked?: boolean;
  orbitRecovery?: boolean;
  dwarfRecovery?: boolean;
  alignmentChecked?: boolean;
  motionChecked?: boolean;
  //times assignment was released and reopened here
  reclaims?: number;
  //recover missing browser archive originals
  sourceAttempts?: number;
  //older saved rules count as one release
  reclaimed?: boolean;
  //stop saved under current rules
  rechecked?: boolean;
  //checked candidate parameters during auto review
  catalogChecked?: boolean;
  catalogMissing?: boolean;
  catalogReopened?: boolean;
  catalogRetried?: string;
  candidate?: string;
  checkAt?: number;
  //resynced entry sent round again
  resynced?: boolean;
  //plate solve stop sent round again
  presolved?: boolean;
  //expired frames sent round again
  refetched?: boolean;
  //solve timeout sent round after index added
  reindexed?: boolean;
  //reviewed with updated noirlab processing
  noirlabRetryVersion?: number;
  //retried after browser recovery fixes
  reviewRecovery?: boolean;
  //retry corrected server launcher once
  launcherRecovery?: boolean;
  //retry interrupted compressed imports once
  compressionRecovery?: boolean;
  //allow one replacement calibration search
  flatRecovery?: "pending" | "tried";
  //recheck older rotated soar fields
  rotationRecovery?: "pending" | "tried";
  //recheck automatic liverpool field registration
  iooRecovery?: "pending" | "review" | "tried";
  //screen restored microobservatory drafts again
  microRecovery?: "pending" | "review" | "tried";
  //recheck masked lco target measurements
  lcoMaskRecovery?: "pending" | "tried";
  //isolate recovery after memory pressure
  memoryRetry?: boolean;
  //count of restarts from non person stops
  stops?: number;
};

export const AUTO_QUEUE_LIMIT = 200;
const finished = (state: AutoQueueState) => state === "done" || state === "review" || state === "failed";

//max observations at once
export const AUTO_LANES_LIMIT = 8;
//what this browser can work on
export type AutoCapacity = { lanes: number; memory: number };
export function autoCapacity(cores: number | undefined, memoryGB: number | undefined): AutoCapacity {
  const usable = typeof cores === "number" && Number.isFinite(cores) && cores > 0 ? Math.floor(cores) : 2;
  //bigger machines hold more nights
  const memory = typeof memoryGB !== "number" || !Number.isFinite(memoryGB) ? 2 : memoryGB >= 32 ? 12 : memoryGB >= 16 ? 6 : memoryGB >= 8 ? 4 : memoryGB >= 4 ? 2 : 0.75;
  return { lanes: Math.max(1, Math.min(AUTO_LANES_LIMIT, usable - 2)), memory };
}
const SERIAL: AutoCapacity = { lanes: 1, memory: Infinity };

//rough memory one worker holds in gib
export function autoWeight(job: { sourceName?: string; sourceSize?: number | null; frameCount?: number | null } | undefined): number {
  const frames = job?.frameCount ?? 0, bytes = job?.sourceSize ?? 0, archive = archiveProviderOf(job?.sourceName);
  if (!(frames > 0) || !(bytes > 0)) return archive === "microobservatory" || archive === "noirlab" ? 0.6 : archive === "lco" ? 2.5 : 1.2;
  const perFrame = bytes / frames / 1048576;
  const megapixels = archive === "microobservatory" ? perFrame / 2 : archive ? perFrame : perFrame * 2;
  return megapixels <= 1.5 ? 0.6 : megapixels <= 6 ? 1.2 : 2.5;
}
//last try runs alone for memory
export const autoAlone = (item: Pick<AutoQueueItem, "execution" | "attempts" | "interruptions" | "memoryRetry">) =>
  item.execution === "browser" && (item.memoryRetry === true || (item.attempts ?? 0) > 1 || (item.interruptions ?? 0) > 1);

//pick observations that fit lanes and memory
export function currentAutoItems(items: AutoQueueItem[], ready: (item: AutoQueueItem) => boolean = () => true, capacity: AutoCapacity = SERIAL,
  weight: (item: AutoQueueItem) => number = () => 0, skip?: string): AutoQueueItem[] {
  const working = items.filter(item => item.state === "working");
  const alone = working.filter(autoAlone);
  const chosen = working.filter(item => !autoAlone(item));
  if (alone.length) return chosen.length ? chosen : [alone[0]];
  let local = 0, used = 0, server = false, browserFull = false;
  for (const item of chosen) {
    if (item.execution === "server") server = true;
    else { local += 1; used += weight(item); }
  }
  for (const item of items) {
    if (item.state !== "waiting" || item.id === skip) continue;
    if (browserFull && item.execution === "browser" && !autoAlone(item)) continue;
    if (!ready(item)) continue;
    if (autoAlone(item)) { if (!chosen.length) chosen.push(item); break; }
    if (item.execution === "server") {
      if (!server) { server = true; chosen.push(item); }
      continue;
    }
    const cost = weight(item);
    if (local && (local >= capacity.lanes || used + cost > capacity.memory)) {
      //keep browser order, allow server work
      if (server) break;
      browserFull = true;
      continue;
    }
    local += 1; used += cost; chosen.push(item);
  }
  return chosen;
}
//browser disk auto mode may fill
export function autoDiskBudget(quota: number | null | undefined, used = 0): number {
  const floor = 15e9, ceiling = 40e9;
  if (typeof quota !== "number" || !Number.isFinite(quota) || quota <= 0) return floor;
  //reserve headroom for running observations
  const spare = Math.max(0, quota - used);
  const additional = Math.min(10e9, spare * .6);
  return Math.max(0, Math.min(ceiling, quota - 2e9, Math.max(floor, quota * .15, used + additional)));
}
//frames plus working files per night
export function autoDiskNeed(job: { sourceSize?: number | null } | undefined, saved = false): number {
  const bytes = job?.sourceSize ?? 0;
  if (!(bytes > 0)) return 5e9;
  return bytes * (saved ? 3 : 4);
}
//extra nights wait while disk is full
export function fitAutoDisk(chosen: AutoQueueItem[], used: number, budget: number, need: (item: AutoQueueItem) => number): AutoQueueItem[] {
  const running = chosen.filter(item => item.state === "working" && item.execution === "browser");
  let local = running.length;
  //reserve extra lanes between storage readings
  let room = budget - used - running.slice(1).reduce((sum, item) => sum + need(item), 0);
  return chosen.filter(item => {
    if (item.state === "working" || item.execution !== "browser") return true;
    const cost = need(item);
    //one night always runs
    if (local && cost > room) return false;
    local += 1; room -= cost;
    return true;
  });
}

//next night to copy while others reduce
export function autoDownloadAhead(items: AutoQueueItem[], lanes: AutoQueueItem[], jobs: readonly JobRecord[],
  openHere: ReadonlySet<string>, savedHere: ReadonlySet<string>): { id: string; ready: boolean; recent?: true } | null {
  const opening = lanes.filter(item => item.execution === "browser" && !openHere.has(item.id));
  if (opening.length) {
    const current = jobs.find(job => job.id === opening[0].id);
    if (opening.length !== 1 || opening[0].state !== "working" || lanes.some(autoAlone) || savedHere.has(opening[0].id)
        || current?.state !== "ready" || current.execution || current.submission || current.inputs?.expired
        || current.sourceSize !== 0 || archiveProviderOf(current.sourceName) !== "lco") return null;
  }
  const taken = new Set(lanes.map(item => item.id));
  const now = Date.now();
  for (const item of items) {
    if (item.state !== "waiting" || item.execution !== "browser" || autoStopPaused(item, now) || taken.has(item.id) || savedHere.has(item.id)) continue;
    const job = jobs.find(record => record.id === item.id);
    if (!job || !isArchiveSource(job.sourceName) || job.progress >= 19) return null;
    //skip only paused archive retries
    if ((needsRoom(job) || deliveryDelayed(job)) && !autoReady(item, { account: job, stored: false }, undefined, now)) continue;
    //copy only fresh arrivals during handoff
    if (opening.length) return job.state === "running" && job.progress >= 3 && job.progress < 16 && !job.submission
      && !autoAlone(item) && canPrefetchArchive(job, "browser") && archiveProviderOf(job.sourceName) === "lco"
      ? { id: job.id, ready: false, recent: true } : null;
    //overlap first import with browser transfer
    if (!lanes.length && (items.some(entry => entry.state === "working") || !canPrefetchArchive(job, "browser"))) return null;
    if (!["queued", "running", "ready"].includes(job.state)) return null;
    return { id: job.id, ready: job.state === "ready" };
  }
  return null;
}
//first item for a serial queue
export function currentAutoItem(items: AutoQueueItem[], ready: (item: AutoQueueItem) => boolean = () => true, skip?: string): AutoQueueItem | null {
  return currentAutoItems(items, ready, SERIAL, () => 0, skip)[0] ?? null;
}

//add once and replace finished entries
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

//why the watchdog set it aside
export const AUTO_STALL_NOTE = "Auto mode made no progress on this observation for 15 minutes, even after reloading the page.";
export const withoutStallNote = (note: string | undefined) => {
  const kept = note?.split(" · ").filter(part => part !== AUTO_STALL_NOTE).join(" · ");
  return kept || undefined;
};

//add auto choice once
export const appendAutoNote = (existing: string | undefined, note: string | undefined) => !note || existing?.includes(note) ? existing : existing ? `${existing} · ${note}` : note;

//keep protected work when resuming
export const retryFailedAuto = (items: AutoQueueItem[]): AutoQueueItem[] => items.some(retryableFailure)
  ? items.map(item => retryableFailure(item) ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" } : item) : items;
//same for datasets the server refused
export function retryFailedImports(items: AutoImport[]): AutoImport[] {
  if (!items.some(retryableFailure)) return items;
  return items.map(item => {
    if (!retryableFailure(item)) return item;
    const retried = { ...item, state: "waiting" as const };
    delete retried.note;
    delete retried.refusals;
    delete retried.checkAt;
    return retried;
  });
}

const CANDIDATE_STOP = /^Insufficient candidate information: /;
//stops meaning frames give no light curve
const DATA_STOPS: [RegExp, string][] = [
  [/^NASA classifies this object as a false positive or false alarm\./, "Catalog false positive"],
  [/could not match this star field|returned no usable plate solution/, "Star field not recognised"],
  [/^The target star was not located on the solved image\./, "Target star not found"],
  [/^No comparison stars were suggested\./, "No comparison stars"],
  [/frames are flagged\. Excluding them leaves \d+, too few for EXOTIC\./, "Too few usable frames"],
  [/^No frame can serve as the reference image\./, "No usable reference frame"],
];
const dataStop = (message: string) => DATA_STOPS.find(([pattern]) => pattern.test(message))?.[1];
//passing site errors keep retrying longer
const SERVICE_OUTAGE = /Service unavailable|Request timed out|Too many requests|The site is updating|Failed to fetch|NetworkError|Load failed|network error|Check your connection|Could not synchronize browser results\. Your files remain in this browser\.|Could not reach the server to start this import\./i;
const PASSING_STOP = /Try again shortly|Wait for the current calculation to finish/i;
const CATALOG_OUTAGE = /^(Target catalog unavailable\.|Plate solving failed\. Gaia catalog lookup is unavailable\.|Comparison-star check failed\. (?:Gaia lookup failed|Gaia catalog lookup is unavailable|AAVSO comparison-star lookup is unavailable|VSX lookup failed))/i;
const CATALOG_TIMEOUT = /^(?:The catalog lookup did not finish|Comparison-star checks did not finish\. Try again shortly|The target check did not finish|Could not check published transit times|Could not check for other planets’ transits in these frames)\.$/;
const catalogDelayed = (note: string) => CATALOG_OUTAGE.test(note) || CATALOG_TIMEOUT.test(note);
//cap waits at thirty minutes
const PASSING_PAUSES = [60_000, 180_000, 600_000, 1_800_000];
const stopPause = (stops: number) => PASSING_PAUSES[Math.min(stops, PASSING_PAUSES.length) - 1];
//true while waiting out the retry pause
export const autoStopPaused = (item: Pick<AutoQueueItem, "stops" | "retriedAt" | "openAfter" | "checkAt">, now = Date.now()) =>
  item.checkAt !== undefined || (item.openAfter ?? 0) > now || Boolean(item.stops && item.retriedAt && now - item.retriedAt < stopPause(item.stops));
//where a stopped review leaves its entry
export function autoReviewStop(status: { message: string; bad?: string; candidate?: string; temporary?: boolean }, item?: Pick<AutoQueueItem, "stops" | "recovery" | "catalogRetried">, now = Date.now()): Pick<AutoQueueItem, "state" | "note" | "bad" | "rechecked" | "stops" | "retriedAt" | "catalogChecked" | "catalogMissing" | "candidate" | "checkAt" | "annularChecked" | "alternateChecked" | "profileChecked" | "timingChecked" | "exhausted"> {
  if (status.candidate && !status.temporary && item?.catalogRetried === status.candidate)
    return { state: "failed", exhausted: true, note: "Required catalog parameters are still missing.", candidate: undefined, checkAt: undefined };
  if (status.candidate) return { state: "waiting", note: status.message, rechecked: true, catalogChecked: true,
    candidate: status.candidate, catalogMissing: !status.temporary, checkAt: catalogRetryAt(status.temporary, now) };
  if (status.bad) return { state: "failed", bad: status.bad, ...(status.message ? { note: status.message } : {}),
    ...(item?.recovery === "registration" ? { annularChecked: true, alternateChecked: true, profileChecked: true, timingChecked: true } : {}) };
  const bad = dataStop(status.message);
  if (bad) return { state: "failed", bad, note: status.message };
  if (needsReview(status.message)) return { state: "review", note: status.message, rechecked: true,
    ...(CANDIDATE_STOP.test(status.message) ? { catalogChecked: true } : {}) };
  //keep unrelated observations moving during outages
  if (catalogDelayed(status.message) || SERVICE_OUTAGE.test(status.message)) return { state: "waiting", note: status.message,
    stops: Math.min((item?.stops ?? 0) + 1, PASSING_PAUSES.length), retriedAt: now };
  const stops = item?.stops ?? 0, runs = PASSING_STOP.test(status.message) ? PASSING_PAUSES.length : 1;
  return stops >= runs ? { state: "failed", note: status.message } : { state: "waiting", note: status.message, stops: stops + 1, retriedAt: now };
}

//queue summary counts for banner
export function autoQueueSummary(items: AutoQueueItem[], imports: AutoImport[], submitted: ReadonlySet<string> = new Set()) {
  return queueSummary(autoQueueCounts(items.filter(item => item.state !== "done" || !submitted.has(item.id)), imports));
}

function queueSummary(counts: ReturnType<typeof autoQueueCounts>) {
  const parts = ([[counts.waiting, "waiting"], [counts.failed, "failed"], [counts.bad, "bad data"]] as const).filter(([count]) => count);
  return parts.map(([count, label]) => `${count} ${label}`).join(" · ");
}

//retries before giving up
export const AUTO_RETRIES = 2;
const NOIRLAB_MEMORY_VERSION = 2;
const NOIRLAB_FIELD_VERSION = 4;
const NOIRLAB_PAIRED_VERSION = 5;
export const NOIRLAB_RETRY_VERSION = 7;
export const AUTO_MEMORY_STOP = "Not enough memory to finish this operation.";
//max restores after reload
export const AUTO_INTERRUPTIONS = 8;
const STORAGE_HICCUP = /^(Could not (save|read) browser data|Browser storage (is busy|did not respond))/;
//server busy so retry later
const SERVER_LATER = /^(Waiting for your other download to finish|The worker queue is full)/;
export const autoRetryLater = (status: number, message: string) => [408, 429, 500, 502, 503, 504].includes(status) || status === 409 && SERVER_LATER.test(message);
//busy slots did not attempt delivery
export function autoRetryPause(status?: number, message = "", now = Date.now()): Partial<AutoQueueItem> {
  return status === 409 && SERVER_LATER.test(message)
    ? { state: "waiting", openAfter: now + 30_000 }
    : { state: "waiting", retriedAt: now };
}
//server still preparing the night
const MOVE_REFUSED = /^Only an observation waiting for review can move to this browser\./;
const TRANSIENT_OPEN = /^(Could not open this observation\. Try again\.|Scientific runtime stopped\. Try again\.|The local filesystem encountered an I\/O error\.|Original file unavailable\. Reconnect it\.|Could not save the original input reference\.|An original frame failed its integrity check\.)/;
const OPEN_ELSEWHERE = "This observation is open in another tab.";
const OPEN_PAUSES = [15_000, 60_000, 180_000, 600_000];
//retry temporary failures outside the lane
export function autoOpenFailure(item: Pick<AutoQueueItem, "attempts" | "openAttempts">, message: string, now = Date.now()): Pick<AutoQueueItem, "state" | "note" | "attempts" | "retriedAt" | "openAttempts" | "openAfter"> {
  if (message === OPEN_ELSEWHERE) return { state: "waiting", openAfter: now + 60_000 };
  if (SERVICE_OUTAGE.test(message) || TRANSIENT_OPEN.test(message) || PASSING_STOP.test(message)) {
    const opened = item.openAttempts ?? 0;
    if (opened < OPEN_PAUSES.length) return { state: "waiting", openAttempts: opened + 1, openAfter: now + OPEN_PAUSES[opened] };
    if (SERVICE_OUTAGE.test(message)) return { state: "waiting", openAttempts: OPEN_PAUSES.length, openAfter: now + stopPause(PASSING_PAUSES.length) };
    return { state: "failed", note: message };
  }
  const attempts = item.attempts ?? 0;
  return (STORAGE_HICCUP.test(message) || MOVE_REFUSED.test(message)) && attempts < AUTO_RETRIES ? { state: "waiting", attempts: attempts + 1, retriedAt: now } : { state: "failed", note: message };
}
//max releases of stale assignment
export const AUTO_RECLAIMS = 8;
//silent holder has closed or slept
export const AUTO_HOLDER_SILENT_MS = 10 * 60_000;
//run left behind by closed browser
export const AUTO_RUNNING_SILENT_MS = 30 * 60_000;
export const autoReclaims = (item: Pick<AutoQueueItem, "reclaims" | "reclaimed">) => item.reclaims ?? (item.reclaimed ? 1 : 0);
const RETRY_PAUSE = 60_000;
//leave time for server storage cleanup
const needsRoom = (job: JobFacts) => !job.execution && job.state === "failed" && (job.progress ?? 0) < 19
  && /^(This complete sequence needs about [\d.]+ GB free for import, review and reduction|Storage is low\. Try again when space is available\.)/.test(job.error ?? "");

//failure kinds for auto mode
export type AutoFailure = { kind: "data"; reason: string } | { kind: "person"; note?: string } | { kind: "reload" } | { kind: "interrupted" } | { kind: "retry" };
const REFERENCE_ALIGNMENT = "Reference alignment failed";
const DATA_FAILURES: [RegExp, string][] = [
  [/A NOIRLab flat frame is saturated or underexposed\./, "Unusable flat frames"],
  [/A NOIRLab bias frame records light\./, "Unusable bias frames"],
  [/No usable target measurement was found in any retained frame|could not measure the selected target in any frame/, "Target not measurable"],
  [/predicted mid-transit is outside these frames/, "No transit in these frames"],
  [/EXOTIC lost the target star in \d+ of \d+ frames/, "Target lost"],
  [/Fewer than \d+ usable measurements remain/, "Too few usable measurements"],
  [/Flux, uncertainty and airmass must be positive/, "Unusable measurements"],
  [/EXOTIC needs at least \d+ retained science frames/, "Too few usable frames"],
  [/At least five frames are needed/, "Too few frames"],
  [/missing an observation timestamp|invalid exposure timing metadata/, "Frame times unusable"],
];
const PERSON_FAILURES = /no transiting-planet parameter row|Insufficient candidate information: |Report lacks refit metadata|requires comma-separated BJD_TDB|Ambiguous NASA target|Connect your AAVSO observer code/;
//says if saturation warning was accepted
export function autoFailure(job: Pick<JobFacts, "error" | "message" | "sourceName" | "progress">, note?: string): AutoFailure {
  const text = job.error ?? "";
  const issue = fitIssue(job);
  if (issue) return { kind: "person", note: issue.message };
  if (text.includes("Could not align the star-selection frame with the earliest retained frame.")
      && (archiveProviderOf(job.sourceName) === "lco" || archiveProviderOf(job.sourceName) === "liverpool"))
    return { kind: "data", reason: REFERENCE_ALIGNMENT };
  const data = DATA_FAILURES.find(([pattern]) => pattern.test(text));
  if (data) return { kind: "data", reason: data[1] === "Target not measurable" && /saturated/i.test(note ?? "") ? "Target saturated" : data[1] };
  if (PERSON_FAILURES.test(text) || needsReview(text)) return { kind: "person" };
  if (scienceRuntimeNeedsReload(text)) return { kind: "reload" };
  if (job.message === "Browser run interrupted") return { kind: "interrupted" };
  return { kind: "retry" };
}
//reason data is unusable
export function badDataReason(job: Pick<JobFacts, "state" | "error" | "message" | "sourceName">, note?: string): string | null {
  if (job.state !== "failed") return null;
  const failure = autoFailure(job, note);
  return failure.kind === "data" ? failure.reason : null;
}

//processing failures cannot establish bad inputs
const reviewReasons = new Set([
  REFERENCE_ALIGNMENT,
  "Target lost", "Target not measurable", "Target saturated", "Target star not found", "Star field not recognised",
  "No comparison stars", "No usable reference frame", "Too few usable measurements", "Too few usable frames",
  "No transit in these frames", "Mid-transit not in these frames", "Too little transit coverage", "Too short for a transit",
]);

const clearable = (job: JobFacts) => (job.state === "ready" || job.state === "failed")
  && !job.submission && job.reviewedBy !== "person";

//keep archive flags evidence based
export function bulkBadData(job: JobFacts, queued?: string) {
  if (!clearable(job)) return null;
  if (job.state === "failed" && (autoFailure(job).kind === "person" || job.error && !badDataReason(job))) return null;
  const reason = badDataReason(job);
  if (reason && queued && reason !== queued) return null;
  return confirmedBadData(reason ?? queued);
}

//never infer failure from a pause
export function observationStop(job: JobFacts, item?: AutoQueueItem) {
  if (job.state !== "ready" && job.state !== "failed") return null;
  const outcome = item && autoOutcome(item);
  if (outcome === "working" || outcome === "waiting")
    return job.state === "failed" ? "waiting" : null;
  if (outcome === "bad") return clearable(job) ? "bad data" : "failed";
  if (outcome === "failed") return "failed";
  if (job.state !== "failed") return null;
  return bulkBadData(job) ? "bad data" : "failed";
}

const OLDER_STOP = /^(Planet not identified\. Enter the full planet designation\.$|No predicted mid-transit of |These frames end about |NASA’s entry pairs .* use an observation that includes it\.$)/;
const UNASSIGNED_STOP = /Local observation not found\./;
const SOLVE_STOP = /^(Plate solving failed\.|Plate solving did not finish\.|The target star was not located on the solved image\.)/;
const EXPIRED_STOP = /^Restore this observation's inputs/;
const SOLVE_TIMEOUT = /^Plate solving failed\. Local Astrometry\.net did not finish within its time limit\./;
const SOLVE_UNMATCHED = /^Plate solving failed\. Local Astrometry\.net could not match this star field\./;
const SOLVE_TRANSFER = /^Plate solving failed\. The observation changed or its browser transfer expired\./;
//read saved queue, drop bad entries
export function parseAutoQueue(text: string | null): AutoQueueItem[] {
  if (!text) return [];
  try {
    const value: unknown = JSON.parse(text);
    if (!Array.isArray(value)) return [];
    return value.filter((item): item is AutoQueueItem => Boolean(item) && typeof item.id === "string" && typeof item.name === "string"
      && typeof item.addedAt === "number" && ["waiting", "working", "done", "review", "failed"].includes(item.state)
      && (item.candidate === undefined || typeof item.candidate === "string") && (item.checkAt === undefined || Number.isFinite(item.checkAt))
      && (item.execution === "browser" || item.execution === "server"))
      //older tabs rewrite reviews as failures
      .map(item => item.state === "failed" && item.exhausted ? item
        : item.state === "failed" && !item.bad && reviewReasons.has(item.reviewReason ?? "")
          ? { ...item, state: "review" as const }
        : item.state === "review" && reviewReasons.has(item.reviewReason ?? "") ? item
        : item.state === "review" && item.note?.startsWith("NASA classifies this object as a false positive or false alarm.")
          ? { ...item, state: "failed" as const, bad: dataStop(item.note), checkAt: undefined }
        : item.state === "review" && item.catalogChecked && item.candidate && item.checkAt !== undefined
          ? { ...item, state: "waiting" as const }
        : item.state === "review" && !item.rechecked && OLDER_STOP.test(item.note ?? "")
        ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" as const, rechecked: true }
        //older reviews skipped the candidate lookup
        : item.state === "review" && !item.catalogChecked && CANDIDATE_STOP.test(item.note ?? "")
          ? { ...item, state: "waiting" as const, note: undefined, catalogChecked: true }
        //browser takes back unassigned copy
        : item.state === "review" && !item.resynced && UNASSIGNED_STOP.test(item.note ?? "")
          ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" as const, rechecked: item.rechecked, resynced: true }
        //plate solve stops run once more
        : item.state === "review" && !item.presolved && SOLVE_STOP.test(item.note ?? "")
          ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" as const, rechecked: item.rechecked, resynced: item.resynced, presolved: true }
        //refetch expired frames once
        : item.state === "failed" && !item.refetched && EXPIRED_STOP.test(item.note ?? "")
          ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" as const, rechecked: item.rechecked, resynced: item.resynced,
            presolved: item.presolved, refetched: true }
        //small field solves timed out once
        : item.state === "failed" && !item.bad && !item.reindexed && !item.reviewRecovery && SOLVE_TIMEOUT.test(item.note ?? "")
          ? { id: item.id, name: item.name, addedAt: item.addedAt, execution: item.execution, state: "waiting" as const, rechecked: item.rechecked, resynced: item.resynced,
            presolved: true, refetched: item.refetched, reindexed: true }
        //older timeouts resume after outages
        : item.state === "review" && !item.candidate && !item.bad && catalogDelayed(item.note ?? "")
          ? { ...item, state: "waiting" as const, checkAt: undefined, stops: item.stops ?? 1, retriedAt: item.retriedAt ?? 0 }
        //only person stops wait for a person
        : item.state === "review" && !item.candidate && !needsReview(item.note ?? "")
          ? { ...item, state: "failed" as const, ...(dataStop(item.note ?? "") ? { bad: dataStop(item.note ?? "") } : {}) }
        //passing stops resume trying
        : item.state === "failed" && !item.bad && (catalogDelayed(item.note ?? "")
          || SERVICE_OUTAGE.test(item.note ?? "") && (item.attempts ?? 0) < AUTO_RETRIES
          || PASSING_STOP.test(item.note ?? "") && (item.stops ?? 1) < PASSING_PAUSES.length)
          ? { ...item, state: "waiting" as const, stops: item.stops ?? 1, retriedAt: item.retriedAt ?? 0 } : item);
  } catch { return []; }
}

//set while a browser holds the observation
export type JobFacts = { state: string; progress?: number; updatedAt?: string; message?: string | null; error?: string | null; synced?: boolean; syncError?: string; accountResults?: boolean; sourceName?: string; telescope?: string | null; target?: string | null;
  submission?: unknown;
  frameCount?: number | null;
  reviewedBy?: "auto" | "person";
  attempt?: string; adoptReceipt?: string; sourceUnavailable?: boolean;
  execution?: { runtime?: string; deviceId?: string; attempt?: string; lastSeenAt?: string } | null;
  //whether account holds frames and restore path
  inputs?: { expired?: boolean; restore?: string } | null };
//older rules stopped on held observations
export const AUTO_HELD_NOTE = "Open on another browser or device. Finish it there, or open it here to move it.";
//leave it until other browser finishes
export const AUTO_ELSEWHERE_NOTE = "Running on another device.";
//release stale assignment and open here
const takeBack = (account: JobFacts | undefined, device: string | null | undefined, now: number) => {
  const held = account?.execution;
  if (!account || !held || held.runtime !== "browser" || !held.attempt) return false;
  const idle = ["ready", "failed", "cancelled"].includes(account.state);
  //running needs a long silence first
  if (!idle && !["queued", "running"].includes(account.state)) return false;
  if (idle && device && held.deviceId === device) return true;
  const seen = Date.parse(held.lastSeenAt ?? "");
  return Number.isFinite(seen) && now - seen >= (idle ? AUTO_HOLDER_SILENT_MS : AUTO_RUNNING_SILENT_MS);
};
//known facts about a queued observation
export type AutoFacts = { local?: JobFacts; saved?: JobFacts; account?: JobFacts; stored: boolean; unsaved?: boolean };
export const autoSavePending = (job: JobFacts) => job.state === "succeeded" && job.synced === false && !job.accountResults;

//account dropped unused frames
const expired = (job: JobFacts | undefined) => Boolean(job?.inputs?.expired && ["ready", "failed"].includes(job.state) && !job.execution);
const EXPIRED_RETRIES = `Source data expired and could not be fetched again. Tried ${AUTO_RETRIES + 1} times.`;

const opening = (job: JobFacts) => ["queued", "running", "uploading"].includes(job.state) && (job.progress ?? 0) < 19;
const reducing = (job: JobFacts) => ["queued", "running"].includes(job.state) && (job.progress ?? 0) >= 19;

//retry only recognized archive outages
const ARCHIVE_OUTAGE = /^(?:(?:Liverpool|NOIRLab|ESO) could not deliver the next FITS frame\.|Liverpool's archive is out of temporary storage\.|NOIRLab's archive is unavailable\.|NOIRLab is responding too slowly\.|LCO’s archive is temporarily unavailable\.|MicroObservatory is unavailable\.)/;
const deliveryDelayed = (job: JobFacts) => !job.execution && job.state === "failed" && (job.progress ?? 0) < 19
  && isArchiveSource(job.sourceName) && (ARCHIVE_OUTAGE.test(job.error ?? "") || SERVICE_OUTAGE.test(job.error ?? ""));
const delayedRestore = (job: JobFacts) => expired(job) && job.inputs?.restore === "archive" && isArchiveSource(job.sourceName)
  && (needsRoom(job) || deliveryDelayed(job));

//start once files are local or downloaded
export function autoReady(item: AutoQueueItem, facts: AutoFacts | undefined, device?: string | null, now = Date.now()): boolean {
  if (!facts || autoStopPaused(item, now)) return false;
  if (item.execution === "browser" && (facts.local || facts.stored)) return true;
  //failed import retries after a pause
  if (facts.account?.state === "failed" && !facts.account.execution) {
    const room = needsRoom(facts.account);
    const deliveries = item.deliveryAttempts ?? item.attempts ?? 0;
    const pause = room ? (deliveries > 1 ? 600_000 : 300_000)
      : deliveryDelayed(facts.account) ? Math.min(600_000, stopPause(Math.max(1, deliveries))) : RETRY_PAUSE;
    //avoid repeating the same refusal immediately
    const reported = room && facts.account.updatedAt ? Date.parse(facts.account.updatedAt) : 0;
    if (reported > 0 && reported <= now && now - reported < RETRY_PAUSE) return false;
    return !item.retriedAt || now - item.retriedAt >= pause;
  }
  //expired frames refetched on their turn
  if (expired(facts.account)) return !item.retriedAt || now - item.retriedAt >= RETRY_PAUSE;
  //run left by a closed browser
  if (item.execution === "browser" && ["queued", "running"].includes(facts.account?.state ?? "")) {
    return takeBack(facts.account, device, now) && (!item.retriedAt || now - item.retriedAt >= RETRY_PAUSE);
  }
  //failed run whose copy is gone
  if (item.execution === "browser" && facts.account?.state === "failed" && facts.account.execution) {
    return takeBack(facts.account, device, now) && (!item.retriedAt || now - item.retriedAt >= RETRY_PAUSE);
  }
  return facts.account?.state === "ready" && (item.execution === "server" || !facts.account.execution
    || takeBack(facts.account, device, now) && (!item.retriedAt || now - item.retriedAt >= RETRY_PAUSE));
}

//last failures verified on older workers
const orbitRecoveryCutoff = Date.parse("2026-12-31T17:16:00Z");
function legacyOrbit(job: JobFacts | undefined) {
  return job?.state === "failed" && job.reviewedBy === "auto" && !job.submission
    && job.execution?.runtime === "browser" && archiveProviderOf(job.sourceName) === "lco"
    && fitIssue(job)?.kind === "orbit" && Date.parse(job.updatedAt ?? "") < orbitRecoveryCutoff;
}

//old phoenix failures on wd 1856
const dwarfCutoff = Date.parse("2027-01-01T02:04:00Z");
const dwarfNote = "Limb darkening could not be calculated with the available stellar parameters.";
function legacyDwarf(account?: JobFacts | null, local?: JobFacts): account is JobFacts {
  return account?.state === "failed" && account.reviewedBy === "auto" && !account.submission
    && account.execution?.runtime === "browser" && !!account.execution.attempt
    && /^LCO-WD 1856\+534(?: b)?-\d{4}-\d{2}-\d{2}\.zip$/i.test(account.sourceName ?? "")
    && !!account.error?.startsWith("QhullError: QH6154 ") && fitIssue(account)?.kind === "limb"
    && Date.parse(account.updatedAt ?? "") < dwarfCutoff
    && (!local || local.state === "failed" && local.reviewedBy !== "person" && !local.submission
      && local.error === account.error && local.progress === 24 && (!local.attempt || local.attempt === account.execution.attempt)
      && (!local.sourceName || local.sourceName === account.sourceName));
}

//retry against the first retained image
function liverpoolReference(account: JobFacts | null | undefined, local?: JobFacts) {
  return account?.state === "failed" && account.reviewedBy === "auto" && !account.submission
    && account.telescope === "Liverpool Telescope" && archiveProviderOf(account.sourceName) === "liverpool"
    && account.execution?.runtime === "browser" && !!account.execution.attempt
    && badDataReason(account) === REFERENCE_ALIGNMENT
    && local?.state === "failed" && !local.sourceUnavailable && !local.submission && local.reviewedBy !== "person"
    && local.error === account.error && local.sourceName === account.sourceName && local.attempt === account.execution.attempt;
}

//observation auto mode can take
export function autoCandidate(job: JobFacts, stored: boolean, device?: string | null, now = Date.now(), account: JobFacts | null = job): boolean {
  if (stored && autoSavePending(job)) return true;
  if (job.sourceName?.toLowerCase().endsWith(".txt")) return false;
  if (job.state === "failed" && archiveProviderOf(job.sourceName) === "liverpool" && badDataReason(job) === REFERENCE_ALIGNMENT)
    return stored && liverpoolReference(account, job) && (!account?.execution?.deviceId || account.execution.deviceId === device);
  const issue = job.state === "failed" && fitIssue(job);
  if (issue && issue.kind === "limb") return !!account && legacyDwarf(account, job)
    && (stored && (!account.execution?.deviceId || account.execution.deviceId === device)
      || !stored && account.inputs?.restore === "archive" && takeBack(account, device, now));
  if (issue && issue.kind === "gain") return !!account && account.state === "failed" && fitIssue(account)?.kind === "gain"
    && !account.submission && !job.submission && job.reviewedBy !== "person" && account.reviewedBy === "auto"
    && account.execution?.runtime === "browser" && archiveProviderOf(account.sourceName) === "lco"
    && Boolean(account.telescope?.startsWith("LCO ")) && (!job.attempt || job.attempt === account.execution.attempt)
    && (stored && (!account.execution.deviceId || device === account.execution.deviceId)
      || account.inputs?.restore === "archive" && takeBack(account, device, now));
  if (issue) return issue.kind === "orbit" && !job.submission && job.reviewedBy !== "person"
    && !!account && legacyOrbit(account) && (stored || account.inputs?.restore === "archive" && takeBack(account, device, now));
  //non data failures deserve another try
  if (job.state === "failed" && (stored || !job.execution)) return ["retry", "interrupted"].includes(autoFailure(job).kind);
  if (stored) return job.state === "ready" || opening(job);
  return job.state === "ready" && !job.execution || takeBack(job, device, now);
}

//sync queue with the observations
export function reconcileAuto(items: AutoQueueItem[], facts: (id: string) => AutoFacts | undefined, now = Date.now(), device?: string | null, removing?: ReadonlySet<string>): AutoQueueItem[] {
  let changed = false;
  const next = items.flatMap((item): AutoQueueItem[] => {
    const known = facts(item.id);
    if (!known) {
      //keep hidden stops until deletion succeeds
      if (now - item.addedAt < 60_000 || (removing?.has(item.id) && autoOutcome(item) === "bad")) return [item];
      changed = true;
      return [];
    }
    if (item.state === "working") return [item];
    //resume interrupted uploads without refitting
    if (item.execution === "browser" && (known.unsaved || known.local && autoSavePending(known.local))
        && !["succeeded", "cancelled"].includes(known.account?.state ?? "")) {
      if (item.state === "waiting" || item.state === "review") return [item];
      changed = true;
      return [{ ...item, state: "waiting", saving: true, bad: undefined, note: undefined, checkAt: undefined }];
    }
    if (item.state === "done") return [item];
    const job = known.local ?? known.account;
    if (!job) return [item];
    const settle = (state: AutoQueueState, note?: string): AutoQueueItem[] => { changed = true; return [{ ...item, state, note }]; };
    if (job.state === "succeeded" || known.account?.state === "succeeded") {
      if (item.saving) {
        changed = true;
        return [{ ...item, state: "done", saving: undefined, note: undefined, openAfter: undefined }];
      }
      return settle("done", item.state === "waiting" ? undefined : item.note);
    }
    //retry only stopped automatic dwarf fits
    if (item.execution === "browser" && (item.state === "failed" || item.state === "review")
        && !item.dwarfRecovery && !item.bad && !item.reviewReason
        && (item.note === dwarfNote || item.note === limbReview || item.note === job.error
          || item.note === `${job.error} Tried ${AUTO_RETRIES + 1} times.`)
        && legacyDwarf(known.account, known.local ?? known.saved)) {
      const account = known.account;
      if (known.local || known.stored) {
        if (account.execution?.deviceId && account.execution.deviceId !== device) return [item];
      } else if (account.inputs?.restore !== "archive" || autoReclaims(item) >= AUTO_RECLAIMS
          || !takeBack(account, device, now)) return [item];
      changed = true;
      return [{ ...item, state: "waiting", dwarfRecovery: true, attempts: 0, retriedAt: undefined,
        exhausted: undefined, note: undefined }];
    }
    //recover the original automatic selection once
    if (item.execution === "browser" && !item.recovery && (known.local || known.stored)
        && (item.state === "failed" || item.state === "review") && liverpoolReference(known.account, known.local ?? known.saved)
        && (!known.account?.execution?.deviceId || known.account.execution.deviceId === device)
        && (item.bad === REFERENCE_ALIGNMENT || item.reviewReason === REFERENCE_ALIGNMENT
          || item.note === job.error || item.note === `${job.error} Tried ${AUTO_RETRIES + 1} times.`)) {
      changed = true;
      return [{ ...item, state: "waiting", recovery: "first", attempts: 0, bad: undefined, reviewReason: undefined,
        exhausted: undefined, note: undefined, retriedAt: undefined, stops: undefined, checkAt: undefined }];
    }
    if (item.state === "failed" && item.exhausted) return [item];
    //keep silent automatic assignments until recovery
    if (reducing(job) && (item.state === "waiting" || known.local || !known.stored)) {
      const recoverable = item.execution === "browser" && !known.local && !known.stored
        && job.reviewedBy === "auto" && takeBack(known.account, device, now);
      if (!recoverable) { changed = true; return []; }
    }
    //recover older interrupted opens once
    if (item.execution === "browser" && item.state === "failed" && !item.bad && item.openAttempts === undefined
        && job.state === "ready" && (item.note === OPEN_ELSEWHERE || TRANSIENT_OPEN.test(item.note ?? ""))) {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, openAttempts: 0 }];
    }
    //resume restores blocked by delivery failures
    if (item.state === "failed" && !item.bad && !known.local && !known.stored && job.reviewedBy !== "person"
        && item.note === EXPIRED_RETRIES && item.attempts === AUTO_RETRIES && delayedRestore(job)) {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, deliveryAttempts: item.deliveryAttempts ?? 1 }];
    }
    if (item.state === "failed" && !item.bad && !known.local && (needsRoom(job) || deliveryDelayed(job))
        && (item.attempts === AUTO_RETRIES || needsRoom(job) && item.attempts === 6)
        && item.note === `${job.error} Tried ${item.attempts + 1} times.`) {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, deliveryAttempts: item.attempts, attempts: undefined }];
    }
    //recover the previous launcher import failure
    if (item.state === "failed" && !item.bad && !item.launcherRecovery && !known.local
        && (item.execution === "server" || !known.stored) && job.reviewedBy === "auto" && !job.execution
        && job.state === "failed" && job.progress === 20 && job.error?.startsWith("EXOTIC exited with code 1.")
        && job.error.includes("from local_results import worker_digest") && job.error.includes("from .archive_providers import PROVENANCE")
        && job.error.endsWith("ImportError: attempted relative import with no known parent package")
        && (item.note === job.error || item.note?.startsWith(`${job.error} Tried `))
        && job.inputs && (!job.inputs.expired || job.inputs.restore === "archive")) {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, attempts: AUTO_RETRIES - 1, retriedAt: undefined, launcherRecovery: true }];
    }
    //retry earlier local noirlab failures once
    const memoryStop = item.note === AUTO_MEMORY_STOP;
    const unmatched = SOLVE_UNMATCHED.test(item.note ?? "");
    const provider = archiveProviderOf(job.sourceName ?? known.account?.sourceName);
    //delivery retries do not consume reductions
    if (item.compressionRecovery && item.state === "waiting" && item.attempts !== undefined && !known.local
        && job.state === "ready" && !job.execution && !job.reviewedBy && !expired(job)
        && (provider === "noirlab" || provider === "eso")) {
      changed = true;
      return [{ ...item, attempts: undefined, retriedAt: undefined }];
    }
    //older checksum reads disabled compressed images
    if (item.state === "failed" && !item.bad && !item.compressionRecovery && !known.local && !known.stored
        && job.state === "failed" && !job.execution && !job.reviewedBy && (job.progress ?? 19) < 19
        && item.attempts === AUTO_RETRIES && (item.note === `${job.error} Tried ${AUTO_RETRIES + 1} times.`
          || expired(job) && job.inputs?.restore === "archive"
          && item.note === EXPIRED_RETRIES)
        && (provider === "noirlab" && (job.error === "This NOIRLab image geometry is not verified yet."
          || job.error === "Saved NOIRLab frame is unreadable. Start a new import."
          || job.error === "Lossless compression check failed for a NOIRLab frame.")
        || provider === "eso" && (job.error === "Lossless compression check failed."
          || job.error === "Saved ESO downloads differ from the selected sequence. Start a new import."))) {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, attempts: AUTO_RETRIES - 1, retriedAt: undefined, compressionRecovery: true }];
    }
    const browserFailure = item.execution === "browser" && item.state === "failed"
      && !["succeeded", "cancelled"].includes(known.account?.state ?? "");
    //older browsers recorded generic alignment failures
    if (browserFailure && !item.bad && !item.reviewReason && item.recovery !== "registration" && job.error
        && (item.note === job.error || item.note === `${job.error} Tried ${AUTO_RETRIES + 1} times.`)
        && !job.submission && job.reviewedBy !== "person" && known.account?.reviewedBy === "auto" && !known.account.submission
        && known.account.execution?.runtime === "browser" && known.account.error === job.error
        && badDataReason(known.account) === REFERENCE_ALIGNMENT && badDataReason(job) === REFERENCE_ALIGNMENT) {
      changed = true;
      return [{ ...item, state: "review", reviewReason: REFERENCE_ALIGNMENT }];
    }
    //retry once with isolated orbit trials
    const issue = job.state === "failed" && fitIssue(job);
    if (issue && item.state === "failed" && !item.bad && !job.submission && job.reviewedBy !== "person"
        && (item.note === job.error || item.note === `${job.error} Tried ${AUTO_RETRIES + 1} times.`)) {
      const account = known.account;
      if (issue.kind === "orbit" && browserFailure && !item.orbitRecovery && legacyOrbit(account)) {
        //snapshots omit input availability
        if (!known.local && !known.stored && !account?.inputs) return [item];
        if (!known.local && !known.stored && (account?.inputs?.restore !== "archive"
            || autoReclaims(item) >= AUTO_RECLAIMS || !takeBack(account, device, now))) return settle("review", issue.message);
        changed = true;
        return [{ ...item, state: "waiting", orbitRecovery: true, attempts: 0, retriedAt: undefined, note: undefined }];
      }
      return settle("review", issue.message);
    }
    //unpublished flats may have matching alternatives
    if (item.state === "failed" && !item.flatRecovery && !known.local && !known.stored && provider === "noirlab"
        && !job.execution && !job.reviewedBy && !expired(job) && (job.progress ?? 19) < 19
        && item.bad === "Unusable flat frames" && item.note === job.error && badDataReason(job) === item.bad) {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, bad: undefined, retriedAt: undefined, flatRecovery: "pending" }];
    }
    const soar = provider === "noirlab" && (known.account?.telescope ?? job.telescope) === "SOAR 4.1 m";
    if (browserFailure && soar && (item.noirlabRetryVersion ?? 0) < NOIRLAB_RETRY_VERSION
        && known.account?.reviewedBy !== "person" && job.reviewedBy !== "person") {
      //check the other detector after solving
      if (job.state === "ready" && item.bad === "Target star not found" && dataStop(item.note ?? "") === item.bad
          && (known.stored || known.local || known.account?.state === "ready" && !known.account.execution && !expired(known.account))) {
        changed = true;
        return [{ ...item, state: "waiting", note: undefined, bad: undefined, stops: undefined, retriedAt: undefined,
          noirlabRetryVersion: NOIRLAB_RETRY_VERSION }];
      }
      //verify alignment on both detectors
      if (item.bad === "Target lost" && known.account?.reviewedBy === "auto" && known.account.execution?.runtime === "browser"
          && badDataReason(known.account) === item.bad && badDataReason(job) === item.bad
          && (known.local || known.stored || known.account.inputs?.expired === false
            && autoReclaims(item) < AUTO_RECLAIMS && takeBack(known.account, device, now))) {
        changed = true;
        return [{ ...item, state: "waiting", note: undefined, bad: undefined, retriedAt: undefined,
          rotationRecovery: "pending", noirlabRetryVersion: NOIRLAB_RETRY_VERSION }];
      }
    }
    //older opens lacked the source flag
    if (browserFailure && !item.bad && item.sourceAttempts === undefined && provider && job.state === "failed"
        && job.progress === 1 && job.message === "Could not open Local processing"
        && job.error === "A requested file or directory could not be found at the time an operation was processed."
        && (job.adoptReceipt || known.account?.execution?.runtime === "browser")) {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, attempts: undefined, retriedAt: undefined, sourceAttempts: 0 }];
    }
    if (browserFailure && !item.reviewRecovery && provider && job.state === "ready"
        && (!item.bad || (unmatched && item.bad === "Star field not recognised"))
        && (SOLVE_TRANSFER.test(item.note ?? "") || provider === "liverpool" && (item.note === AUTO_STALL_NOTE
          || item.note?.startsWith("Plate solving did not finish.") || SOLVE_TIMEOUT.test(item.note ?? "") || unmatched))) {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, bad: undefined, stops: undefined, retriedAt: undefined,
        reviewRecovery: true, reindexed: true }];
    }
    if (browserFailure && !item.rotationRecovery && item.bad === "Target lost" && (known.stored || known.local)
        && known.account?.reviewedBy !== "person" && job.reviewedBy !== "person"
        && provider === "noirlab" && (job.telescope ?? known.account?.telescope)?.startsWith("SOAR ")
        && badDataReason(job) === "Target lost") {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, bad: undefined, rotationRecovery: "pending" }];
    }
    if (browserFailure && !item.iooRecovery && item.bad === "Target lost" && (known.stored || known.local)
        && provider === "liverpool" && known.account?.reviewedBy === "auto" && known.account.telescope === "Liverpool Telescope"
        && known.account.execution?.runtime === "browser" && badDataReason(known.account) === "Target lost"
        && badDataReason(job) === "Target lost") {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, bad: undefined, iooRecovery: "pending" }];
    }
    if (browserFailure && !item.microRecovery && item.bad === "Target lost" && (known.stored || known.local)
        && provider === "microobservatory" && known.account?.reviewedBy === "auto"
        && known.account.execution?.runtime === "browser" && badDataReason(known.account) === "Target lost"
        && badDataReason(job) === "Target lost") {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, bad: undefined, microRecovery: "pending" }];
    }
    //recheck the paired detector match
    const paired = (known.account?.telescope ?? job.telescope) === "SOAR 4.1 m" && (unmatched || SOLVE_TIMEOUT.test(item.note ?? ""));
    const revision = memoryStop ? NOIRLAB_MEMORY_VERSION : paired ? NOIRLAB_PAIRED_VERSION : NOIRLAB_FIELD_VERSION;
    if (browserFailure
        && (!item.bad || (unmatched && item.bad === "Star field not recognised"))
        && (item.noirlabRetryVersion ?? 0) < revision
        && job.state === "ready" && provider === "noirlab"
        && (memoryStop || item.note === AUTO_STALL_NOTE || item.note?.startsWith("Plate solving did not finish.") || SOLVE_TIMEOUT.test(item.note ?? "") || unmatched)) {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, bad: undefined, noirlabRetryVersion: NOIRLAB_RETRY_VERSION, reindexed: true,
        ...(paired ? { stops: undefined, retriedAt: undefined } : {}),
        memoryRetry: item.memoryRetry || memoryStop }];
    }
    const blockedReference = item.state === "review" && item.recovery === "reference" && !item.referenceRechecked
      && item.note === "Left for you to review. Check the saved selection before retrying.";
    const reason = blockedReference ? "Target lost" : item.state === "failed" ? item.bad : item.state === "review" ? item.reviewReason : undefined;
    if (reason && reviewReasons.has(reason)) {
      const account = known.account;
      const local = known.local || known.stored;
      const available = local || account && (account.inputs?.expired === false || account.inputs?.restore === "archive")
        && (!account.execution || autoReclaims(item) < AUTO_RECLAIMS && takeBack(account, device, now));
      //account failure may arrive later
      const checkAlignment = item.recovery === "coverage" && !item.alignmentChecked && reason === "Mid-transit not in these frames";
      const checkMotion = item.recovery === "coverage" && item.alignmentChecked && !item.motionChecked && reason === "Target lost";
      const eligible = item.execution === "browser" && (!item.recovery || blockedReference || checkAlignment || checkMotion) && provider === "lco" && account && !account.submission && !job.submission
        && account.telescope?.startsWith("LCO ") && account.reviewedBy !== "person" && job.reviewedBy !== "person"
        && (!account.execution || account.execution.runtime === "browser") && available;
      const retryReference = eligible && (reason === "Target lost" || reason === REFERENCE_ALIGNMENT) && account.reviewedBy === "auto"
        && account.execution?.runtime === "browser" && badDataReason(account) === reason
        && (badDataReason(job) === reason || blockedReference && job.state === "ready");
      const mask = eligible && job.state === "ready" && account.state === "ready"
        && (reason === "Target saturated" || reason === "Target not measurable");
      const coverage = eligible && job.state === "ready" && account.state === "ready"
        && ["Mid-transit not in these frames", "No transit in these frames", "Too little transit coverage", "Too few usable frames"].includes(reason);
      if (!retryReference && !coverage && !mask && item.state === "review") return [item];
      changed = true;
      if (retryReference || coverage || mask) return [{ ...item, state: "waiting", note: undefined, bad: undefined, reviewReason: undefined, stops: undefined,
        retriedAt: undefined, recovery: retryReference && !checkMotion ? "reference" : mask ? "mask" : "coverage",
        ...(retryReference ? { lcoMaskRecovery: "pending" as const, referenceRechecked: true } : {}),
        ...(coverage || checkMotion ? { alignmentChecked: true, motionChecked: true } : {}) }];
      return [{ ...item, state: "review", reviewReason: reason, note: item.note || reason, bad: undefined, checkAt: undefined }];
    }
    //older held stops wait now
    if (item.state === "review" && item.note === AUTO_HELD_NOTE) return settle("waiting", known.local || known.stored || takeBack(known.account, device, now) ? undefined : AUTO_ELSEWHERE_NOTE);
    //refused while server prepared it
    if (item.state === "failed" && MOVE_REFUSED.test(item.note ?? "") && !known.local && known.account?.state === "ready" && !known.account.execution && (item.attempts ?? 0) < AUTO_RETRIES) {
      changed = true;
      return [{ ...item, state: "waiting", note: undefined, attempts: (item.attempts ?? 0) + 1, retriedAt: now }];
    }
    //holder finished or went silent
    if (item.state === "waiting" && item.note === AUTO_ELSEWHERE_NOTE && (!known.account?.execution || takeBack(known.account, device, now))) return settle("waiting");
    if (item.state === "waiting" && !known.local && !known.stored && job.state === "cancelled") return settle("review", "Stopped.");
    return [item];
  });
  return changed ? next : items;
}

function failureNote(item: AutoQueueItem) {
  if (item.note === detectorGainReview) return "No single detector gain could be verified for a complete transit.";
  if (item.note === limbReview) return dwarfNote;
  if (item.note === orbitReview) return "The orbit fit did not converge.";
  if (item.note?.startsWith("Left for you to review.")) return "Auto mode stopped to preserve the saved selection.";
  if (item.note?.startsWith("The target star was not located on the solved image.")) return "The target star could not be verified.";
  return item.note || item.reviewReason;
}

//browser finished before its last heartbeat
function unfinishedInspection(known: AutoFacts, device: string | null | undefined, now: number) {
  const account = known.account;
  if (!account || !opening(account) || account.progress === undefined || account.state === "uploading" || !device
      || account.execution?.runtime !== "browser" || !account.execution.attempt || account.execution.deviceId !== device
      || account.reviewedBy || account.submission || archiveProviderOf(account.sourceName) !== "lco") return false;
  const saved = known.local ?? known.saved;
  if (saved) return saved.state === "ready" && saved.attempt === account.execution.attempt && saved.sourceName === account.sourceName
    && !!saved.telescope?.startsWith("LCO ") && !saved.submission && saved.reviewedBy !== "person";
  return !known.stored && account.inputs?.restore === "archive" && takeBack(account, device, now);
}

//only retry older incomplete matches
function earlierRegistration(item: AutoQueueItem) {
  if (item.state !== "failed" || !item.exhausted || item.recovery !== "registration" || item.profileChecked
      || item.reviewReason !== "Too few usable frames") return null;
  const counts = /^Verified alignment in (\d+) of (\d+) frames\. Insufficient transit coverage\.$/.exec(item.note ?? "");
  if (!counts) return null;
  const matched = Number(counts[1]), total = Number(counts[2]);
  if (total < 5 || total > 320 || matched >= total || !matched && item.alternateChecked) return null;
  return { matched, total };
}

//resolve stops after normal queue recovery
export function resolveAutoQueue(items: AutoQueueItem[], facts: (id: string) => AutoFacts | undefined, now: number, device?: string | null, removing?: ReadonlySet<string>) {
  const current = reconcileAuto(items, facts, now, device, removing);
  let changed = false;
  const resolved = current.map((item): AutoQueueItem => {
    const previous = earlierRegistration(item);
    //late timing could clear every match
    const lateTiming = item.state === "failed" && item.exhausted && item.recovery === "registration" && !item.timingChecked
      && item.reviewReason === "Target star not found" && item.note === "The independent plate solution did not verify the selected target.";
    const narrowFit = item.state === "failed" && item.exhausted && item.recovery === "registration"
      && item.annularChecked && !item.ringFitChecked && item.reviewReason === "Target lost"
      && /^EXOTIC lost the target star in \d+ of \d+ frames\./.test(item.note ?? "");
    const missed = item.state === "failed" && item.exhausted && !item.recovery
      && ["Too few usable frames", "Too short for a transit", "Target star not found"].includes(item.reviewReason ?? "");
    const catalog = item.state === "waiting" && item.checkAt !== undefined
      || item.state === "review" && item.catalogChecked && (item.candidate || CANDIDATE_STOP.test(item.note ?? ""));
    if (item.state !== "review" && !missed && !previous && !narrowFit && !lateTiming && !catalog) return item;
    const known = facts(item.id);
    const account = known?.account;
    const job = known?.local ?? account;
    if (!known || !job) return item;
    const inspected = unfinishedInspection(known, device, now);
    if (missed && !inspected) return item;
    if (account?.state === "succeeded") {
      changed = true;
      return { ...item, state: "done", note: undefined, reviewReason: undefined };
    }
    if (narrowFit && item.note !== account?.error) return item;
    //preserve exclusions from earlier registration attempts
    if (previous && (item.annularChecked || previous.matched) && previous.total !== account?.frameCount) return item;
    if (catalog) {
      //older entries sometimes stored only hosts
      const name = [item.candidate, job.target, known.saved?.target, account?.target, item.name]
        .find((value): value is string => Boolean(value && isCandidate(value)));
      const safe = !account?.submission && !job.submission && account?.reviewedBy !== "person" && job.reviewedBy !== "person"
        && account?.state !== "cancelled" && job.state !== "cancelled";
      if (safe && name) {
        //recheck older unresolved numeric designations
        if (item.catalogMissing === undefined && CANDIDATE_STOP.test(item.note ?? "") && item.checkAt) {
          changed = true;
          return { ...item, state: "waiting", candidate: name, catalogChecked: true, checkAt: 0 };
        }
        if (item.state === "waiting" && item.catalogChecked && item.candidate === name) return item;
        changed = true;
        return { ...item, state: "waiting", candidate: name, catalogChecked: true, checkAt: item.checkAt ?? 0 };
      }
      changed = true;
      if (safe && !item.catalogReopened && (job.state === "ready" || inspected))
        return { ...item, state: "waiting", catalogReopened: true, candidate: undefined, checkAt: undefined, note: undefined };
      return { ...item, state: "failed", exhausted: true, checkAt: undefined, candidate: undefined,
        note: safe ? "A complete candidate designation could not be verified." : "Automatic catalog lookup stopped." };
    }
    const reason = item.reviewReason;
    const tracking = reason === "Target lost" || reason === REFERENCE_ALIGNMENT;
    const blockedCoverage = item.recovery === "coverage" && item.note === "Left for you to review. Check the saved selection before retrying.";
    const stoppedFrames = reason === "Too few usable frames" || reason === "Too short for a transit" || blockedCoverage || lateTiming;
    const gain = item.note === detectorGainReview;
    const locate = reason === "Target star not found" && !item.recovery;
    const eligible = item.execution === "browser" && archiveProviderOf(job.sourceName ?? account?.sourceName) === "lco"
      && job.reviewedBy !== "person" && !job.submission && (previous || narrowFit || lateTiming || !["registration", "gain", "locate"].includes(item.recovery ?? ""));
    if (eligible && (stoppedFrames || tracking || gain || locate)) {
      //wait for actual ownership and availability
      if (!account || !account.telescope && !known.stored && !account.inputs) return item;
      //allow browser failure reports to arrive
      if (known.local?.state === "failed" && known.local.attempt && known.local.attempt === account.execution?.attempt
          && ["queued", "running", "ready"].includes(account.state)) return item;
      const consistent = (!job.attempt || !account.execution?.attempt || job.attempt === account.execution.attempt)
        && (!job.sourceName || job.sourceName === account.sourceName);
      const failed = account.state === "failed" && account.reviewedBy === "auto" && account.execution?.runtime === "browser"
        && (gain ? fitIssue(account)?.kind === "gain" && (job.state === "ready" || fitIssue(job)?.kind === "gain")
          : tracking && badDataReason(account) === reason && (job.state === "ready" || badDataReason(job) === reason));
      const ready = account.state === "ready" && job.state === "ready" && (stoppedFrames || locate || gain);
      const retryInspection = inspected && (stoppedFrames || locate);
      if (consistent && (retryInspection || (failed || ready) && account.telescope?.startsWith("LCO ") && ["ready", "failed"].includes(job.state))
          && !account.submission && account.reviewedBy !== "person" && (!account.execution || account.execution.runtime === "browser")) {
        if (!known.stored && !known.local && !account.inputs) return item;
        const local = known.stored || known.local;
        if (account.execution?.deviceId && account.execution.deviceId !== device && !takeBack(account, device, now)) return item;
        const available = local || (account.inputs?.expired === false || account.inputs?.restore === "archive")
          && (!account.execution || autoReclaims(item) < AUTO_RECLAIMS && takeBack(account, device, now));
        if (available) {
          changed = true;
          return { ...item, state: "waiting", note: undefined, bad: undefined, reviewReason: undefined, stops: undefined, exhausted: undefined,
            attempts: 0, retriedAt: undefined, recovery: gain ? "gain" : locate ? "locate" : "registration",
            ...(previous ? { annularChecked: true } : {}),
            ...(!gain && !locate ? { ringFitChecked: true, alternateChecked: true, profileChecked: true, timingChecked: true } : {}),
            lcoMaskRecovery: failed ? "pending" : undefined };
        }
      }
    }
    if (missed || previous || narrowFit || lateTiming) return item;
    changed = true;
    return { ...item, state: "failed", note: failureNote(item), exhausted: true, bad: undefined, checkAt: undefined };
  });
  return changed ? resolved : current;
}

//next queue step from observation status
export type AutoStep =
  | { kind: "wait"; message: string; needsReload?: true }
  | { kind: "open" }                      //open and inspect in this browser
  | { kind: "review" }                    //run review steps
  | { kind: "restore"; count: "attempts" | "interruptions" } //restore failed browser run and rerun
  | { kind: "again"; delivery?: boolean } //ask account to retry failed run
  | { kind: "fetch"; delivery?: boolean } //redownload night from archive
  | { kind: "reclaim"; attempt: string }  //release stale assignment then reopen
  | { kind: "recover-archive"; attempt: string }
  | { kind: "settle"; state: "done" | "review" | "failed" | "waiting"; note?: string; bad?: string; saving?: boolean };

//redownload expired archive frames a few times
function expiredStep(item: AutoQueueItem, job: JobFacts): AutoStep {
  if (job.inputs?.restore !== "archive") return { kind: "settle", state: "failed", note: "Source data expired. Upload the file again." };
  if (delayedRestore(job)) return { kind: "fetch", delivery: true };
  if ((item.attempts ?? 0) >= AUTO_RETRIES) return { kind: "settle", state: "failed", note: EXPIRED_RETRIES };
  return { kind: "fetch" };
}

//retry unless data or person needed
function failedStep(item: AutoQueueItem, job: JobFacts, where: "local" | "account"): AutoStep {
  const failure = autoFailure(job, item.note), note = job.error || job.message || (where === "account" && (job.progress ?? 0) < 19 ? "Import failed." : "The run failed.");
  if (where === "account" && item.flatRecovery === "pending" && !job.execution && !job.reviewedBy
      && archiveProviderOf(job.sourceName) === "noirlab" && (job.progress ?? 19) < 19
      && failure.kind === "data" && failure.reason === "Unusable flat frames") return { kind: "again", delivery: true };
  if (where === "local" && (item.rotationRecovery === "pending" || item.iooRecovery === "pending"
      || item.microRecovery === "pending" || item.lcoMaskRecovery === "pending")
      && failure.kind === "data" && failure.reason === "Target lost")
    return { kind: "restore", count: "attempts" };
  if (where === "local" && item.lcoMaskRecovery === "pending" && (item.recovery === "reference" || item.recovery === "registration")
      && failure.kind === "data" && failure.reason === REFERENCE_ALIGNMENT)
    return { kind: "restore", count: "attempts" };
  if (where === "local" && item.lcoMaskRecovery === "pending" && item.recovery === "gain" && fitIssue(job)?.kind === "gain")
    return { kind: "restore", count: "attempts" };
  if (failure.kind === "data") return { kind: "settle", state: "failed", note, bad: failure.reason };
  if (failure.kind === "person") return { kind: "settle", state: "review", note: failure.note ?? note };
  if (failure.kind === "reload") return { kind: "wait", message: "Reload this page to continue", needsReload: true };
  if (where === "account" && (needsRoom(job) || deliveryDelayed(job))) return { kind: "again", delivery: true };
  if (failure.kind === "interrupted" && where === "local") {
    return (item.interruptions ?? 0) < AUTO_INTERRUPTIONS ? { kind: "restore", count: "interruptions" } : { kind: "settle", state: "failed", note };
  }
  if ((item.attempts ?? 0) >= AUTO_RETRIES) return { kind: "settle", state: "failed", note: `${note} Tried ${AUTO_RETRIES + 1} times.` };
  return where === "local" ? { kind: "restore", count: "attempts" } : { kind: "again" };
}

//opening or measured transfer message
export function autoOpeningMessage(progress: string | undefined) {
  return progress && reductionProgress(progress) ? progress : "Opening";
}

export function autoStep(item: AutoQueueItem, local: JobFacts | undefined, account: JobFacts | undefined, stored = false, device?: string | null, now = Date.now()): AutoStep {
  const job = item.execution === "browser" ? local : account;
  const recovering = item.recovery || item.orbitRecovery || item.dwarfRecovery;
  const dwarf = item.execution === "browser" && !item.attempts && legacyDwarf(account, local);
  const issue = !local && account?.state === "failed" && fitIssue(account);
  if (issue && !dwarf && !legacyOrbit(account) && !(issue.kind === "gain" && item.recovery === "gain" && item.lcoMaskRecovery === "pending"))
    return { kind: "settle", state: "review", note: issue.message };
  if (account?.state === "succeeded" && (recovering || local?.state === "failed")) return { kind: "settle", state: "done" };
  if (recovering && (account?.state === "cancelled" || account?.submission || local?.submission
      || account?.reviewedBy === "person" || local?.reviewedBy === "person"))
    return { kind: "settle", state: "review", note: "Left for you to review." };
  if (item.recovery === "first" && !item.attempts && local?.state === "failed")
    return item.execution === "browser" && liverpoolReference(account, local) && (!account?.execution?.deviceId || account.execution.deviceId === device)
      ? { kind: "restore", count: "attempts" }
      : { kind: "settle", state: "review", note: "Left for you to review. Check the saved selection before retrying." };
  if (item.execution === "browser" && local?.state === "failed" && !local.submission && local.reviewedBy !== "person"
      && !local.sourceUnavailable && !item.attempts && (dwarf || fitIssue(local)?.kind === "orbit" && legacyOrbit(account)))
    return { kind: "restore", count: "attempts" };
  if (item.execution === "browser" && !local) {
    if (account?.state === "succeeded") return { kind: "settle", state: "done" };
    //stored files open from here
    if (stored) return { kind: "open" };
    //wait for account inspection to finish
    if (!account) return { kind: "wait", message: "Opening" };
    if (expired(account)) return expiredStep(item, account);
    if (takeBack(account, device, now)) return autoReclaims(item) < AUTO_RECLAIMS ? { kind: "reclaim", attempt: account.execution!.attempt! }
      : { kind: "settle", state: "failed", note: `Could not open this observation in this browser. Tried ${AUTO_RECLAIMS} times.` };
    if (account.state === "cancelled") return { kind: "settle", state: "review", note: "Stopped." };
    //give lane away while another browser works
    if (account.execution) return { kind: "settle", state: "waiting", note: AUTO_ELSEWHERE_NOTE };
    if (account.state === "failed") return failedStep(item, account, "account");
    if (account.state !== "ready") return { kind: "wait", message: account.message || (opening(account) ? "Importing" : "Running EXOTIC") };
    return { kind: "open" };
  }
  if (!job) return { kind: "wait", message: "Opening" };
  if (item.execution === "server" && expired(job)) return expiredStep(item, job);
  if (job.state === "ready") return { kind: "review" };
  if (job.state === "succeeded") {
    //keep lane until results saved
    if (item.execution === "browser" && !job.synced && !job.accountResults && account?.state !== "succeeded") {
      return job.syncError ? { kind: "settle", state: "waiting", saving: true, note: job.syncError } : { kind: "wait", message: "Saving results" };
    }
    return { kind: "settle", state: "done" };
  }
  if (job.state === "failed" && item.execution === "browser" && job.sourceUnavailable && job.adoptReceipt && job.attempt && isArchiveSource(job.sourceName)) {
    if (account?.state === "succeeded") return { kind: "settle", state: "done" };
    if (account?.state === "cancelled") return { kind: "settle", state: "review", note: "Stopped." };
    return (item.sourceAttempts ?? 0) <= AUTO_RETRIES ? { kind: "recover-archive", attempt: job.attempt }
      : { kind: "settle", state: "failed", note: item.note || "Could not restore the archive originals." };
  }
  if (job.state === "failed") return failedStep(item, job, item.execution === "browser" ? "local" : "account");
  if (job.state === "cancelled") return { kind: "settle", state: "review", note: "Stopped." };
  if (["queued", "running", "uploading"].includes(job.state)) return { kind: "wait", message: job.message || (opening(job) ? "Opening" : "Running EXOTIC") };
  return { kind: "wait", message: job.message || "Waiting" };
}

//picked datasets wait here, server takes few
export type AutoImportProvider = ArchiveProvider;
export type AutoImport = {
  key: string; provider: AutoImportProvider; runId: string; name: string; addedAt: number;
  //archive search that listed the run
  query?: unknown;
  //shown in row until imported
  night?: string; frames?: number;
  state: "waiting" | "failed" | "review";
  checkAt?: number;
  //why import failed
  note?: string;
  bad?: string;
  exhausted?: boolean;
  //times server had no room
  refusals?: number;
  //checked supplementary stellar measurements
  stellarChecked?: boolean;
  catalogMissing?: boolean;
};
//start imports only this far ahead
export const AUTO_IMPORT_AHEAD = 3;

export function canStartAutoImport(items: AutoQueueItem[], now = Date.now(), pausedDeliveries?: ReadonlySet<string>) {
  const waiting = items.filter(item => item.state === "waiting" && item.checkAt === undefined);
  if (waiting.length < AUTO_IMPORT_AHEAD) return true;
  //admit one night during delayed retries
  return waiting.length < 2 * AUTO_IMPORT_AHEAD && waiting.every(item => autoStopPaused(item, now) || pausedDeliveries?.has(item.id));
}

//watch the account download occupying the slot
export function activeAutoDownload(jobs: readonly Pick<JobRecord, "state" | "progress" | "execution" | "id" | "sourceName">[]) {
  const downloads = jobs.filter(job => !job.execution && (job.state === "running" || job.state === "queued")
    && job.progress < 19 && isArchiveSource(job.sourceName));
  return (downloads.find(job => job.state === "running") ?? downloads[0])?.id;
}

//share the account slot with retries
export function autoDownloadTurn(items: AutoQueueItem[], jobs: readonly JobRecord[], stored: ReadonlySet<string>,
  starting: boolean, now = Date.now()) {
  const active = activeAutoDownload(jobs);
  const updated = active && jobs.find(job => job.id === active)?.updatedAt;
  //allow recovery from stale account status
  const busy = starting || Boolean(updated && Math.abs(now - Date.parse(updated)) < 2 * RETRY_PAUSE);
  const pausedDeliveries = new Set<string>();
  let retry: string | undefined;
  let delivery: AutoQueueItem | undefined;
  const candidates = items.filter(item => {
    if (item.state !== "waiting" && item.state !== "working") return true;
    if (item.execution === "browser" && stored.has(item.id)) return true;
    const account = jobs.find(job => job.id === item.id);
    if (!account || account.execution || !isArchiveSource(account.sourceName)
        || (account.state !== "failed" && !expired(account))) return true;
    const step = autoStep(item, undefined, account, false, undefined, now);
    if (step.kind !== "again" && step.kind !== "fetch") return true;
    if (busy || retry) return false;
    if (item.state === "waiting" && !autoReady(item, { account, stored: false }, undefined, now)) {
      pausedDeliveries.add(item.id);
      return false;
    }
    retry = item.id;
    //inspection needs no browser worker
    if (!active && item.state === "waiting" && item.execution === "browser" && !account.reviewedBy
        && (account.progress ?? 19) < 19) {
      const ready = new Set(jobs.filter(job => job.state === "ready" && !job.execution && !expired(job) && !stored.has(job.id)).map(job => job.id));
      const ahead = items.filter(entry => entry.state === "waiting" && entry.checkAt === undefined && ready.has(entry.id));
      if (ahead.length < AUTO_IMPORT_AHEAD) delivery = item;
      return false;
    }
    return true;
  });
  const canImport = (lanes: AutoQueueItem[]) => !busy && !delivery && !lanes.some(item => item.id === retry) && canStartAutoImport(items, now, pausedDeliveries);
  return { active, candidates, delivery, canImport };
}

const LOW_STORAGE = "Storage is low. Try again when space is available.";

//mirror the account allowance exclusions
export function heldSourceCount(jobs: readonly Pick<JobRecord, "state" | "execution">[]) {
  return jobs.reduce((n, job) => n + Number(!job.execution && job.state !== "succeeded" && job.state !== "deleting"), 0);
}

export function autoImportPause(reason: string | ImportDelay, download?: string, now = Date.now(),
  context?: { held: number; storageWaits?: number }): { until: number; download?: string; held?: number; storageWaits?: number } {
  const message = typeof reason === "string" ? reason : reason.message;
  if (download && message.startsWith("Waiting for your other download to finish")) return { until: now + 60_000, download };
  if (context && typeof reason !== "string") {
    if (reason.hold && message.startsWith("Your unreduced observations hold "))
      return { until: now + 30_000, held: context.held };
    if (reason.capacity) {
      //try smaller nights before backing off
      const storageWaits = Math.min(3, (context.storageWaits ?? 0) + 1);
      return { until: now + (storageWaits === 1 ? 2000 : storageWaits === 2 ? 8000 : 30_000), storageWaits };
    }
  }
  return { until: now + 30_000, download: undefined };
}

export function remainingImportPause(pause: ReturnType<typeof autoImportPause> | null, download?: string, now = Date.now(), held?: number) {
  if (!pause || pause.download && pause.download !== download || pause.held !== undefined && held !== undefined && held < pause.held) return 0;
  return Math.max(0, pause.until - now);
}
export const AUTO_IMPORT_ENDPOINT: Record<AutoImportProvider, string> = { microobservatory: "/api/microobservatory", lco: "/api/lco", liverpool: "/api/liverpool",
  eso: "/api/eso", noirlab: "/api/noirlab" };
export const AUTO_IMPORT_LIMIT = 2000;
const IMPORT_REFUSALS = 120;
export const autoImportKey = (provider: AutoImportProvider, runId: string) => `${provider}:${runId}`;

//add once and retry failed ones
export function addAutoImport(items: AutoImport[], added: Pick<AutoImport, "provider" | "runId" | "name" | "query" | "night" | "frames">, now = Date.now()): AutoImport[] {
  const key = autoImportKey(added.provider, added.runId);
  if (items.some(item => item.key === key && item.state === "waiting") || items.length >= AUTO_IMPORT_LIMIT) return items;
  return [...items.filter(item => item.key !== key), { ...added, key, addedAt: now, state: "waiting" }];
}
export const removeAutoImport = (items: AutoImport[], key: string) => items.some(item => item.key === key) ? items.filter(item => item.key !== key) : items;

//preserve new and restarted imports
export function removeBadImports(items: AutoImport[], confirmed: AutoImport[]) {
  const selected = new Map(confirmed.map(item => [item.key, item.addedAt]));
  const kept = items.filter(item => selected.get(item.key) !== item.addedAt || autoOutcome(item) !== "bad");
  return kept.length === items.length ? items : kept;
}

const importReason = (note: string) => badDataReason({ state: "failed", error: note }) ?? dataStop(note);
function classifyImport(item: AutoImport): AutoImport {
  if (!item.note || item.state === "waiting" && !item.stellarChecked) return item;
  const bad = importReason(item.note);
  if (bad && reviewReasons.has(bad)) return { ...item, state: "failed", exhausted: true, bad: undefined, checkAt: undefined };
  return bad ? { ...item, state: "failed", bad, checkAt: undefined } : item;
}

export function parseAutoImports(text: string | null): AutoImport[] {
  if (!text) return [];
  try {
    const value: unknown = JSON.parse(text);
    if (!Array.isArray(value)) return [];
    return value.filter((item): item is AutoImport => Boolean(item) && typeof item.runId === "string" && typeof item.name === "string" && typeof item.addedAt === "number"
      && item.provider in AUTO_IMPORT_ENDPOINT && item.key === autoImportKey(item.provider, item.runId) && (item.state === "waiting" || item.state === "failed"
        || item.state === "review" && (Number.isFinite(item.checkAt) || typeof item.note === "string" && reviewReasons.has(importReason(item.note) ?? "")))
      //older version kept workspace picks as failures
      && !(item.state === "failed" && item.note === "Already in your workspace.")).slice(0, AUTO_IMPORT_LIMIT)
      .map(item => item.state === "review" && !item.stellarChecked && item.note === "Published transit timing or fit parameters are missing."
        ? { ...item, state: "waiting" as const, note: undefined, checkAt: undefined, stellarChecked: true }
        : item.state === "review" && item.checkAt !== undefined
        ? { ...item, state: "waiting" as const }
        : item.state === "waiting" && !Number.isFinite(item.checkAt) && item.checkAt !== undefined
          ? { ...item, checkAt: undefined } : classifyImport(item));
  } catch { return []; }
}

export const catalogRetryAt = (temporary = false, now = Date.now()) => now + (temporary ? 5 * 60_000 : 6 * 3600_000);
export const autoImportReady = (item: AutoImport) => item.state === "waiting" && item.checkAt === undefined;

//hint only the next eligible target
export function autoImportBody(item: AutoImport, items: AutoImport[], confirmImport: boolean) {
  const request = { runId: item.runId, confirmImport, auto: true, query: item.query };
  const next = items.find(entry => entry.key !== item.key && autoImportReady(entry));
  if (next && next.name.length <= 80) {
    const body = JSON.stringify({ ...request, nextTarget: next.name });
    if (new TextEncoder().encode(body).length <= 1024) return body;
  }
  return JSON.stringify(request);
}

export function settleCatalogCheck(items: AutoQueueItem[], id: string, candidate: string, due: number, ready: boolean, temporary: boolean, now = Date.now()) {
  const item = items.find(entry => entry.id === id);
  if (!item?.catalogChecked || (item.checkAt ?? 0) !== due || item.state !== "review" && !(item.state === "waiting" && item.checkAt !== undefined)) return items;
  if (ready) {
    if (item.state === "waiting") return updateAutoItem(items, id, { candidate: undefined, checkAt: undefined, note: undefined, catalogMissing: undefined, catalogRetried: candidate, stops: undefined, retriedAt: undefined });
    const queued = enqueueAuto(items, { id, name: item.name, execution: item.execution }, now);
    if (queued !== items) return queued;
  }
  if (!ready && !temporary && item.catalogMissing) return updateAutoItem(items, id, { state: "failed", exhausted: true,
    note: "Required catalog parameters are still missing.", candidate: undefined, checkAt: undefined });
  return updateAutoItem(items, id, { state: "waiting", candidate, catalogMissing: item.catalogMissing || !temporary,
    checkAt: catalogRetryAt(ready || temporary, now) });
}

//retry deferred picks behind fresh imports
export function recheckImports(items: AutoImport[], now = Date.now()): AutoImport[] {
  const due = (item: AutoImport) => item.state !== "failed" && (item.checkAt ?? Infinity) <= now;
  if (!items.some(due)) return items;
  return [...items.filter(item => !due(item)), ...items.filter(due).map(item => ({ ...item, state: "waiting" as const, note: undefined, checkAt: undefined }))];
}

type CatalogReview = { kind: "review"; message: string; temporary: boolean };
//server answer meaning for queue
type ImportDelay = { kind: "later"; message: string; hold?: boolean; outage?: boolean; capacity?: boolean };
export type AutoImportOutcome<Job> = CatalogReview | { kind: "imported"; job: Job } | { kind: "present" } | { kind: "confirm" } | ImportDelay | { kind: "failed"; message: string };
export function autoImportOutcome<Job extends { id: string }>(status: number, body: unknown): AutoImportOutcome<Job> {
  const fields = body && typeof body === "object" ? body as { job?: Job; error?: unknown; review?: unknown; temporary?: unknown; confirmationRequired?: unknown; storageLimit?: unknown; updating?: unknown; busy?: unknown;
    history?: unknown; matches?: unknown; submissionCheckError?: unknown } : null;
  const message = typeof fields?.error === "string" && fields.error ? fields.error : typeof body === "string" && body.trim() && body.length < 300 ? body.trim() : "";
  if (status >= 200 && status < 300) return fields?.job && typeof fields.job.id === "string" ? { kind: "imported", job: fields.job } : { kind: "failed", message: "The import did not start." };
  //never import a dataset twice automatically
  if (status === 409 && fields?.confirmationRequired) {
    const listed = (value: unknown) => Array.isArray(value) && value.length > 0;
    //import when aavso did not answer
    if (fields.submissionCheckError && !listed(fields.history) && !listed(fields.matches)) return { kind: "confirm" };
    //already present so drop the pick
    return { kind: "present" };
  }
  if (status === 409 && fields?.review === true) return { kind: "review", message: message || "Review fit parameters.", temporary: fields.temporary === true };
  //wait for storage allowance to free up
  if (status === 409 && fields?.storageLimit) return { kind: "later", hold: true, message: message || "Waiting for room in your account." };
  //wait for deployment without using tries
  if (fields?.updating) return { kind: "later", hold: true, message: "Waiting for a site update." };
  //let smaller archive nights proceed
  if (status === 409 && fields?.busy && message === LOW_STORAGE)
    return { kind: "later", message, outage: true, capacity: true };
  //wait while server downloads other nights
  if (status === 409 && fields?.busy) return { kind: "later", hold: true, message: message || "The server has no room for another import yet." };
  if (status === 409 && needsReview(message)) return { kind: "failed", message };
  //keep place and retry later
  if (status === 409) return { kind: "later", message: message || "The server has no room for another import yet." };
  if (autoRetryLater(status, message)) return { kind: "later", message: message || "Service unavailable. Try again shortly.", outage: true };
  if (status === 401) return { kind: "failed", message: "Sign in again, then add it to the queue." };
  return { kind: "failed", message: message || "This dataset cannot be imported." };
}

//record import outcome on waiting list
export function settleAutoImport(items: AutoImport[], key: string, outcome: CatalogReview | { kind: "imported" } | { kind: "present" } | ImportDelay | { kind: "failed"; message: string }, now = Date.now()): AutoImport[] {
  if (outcome.kind === "imported" || outcome.kind === "present") return removeAutoImport(items, key);
  if (outcome.kind === "later" && outcome.hold) return items;
  return items.map(item => {
    if (item.key !== key) return item;
    if (outcome.kind === "review") {
      const exhausted = item.catalogMissing && !outcome.temporary;
      return classifyImport({ ...item, state: exhausted ? "failed" : "waiting", note: outcome.message, exhausted,
        catalogMissing: item.catalogMissing || !outcome.temporary,
        checkAt: exhausted ? undefined : catalogRetryAt(outcome.temporary, now), refusals: undefined, stellarChecked: true });
    }
    const refusals = Math.min(IMPORT_REFUSALS, (item.refusals ?? 0) + 1);
    if (outcome.kind === "later" && (outcome.outage || SERVICE_OUTAGE.test(outcome.message) || refusals < IMPORT_REFUSALS)) {
      //let other archives proceed between retries
      const wait = Math.min(300_000, 30_000 * 2 ** (refusals - 1));
      return { ...item, state: "waiting", refusals, checkAt: now + wait, note: outcome.message };
    }
    return classifyImport({ ...item, state: "failed", note: outcome.message, checkAt: undefined, refusals: undefined });
  });
}

//queue state for the banner
export type AutoActivity = { line: string; percent: number | null; active: boolean };
export function autoActivity({ items, imports, lanes, serverImports, importing, importNote, updating, moving, elsewhere }: {
  items: AutoQueueItem[]; imports: AutoImport[];
  //observations this tab works on
  lanes: { name: string; message: string; percent: number | null }[];
  //imports server is downloading or checking
  serverImports: { name: string; message: string }[];
  //dataset server is asked to import
  importing: { name: string; night?: string } | null;
  //why last import was put off
  importNote: string | null;
  updating: boolean; moving: boolean; elsewhere: boolean;
}): AutoActivity {
  const open = items.filter(item => item.state === "waiting" || item.state === "working");
  const waiting = items.filter(item => item.state === "waiting").length, working = open.length - waiting;
  const toImport = imports.filter(pick => pick.state === "waiting").length;
  const total = items.length + imports.length;
  const settled = total - open.length - toImport;
  const partial = lanes.reduce((sum, lane) => sum + Math.min(Math.max(lane.percent ?? 0, 0), 100) / 100, 0);
  const percent = total ? Math.min(100, 100 * (settled + Math.min(partial, working)) / total) : null;
  if (elsewhere) return { line: "Running in another tab.", percent, active: false };
  const active = open.length > 0 || toImport > 0 || Boolean(importing) || serverImports.length > 0;
  //one statement for the queue
  const line = lanes.length === 1 ? `${lanes[0].name}: ${lanes[0].message || "running"}`
    : lanes.length > 1 ? `${lanes.length} observations running`
    : updating ? "Paused while the site updates"
    : moving ? "Moving onto the new release"
    : serverImports.length === 1 ? `Importing ${serverImports[0].name}: ${serverImports[0].message}`
    : serverImports.length > 1 ? `Importing ${serverImports.length} datasets on the server`
    : importing ? `Starting the import of ${importing.name}${importing.night ? `, ${importing.night}` : ""}`
    : waiting && open.every(item => item.checkAt !== undefined) && !imports.some(autoImportReady) ? "Waiting for catalog data"
    : waiting && open.every(item => autoStopPaused(item)) && (!imports.some(autoImportReady) || !canStartAutoImport(items)) ? "Waiting to retry observations"
    : waiting ? "Starting the next observation"
    : toImport && !imports.some(autoImportReady) ? "Waiting to retry imports"
    : toImport && importNote ? `Next import waits: ${importNote}`
    : !active && (items.some(retryableFailure) || imports.some(retryableFailure)) ? "Retry available"
    : !active ? "Queue finished" : toImport ? "Starting the next import" : "Working";
  return { line, percent, active };
}

type QueueProgress = {
  items: AutoQueueItem[]; imports: AutoImport[]; jobs: JobRecord[];
  stage: AutoStage | null; updating: boolean; moving: boolean;
};

//banner and pop out share status
export function autoQueueProgress({ items, imports, jobs, stage, updating, moving }: QueueProgress) {
  const submitted = new Set(jobs.filter(job => job.submission?.state === "submitted").map(job => job.id));
  const listed = items.filter(item => item.state !== "done" || !submitted.has(item.id));
  const label = (job: JobRecord | undefined, fallback: string) => job?.target ?? job?.sourceName.replace(/\.(zip|tar|gz|fits?)$/i, "") ?? fallback;
  const working = new Set(listed.filter(item => item.state === "working").map(item => item.id));
  const lanes = (stage?.lanes ?? []).map(lane => ({
    name: label(jobs.find(job => job.id === lane.id), listed.find(item => item.id === lane.id)?.name ?? "Observation"),
    message: lane.message, percent: lane.percent,
  }));
  const serverImports = jobs.filter(job => (job.state === "queued" || job.state === "running")
    && job.execution?.kind !== "local" && !("attempt" in job) && !working.has(job.id))
    .map(job => ({ id: job.id, name: label(job, "Dataset"), message: job.message }));
  const activity = autoActivity({ items: listed, imports, updating, moving, elsewhere: Boolean(stage?.elsewhere), lanes, serverImports,
    importing: stage?.imports.importing ?? null, importNote: stage?.imports.note ?? null });
  const counts = autoQueueCounts(listed, imports);
  return { summary: queueSummary(counts), activity, serverImports, failed: counts.failed };
}

export function autoProgressTasks(progress: QueueProgress) {
  const { summary, activity, serverImports } = autoQueueProgress(progress);
  const { items, jobs, stage, updating, moving } = progress;
  const waiting = new Set(items.filter(item => item.state === "waiting").map(item => item.id));
  const imports = serverImports.filter(job => waiting.has(job.id));
  const single = stage?.lanes.length === 1 ? stage.lanes[0] : undefined;
  const browserRow = single && jobs.some(job => job.id === single.id && "controlledHere" in job && job.controlledHere
    && (job.state === "queued" || job.state === "running"));
  const importRow = !stage?.lanes.length && !updating && !moving && imports.length === 1 && serverImports.length === 1;
  const message = browserRow ? [summary, "1 running"].filter(Boolean).join(" · ")
    : [summary, importRow ? "" : activity.line].filter(Boolean).join("\n");
  return [
    { id: "auto-queue", title: "Auto queue", message: message || activity.line, percent: activity.percent, showPercent: false },
    ...imports.map(job => ({ id: `observation:${job.id}`, title: job.name, message: job.message,
      percent: reductionProgress(job.message)?.percent ?? null })),
  ];
}
