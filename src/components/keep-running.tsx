"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";

// Progress observes the existing task; opening or closing it never owns compute.
export type KeepRunningActivity = { id?: string; title: string; message: string; percent: number | null; showPercent?: boolean; runtime?: "browser" | "helper" };
type PictureInPicture = { requestWindow(options?: { width?: number; height?: number; preferInitialWindowPlacement?: boolean }): Promise<Window> };
type ProgressRow = { row: HTMLElement; title: HTMLElement; message: HTMLElement; track: HTMLElement; bar: HTMLElement };
type ProgressView = { tasks: HTMLElement; hint: HTMLElement; rows: Map<symbol | string, ProgressRow> };

const activities = new Map<symbol, KeepRunningActivity>();
const listeners = new Set<() => void>();
let progressWindow: Window | null = null;
let progressView: ProgressView | null = null;
let opening: Promise<void> | null = null;
const attempted = new Set<symbol>();
const dismissed = new Set<symbol>();

function pictureInPicture() {
  return typeof window === "undefined" ? undefined
    : (window as Window & { documentPictureInPicture?: PictureInPicture }).documentPictureInPicture;
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

function changed() {
  draw();
  for (const listener of listeners) listener();
}

const STYLE = `:root{color-scheme:light dark;--text:#16181d;--muted:#5b6170;--track:#e3e6ec;--fill:#49a675;--surface:#ffffff}
@media (prefers-color-scheme:dark){:root{--text:#eef0f4;--muted:#a3a9b6;--track:#2c313b;--fill:#6cbb91;--surface:#15181e}}
body{box-sizing:border-box;height:100vh;margin:0;padding:14px 16px;background:var(--surface);color:var(--text);font:13px/1.4 system-ui,-apple-system,sans-serif;display:flex;flex-direction:column}
#tasks{flex:1;min-height:0;overflow-y:auto;scrollbar-gutter:stable}
strong{display:block;margin:0 0 4px;font-size:15px}section+section{margin-top:16px}strong,p{overflow-wrap:anywhere}
p{margin:0 0 8px;white-space:pre-line}.track{height:6px;border-radius:3px;background:var(--track);overflow:hidden}
.track i{display:block;height:100%;background:var(--fill)}.indeterminate i{width:35%;animation:scan 1.5s ease-in-out infinite alternate}
@keyframes scan{to{transform:translateX(185%)}}@media(prefers-reduced-motion:reduce){.indeterminate i{animation:none}}
.hint{flex:none;margin:12px 0 0;color:var(--muted);font-size:12px}`;

function currentActivities() {
  const current = new Map<symbol | string, KeepRunningActivity>();
  for (const [key, activity] of activities) current.set(activity.id ?? key, activity);
  return current;
}

function draw() {
  if (!progressWindow || progressWindow.closed || !progressView) return;
  const page = progressWindow.document;
  const view = progressView;
  // A task may also be displayed in its own page. Show it only once.
  const current = currentActivities();
  for (const [key, nodes] of view.rows) if (!current.has(key)) {
    nodes.row.remove(); view.rows.delete(key);
  }
  let index = 0;
  for (const [key, activity] of current) {
    let nodes = view.rows.get(key);
    if (!nodes) {
      const row = page.createElement("section"), title = page.createElement("strong"), message = page.createElement("p");
      const track = page.createElement("div"), bar = page.createElement("i");
      track.setAttribute("role", "progressbar"); track.append(bar); row.append(title, message, track);
      nodes = { row, title, message, track, bar }; view.rows.set(key, nodes);
    }
    const { row, title, message, track, bar } = nodes;
    // Keep live nodes and animations intact when another task reports progress.
    const before = view.tasks.children[index];
    if (before !== row) view.tasks.insertBefore(row, before ?? null);
    title.id = index ? `title-${index}` : "title";
    if (title.textContent !== activity.title) title.textContent = activity.title;
    const percent = activity.percent !== null && Number.isFinite(activity.percent) ? Math.min(100, Math.max(0, activity.percent)) : null;
    message.id = index ? `message-${index}` : "message";
    const text = activity.message + (percent === null || activity.showPercent === false ? "" : ` · ${Math.round(percent)}%`);
    if (message.textContent !== text) message.textContent = text;
    const className = `track${percent === null ? " indeterminate" : ""}`;
    if (track.className !== className) track.className = className;
    track.setAttribute("aria-label", activity.title); track.setAttribute("aria-valuetext", text);
    if (percent !== null) { track.setAttribute("aria-valuemin", "0"); track.setAttribute("aria-valuemax", "100"); track.setAttribute("aria-valuenow", String(Math.round(percent))); }
    else for (const attribute of ["aria-valuemin", "aria-valuemax", "aria-valuenow"]) track.removeAttribute(attribute);
    bar.id = index ? `bar-${index}` : "bar";
    const width = percent === null ? "" : `${percent}%`;
    if (bar.style.width !== width) bar.style.width = width;
    index++;
  }
  const hint = current.size ? [...current.values()].some(activity => activity.runtime !== "helper") ? "Keep the main tab open." : "Local helper" : "No active tasks.";
  if (view.hint.textContent !== hint) view.hint.textContent = hint;
}

function requestProgressWindow(automatic: boolean): Promise<void> {
  const picture = pictureInPicture();
  if (typeof window === "undefined") return Promise.resolve();
  if (progressWindow && !progressWindow.closed) {
    if (!automatic) progressWindow.focus();
    return Promise.resolve();
  }
  if (opening) return opening;
  const request = (async () => {
    // A second task often arrives after opening. Leave room without requiring
    // a new user gesture to resize; larger queues scroll within the window.
    const height = Math.min(500, Math.max(260, currentActivities().size * 100 + 50));
    const opened = picture ? await picture.requestWindow({ width: 340, height, preferInitialWindowPlacement: true })
      : window.open("", "", `popup,width=340,height=${height}`);
    if (!opened) throw new Error("Allow popups for this site, then retry.");
    if (automatic && !activities.size) { opened.close(); return; }
    const page = opened.document;
    page.title = "Exoplanet World progress";
    const style = page.createElement("style");
    style.textContent = STYLE;
    page.head.append(style);
    const tasks = page.createElement("main"); tasks.id = "tasks"; tasks.tabIndex = 0; tasks.setAttribute("aria-label", "Active tasks");
    const hint = page.createElement("p"); hint.id = "hint"; hint.className = "hint";
    page.body.replaceChildren(tasks, hint);
    // Regular popups do not automatically close with their opener like PiP.
    const leaving = () => opened.close();
    window.addEventListener("pagehide", leaving, { once: true });
    opened.addEventListener("pagehide", () => {
      window.removeEventListener("pagehide", leaving);
      if (progressWindow !== opened) return;
      progressWindow = null;
      progressView = null;
      // Closing PiP opts out for the activities already running. A new Local
      // operation can open it again; progress ticks cannot reopen this one.
      for (const key of activities.keys()) dismissed.add(key);
      changed();
    });
    progressWindow = opened;
    progressView = { tasks, hint, rows: new Map() };
    changed();
  })();
  opening = request.finally(() => {
    opening = null;
    if (automatic) for (const key of activities.keys()) attempted.add(key);
  });
  return opening;
}

export function openProgressWindow(): Promise<void> {
  return requestProgressWindow(false);
}

function autoOpenProgressWindow() {
  if (typeof navigator === "undefined" || !navigator.userActivation?.isActive || !pictureInPicture()
    || progressWindow && !progressWindow.closed || opening) return;
  const eligible = [...activities.keys()].some(key => !attempted.has(key) && !dismissed.has(key));
  if (!eligible) return;
  for (const key of activities.keys()) attempted.add(key);
  // Browsers can still deny the request. Local computation continues normally
  // and the explicit button remains available for a later user gesture.
  void requestProgressWindow(true).catch(() => {});
}

/** Shows a browser computation in the progress window while it is open. */
export function useKeepRunning(activity: KeepRunningActivity | null) {
  const key = useRef(Symbol("activity"));
  const supported = useSyncExternalStore(subscribe, () => typeof window !== "undefined", () => false);
  const open = useSyncExternalStore(subscribe, () => Boolean(progressWindow), () => false);
  const title = activity?.title, message = activity?.message, percent = activity?.percent, showPercent = activity?.showPercent, runtime = activity?.runtime, activityId = activity?.id;
  useEffect(() => {
    const id = key.current;
    if (title === undefined || message === undefined || percent === undefined) {
      activities.delete(id); attempted.delete(id); dismissed.delete(id);
    } else activities.set(id, { id: activityId, title, message, percent, showPercent, runtime });
    changed();
    autoOpenProgressWindow();
  }, [title, message, percent, showPercent, runtime, activityId]);
  useEffect(() => {
    const id = key.current;
    return () => { activities.delete(id); attempted.delete(id); dismissed.delete(id); changed(); };
  }, []);
  return { supported, open };
}

/** Register a controller's tasks for its entire lifetime, including navigation. */
export function useKeepRunningTasks(tasks: (KeepRunningActivity & { id: string })[]) {
  const keys = useRef(new Map<string, symbol>());
  const snapshot = JSON.stringify(tasks);
  useEffect(() => {
    const records: (KeepRunningActivity & { id: string })[] = JSON.parse(snapshot);
    const ids = new Set(records.map(record => record.id));
    for (const [id, key] of keys.current) if (!ids.has(id)) {
      activities.delete(key); attempted.delete(key); dismissed.delete(key); keys.current.delete(id);
    }
    for (const record of records) {
      const key = keys.current.get(record.id) ?? Symbol(record.id);
      keys.current.set(record.id, key); activities.set(key, record);
    }
    changed(); autoOpenProgressWindow();
  }, [snapshot]);
  useEffect(() => {
    const registered = keys.current;
    return () => { for (const key of registered.values()) { activities.delete(key); attempted.delete(key); dismissed.delete(key); } registered.clear(); changed(); };
  }, []);
}

export function ProgressWindowButton() {
  const open = useSyncExternalStore(subscribe, () => Boolean(progressWindow && !progressWindow.closed), () => false);
  const [error, setError] = useState("");
  return <span className="keep-running-action"><button type="button" className="text-button" onClick={() => {
    setError(""); void openProgressWindow().catch(reason => setError(reason instanceof Error ? reason.message : "Could not open progress. Retry."));
  }}>{open ? "Show progress" : "Pop out"}</button>{error && <span role="alert" style={{ display: "block", whiteSpace: "normal" }}>{error}</span>}</span>;
}

export function KeepRunningTasks({ activities: tasks }: { activities: (KeepRunningActivity & { id: string })[] }) {
  useKeepRunningTasks(tasks);
  return tasks.length ? <ProgressWindowButton /> : null;
}

/** Compact control for progress bars that already describe the activity. */
export function KeepRunningAction({ activity }: { activity: KeepRunningActivity | null }) {
  useKeepRunning(activity);
  return activity ? <ProgressWindowButton /> : null;
}

export function KeepRunningNote({ activity }: { activity: KeepRunningActivity }) {
  return <small className="single-task__note"><KeepRunningAction activity={activity} /></small>;
}
