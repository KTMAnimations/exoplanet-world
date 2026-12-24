// Auto mode runs unattended, often overnight, so nothing may leave it waiting for good. Whatever the cause, a
// stall looks the same from here: work is queued and nothing about it changes. This watches for that, so a
// stall with a cause nobody has met yet still ends.

/** With work queued and nothing changing for this long, auto mode is stalled. */
export const AUTO_STALL_MS = 15 * 60_000;
/** A release holds new work for up to half an hour. Past this, "the site is updating" no longer excuses a stall. */
export const AUTO_UPDATE_ALLOWANCE_MS = 45 * 60_000;
/** The watch runs once a minute. A longer gap means the computer slept or the tab was frozen: that is not a stall. */
export const AUTO_WATCH_GAP_MS = 3 * 60_000;
/** The queue as a whole, beside each observation being worked on. */
export const WHOLE_QUEUE = "";

/** What the queue holds goes to the service log this often while it has work, so a queue kept in a browser can
 *  be followed from the server. */
export const AUTO_STATUS_MS = 10 * 60_000;
/** A page nobody has touched for this long, or one out of sight, may be reloaded onto a newer release. */
export const AUTO_MOVE_IDLE_MS = 10 * 60_000;

/** A run of EXOTIC in progress in this tab. A reload would start the fit over, so the page does not move under it. */
export const autoFitting = (jobs: { state?: string | null; progress?: number | null; controlledHere?: boolean; serverMode?: boolean }[]) =>
  jobs.some(job => job.controlledHere && !job.serverMode && ["queued", "running"].includes(job.state ?? "") && (job.progress ?? 0) >= 19);

/** What to do about a newer release on the server. An open page keeps the code it loaded, so without this a
 *  queue left running overnight carries on under rules a release has since replaced.
 *  stay: nothing to do, or someone is using the page. hold: start nothing new until the fits here, and the
 *  observations the queue has in hand, finish.
 *  reload: move onto the new release now. */
export function autoMoveStep({ outdated, idle, fitting }: { outdated: boolean; idle: boolean; fitting: boolean }): "stay" | "hold" | "reload" {
  if (!outdated || !idle) return "stay";
  return fitting ? "hold" : "reload";
}

/** One line of counts for the service log. */
export function autoStatusLine(items: { state: string; bad?: string }[], imports: { state: string }[]): string {
  const count = (state: string, bad = false) => items.filter(item => item.state === state && Boolean(item.bad) === bad).length;
  return [[count("working"), "running"], [count("waiting"), "waiting"], [imports.filter(pick => pick.state === "waiting").length, "to import"],
    [count("done"), "done"], [count("review"), "need review"], [count("failed"), "failed"], [count("failed", true), "bad data"]]
    .map(([n, label]) => `${n} ${label}`).join(", ");
}

/** What an observation last reported. `log` is the end of its run log, which moves while a fit is sampling.
 *  The time a record was last saved is left out: this browser's heartbeat moves it every two minutes. */
export type WatchedJob = { state?: string | null; progress?: number | null; message?: string | null; error?: string | null; log?: string | null };
export const watchedJob = (job: WatchedJob | undefined) => job ? [job.state, job.progress, job.message, job.error, job.log?.slice(-80)].map(value => value ?? "").join("|") : "-";

/** `mark` is everything that changes when the subject moves; `since` is when it last changed; `stalls` is how
 *  often it has stalled, kept for as long as the observation is in the queue. */
export type AutoWatchEntry = { mark: string; since: number; stalls: number };
export type AutoWatch = { at: number; entries: Record<string, AutoWatchEntry> };
/** reload: load the page afresh, which restores the queue and whatever was running.
 *  set-aside: an observation that stalled again after a reload is stopped, so those behind it run. */
export type AutoWatchAction = { kind: "reload" | "set-aside"; id: string; stalls: number; waited: number };

export function parseAutoWatch(text: string | null): AutoWatch | null {
  try {
    const value = text ? JSON.parse(text) : null;
    if (!value || typeof value.at !== "number" || !value.entries || typeof value.entries !== "object") return null;
    const entries = Object.fromEntries(Object.entries(value.entries as Record<string, AutoWatchEntry>).filter(([, entry]) =>
      entry && typeof entry.mark === "string" && typeof entry.since === "number" && typeof entry.stalls === "number"));
    return { at: value.at, entries };
  } catch { return null; }
}

/** One look at the queue. `subjects` are the observations this browser is working on, and `WHOLE_QUEUE` while
 *  anything is waiting; `keep` are the observations still in the queue, whose stall counts are remembered.
 *  `paused` is a wait that is expected to end without help: the site updating, or another tab running the queue.
 *
 *  An observation's first stall reloads the page. If it stalls again it is set aside. The queue as a whole can
 *  only be reloaded, at most every quarter, half and then full hour while nothing at all changes. */
export function autoWatchTick(saved: AutoWatch | null, subjects: { id: string; mark: string }[], keep: string[], now: number, paused = false): { watch: AutoWatch; action: AutoWatchAction | null } {
  const slept = !saved || now - saved.at > AUTO_WATCH_GAP_MS || now < saved.at;
  const kept = new Set([...keep, ...subjects.map(subject => subject.id)]);
  const entries: Record<string, AutoWatchEntry> = {};
  for (const [id, entry] of Object.entries(saved?.entries ?? {})) {
    // Time asleep or paused does not count, and neither does time spent off the list of subjects.
    if (kept.has(id)) entries[id] = slept || paused || !subjects.some(subject => subject.id === id) ? { ...entry, since: now } : entry;
  }
  let action: AutoWatchAction | null = null;
  // An observation is judged before the queue it is part of, so the first action names what stalled.
  for (const subject of [...subjects].sort((a, b) => Number(a.id === WHOLE_QUEUE) - Number(b.id === WHOLE_QUEUE))) {
    const entry = entries[subject.id];
    if (!entry || entry.mark !== subject.mark) {
      // The whole queue moving again clears its count. An observation keeps its own: one that gets a little
      // further after each reload and stalls there would otherwise be reloaded for ever.
      entries[subject.id] = { mark: subject.mark, since: now, stalls: subject.id === WHOLE_QUEUE ? 0 : entry?.stalls ?? 0 };
      continue;
    }
    const whole = subject.id === WHOLE_QUEUE, waited = now - entry.since;
    const allowed = whole ? AUTO_STALL_MS * Math.min(4, 2 ** entry.stalls) : AUTO_STALL_MS;
    if (action || paused || waited < allowed) continue;
    const stalls = entry.stalls + 1;
    entries[subject.id] = { ...entry, since: now, stalls };
    action = { kind: whole || stalls === 1 ? "reload" : "set-aside", id: subject.id, stalls, waited };
  }
  // Whatever is done about one subject gives the others a fresh start with it.
  if (action) for (const id of Object.keys(entries)) entries[id] = { ...entries[id], since: now };
  return { watch: { at: now, entries }, action };
}
