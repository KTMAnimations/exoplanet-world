"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";

// Progress observes the existing task; opening or closing it never owns compute.
export type KeepRunningActivity = { id?: string; title: string; message: string; percent: number | null; runtime?: "browser" | "helper" };
type PictureInPicture = { requestWindow(options?: { width?: number; height?: number }): Promise<Window> };

const activities = new Map<symbol, KeepRunningActivity>();
const listeners = new Set<() => void>();
let progressWindow: Window | null = null;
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
body{margin:0;padding:14px 16px;background:var(--surface);color:var(--text);font:13px/1.4 system-ui,-apple-system,sans-serif}
strong{display:block;margin:0 0 4px;font-size:15px}section+section{margin-top:16px}strong,p{overflow-wrap:anywhere}
p{margin:0 0 8px}.track{height:6px;border-radius:3px;background:var(--track);overflow:hidden}
.track i{display:block;height:100%;background:var(--fill)}.indeterminate i{width:35%;animation:scan 1.5s ease-in-out infinite alternate}
@keyframes scan{to{transform:translateX(185%)}}@media(prefers-reduced-motion:reduce){.indeterminate i{animation:none}}
.hint{margin:12px 0 0;color:var(--muted);font-size:12px}`;

function draw() {
  if (!progressWindow || progressWindow.closed) return;
  const page = progressWindow.document;
  // A task may also be displayed in its own page. Show it only once.
  const current = new Map<symbol | string, KeepRunningActivity>();
  for (const [key, activity] of activities) current.set(activity.id ?? key, activity);
  const rows = [...current.values()].map((activity, index) => {
    const row = page.createElement("section");
    const title = page.createElement("strong"); title.id = index ? `title-${index}` : "title"; title.textContent = activity.title;
    const percent = activity.percent !== null && Number.isFinite(activity.percent) ? Math.min(100, Math.max(0, activity.percent)) : null;
    const message = page.createElement("p"); message.id = index ? `message-${index}` : "message";
    message.textContent = activity.message + (percent === null ? "" : ` · ${Math.round(percent)}%`);
    const track = page.createElement("div"); track.className = `track${percent === null ? " indeterminate" : ""}`;
    track.setAttribute("role", "progressbar"); track.setAttribute("aria-label", activity.title);
    track.setAttribute("aria-valuetext", message.textContent);
    if (percent !== null) { track.setAttribute("aria-valuemin", "0"); track.setAttribute("aria-valuemax", "100"); track.setAttribute("aria-valuenow", String(Math.round(percent))); }
    const bar = page.createElement("i"); bar.id = index ? `bar-${index}` : "bar";
    if (percent !== null) bar.style.width = `${percent}%`;
    track.append(bar); row.append(title, message, track); return row;
  });
  const hint = page.createElement("p"); hint.id = "hint"; hint.className = "hint";
  hint.textContent = rows.length ? [...current.values()].some(activity => activity.runtime !== "helper") ? "Keep the main tab open." : "Local helper" : "No active tasks.";
  page.body.replaceChildren(...rows, hint);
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
    const height = Math.min(500, Math.max(150, activities.size * 100 + 50));
    const opened = picture ? await picture.requestWindow({ width: 340, height })
      : window.open("", "", `popup,width=340,height=${height}`);
    if (!opened) throw new Error("Allow popups for this site, then retry.");
    if (automatic && !activities.size) { opened.close(); return; }
    const page = opened.document;
    page.title = "Exoplanet World progress";
    const style = page.createElement("style");
    style.textContent = STYLE;
    page.head.append(style);
    // Regular popups do not automatically close with their opener like PiP.
    const leaving = () => opened.close();
    window.addEventListener("pagehide", leaving, { once: true });
    opened.addEventListener("pagehide", () => {
      window.removeEventListener("pagehide", leaving);
      if (progressWindow !== opened) return;
      progressWindow = null;
      // Closing PiP opts out for the activities already running. A new Local
      // operation can open it again; progress ticks cannot reopen this one.
      for (const key of activities.keys()) dismissed.add(key);
      changed();
    });
    progressWindow = opened;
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
  const title = activity?.title, message = activity?.message, percent = activity?.percent, runtime = activity?.runtime, activityId = activity?.id;
  useEffect(() => {
    const id = key.current;
    if (title === undefined || message === undefined || percent === undefined) {
      activities.delete(id); attempted.delete(id); dismissed.delete(id);
    } else activities.set(id, { id: activityId, title, message, percent, runtime });
    changed();
    autoOpenProgressWindow();
  }, [title, message, percent, runtime, activityId]);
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
