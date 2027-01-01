//stalled auto mode must still end

//stalled after fifteen idle minutes
export const AUTO_STALL_MS = 15 * 60_000;
//release hold allowance before stall counts
export const AUTO_UPDATE_ALLOWANCE_MS = 45 * 60_000;
//long gap means sleep not stall
export const AUTO_WATCH_GAP_MS = 3 * 60_000;
//key for the whole queue
export const WHOLE_QUEUE = "";
//site check gives up after this
export const SITE_PROBE_MS = 15_000;

//whether site answers and which release
export async function probeSite(fetcher: typeof fetch = fetch, timeout = SITE_PROBE_MS): Promise<{ up: boolean; build: string | null }> {
  if (typeof navigator !== "undefined" && navigator.onLine === false) return { up: false, build: null };
  try {
    const response = await fetcher("/api/health", { cache: "no-store", signal: AbortSignal.timeout(timeout) });
    const body = await response.json() as { service?: unknown; build?: unknown } | null;
    return body?.service === "exoplanet-world-web" ? { up: true, build: typeof body.build === "string" ? body.build : null } : { up: false, build: null };
  } catch { return { up: false, build: null }; }
}

//how often queue status is logged
export const AUTO_STATUS_MS = 10 * 60_000;
//stopped queue still reports, less often
export const AUTO_STOPPED_STATUS_MS = 30 * 60_000;
//idle pages may reload onto new release
export const AUTO_MOVE_IDLE_MS = 10 * 60_000;

//skip reload during exotic fit
export const autoFitting = (jobs: { state?: string | null; progress?: number | null; controlledHere?: boolean; serverMode?: boolean }[]) =>
  jobs.some(job => job.controlledHere && !job.serverMode && ["queued", "running"].includes(job.state ?? "") && (job.progress ?? 0) >= 19);

//what to do about newer release
export function autoMoveStep({ outdated, idle, fitting }: { outdated: boolean; idle: boolean; fitting: boolean }): "stay" | "hold" | "reload" {
  if (!outdated || !idle) return "stay";
  return fitting ? "hold" : "reload";
}

//one line of counts for log
export function autoStatusLine(items: { state: string; bad?: string }[], imports: { state: string; bad?: string; exhausted?: boolean }[]): string {
  const count = (state: string, bad = false) => items.filter(item => item.state === state && Boolean(item.bad) === bad).length;
  return [[count("working"), "running"], [count("waiting"), "waiting"], [imports.filter(pick => pick.state === "waiting").length, "to import"],
    [count("done"), "done"], [count("review") + count("failed") + imports.filter(pick => pick.state === "review" || pick.exhausted).length, "failed"],
    [count("failed", true) + imports.filter(pick => pick.state === "failed" && pick.bad).length, "bad data"],
    [imports.filter(pick => pick.state === "failed" && !pick.bad && !pick.exhausted).length, "not imported"]]
    .map(([n, label]) => `${n} ${label}`).join(", ");
}

type Stoppable = { state: string; note?: string; bad?: string };
//entries waiting on try failed again
const needsAttention = (item: Stoppable) => item.state === "failed" && !item.bad || item.state === "review";
export const autoStopped = (items: Stoppable[], imports: Stoppable[]) =>
  items.filter(needsAttention).length + imports.filter(needsAttention).length;
//report often while moving, stopped less
export function autoStatusDue(moving: boolean, stopped: number, sinceReport: number): boolean {
  return sinceReport >= (moving ? AUTO_STATUS_MS : stopped ? AUTO_STOPPED_STATUS_MS : Infinity);
}
//commonest reasons entries stopped
export function autoStopNotes(items: Stoppable[], imports: Stoppable[]): string {
  const notes = new Map<string, number>();
  for (const entry of [...items.filter(needsAttention), ...imports.filter(needsAttention)]) {
    const note = (entry.note || "no reason recorded").slice(0, 120);
    notes.set(note, (notes.get(note) ?? 0) + 1);
  }
  return [...notes].sort((left, right) => right[1] - left[1]).slice(0, 4).map(([note, count]) => `${count}x ${note}`).join(" ; ");
}

//what an observation last reported
export type WatchedJob = { state?: string | null; progress?: number | null; message?: string | null; error?: string | null; log?: string | null };
export const watchedJob = (job: WatchedJob | undefined) => job ? [job.state, job.progress, job.message, job.error, job.log?.slice(-80)].map(value => value ?? "").join("|") : "-";

//change mark, last change, stall count
export type AutoWatchEntry = { mark: string; since: number; stalls: number };
export type AutoWatch = { at: number; entries: Record<string, AutoWatchEntry> };
//reload or set aside stalled work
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

//one look at the queue
export function autoWatchTick(saved: AutoWatch | null, subjects: { id: string; mark: string }[], keep: string[], now: number,
  paused = false, fitting: string[] = []): { watch: AutoWatch; action: AutoWatchAction | null } {
  const slept = !saved || now - saved.at > AUTO_WATCH_GAP_MS || now < saved.at;
  const kept = new Set([...keep, ...subjects.map(subject => subject.id)]);
  const entries: Record<string, AutoWatchEntry> = {};
  for (const [id, entry] of Object.entries(saved?.entries ?? {})) {
    //sleep and paused time is skipped
    if (kept.has(id)) entries[id] = slept || paused || !subjects.some(subject => subject.id === id) ? { ...entry, since: now } : entry;
  }
  //let progressing fits finish before reloading
  const busy = fitting.some(id => {
    const entry = entries[id];
    return !entry || now - entry.since < AUTO_STALL_MS || !subjects.some(subject => subject.id === id && subject.mark === entry.mark);
  });
  let action: AutoWatchAction | null = null;
  //judge observations before the whole queue
  for (const subject of [...subjects].sort((a, b) => Number(a.id === WHOLE_QUEUE) - Number(b.id === WHOLE_QUEUE))) {
    const entry = entries[subject.id];
    if (!entry || entry.mark !== subject.mark) {
      //queue resets count, observations keep theirs
      entries[subject.id] = { mark: subject.mark, since: now, stalls: subject.id === WHOLE_QUEUE ? 0 : entry?.stalls ?? 0 };
      continue;
    }
    const whole = subject.id === WHOLE_QUEUE, waited = now - entry.since;
    const allowed = whole ? AUTO_STALL_MS * Math.min(4, 2 ** entry.stalls) : AUTO_STALL_MS;
    if (action || paused || busy || waited < allowed) continue;
    const stalls = entry.stalls + 1;
    entries[subject.id] = { ...entry, since: now, stalls };
    action = { kind: whole || stalls === 1 ? "reload" : "set-aside", id: subject.id, stalls, waited };
  }
  //any action gives others fresh start
  if (action) for (const id of Object.keys(entries)) entries[id] = { ...entries[id], since: now };
  return { watch: { at: now, entries }, action };
}
