"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";

// Progress observes the existing task; opening or closing it never owns compute.
export type KeepRunningActivity = { id?: string; title: string; message: string; percent: number | null; showPercent?: boolean; runtime?: "browser" | "helper" };
type PictureInPicture = { requestWindow(options?: { width?: number; height?: number; preferInitialWindowPlacement?: boolean }): Promise<Window> };
type ProgressRow = { row: HTMLElement; title: HTMLElement; message: HTMLElement; track: HTMLElement; bar: HTMLElement };
type ProgressView = { tasks: HTMLElement; hint: HTMLElement; rows: Map<string, ProgressRow> };
type ProgressMessage = { type: "hello" | "host" | "gone" | "focus"; tab: string }
  | { type: "tasks"; tab: string; tasks: [string, KeepRunningActivity][] }
  | { type: "closed"; tab: string; dismissed: boolean };

const activities = new Map<symbol, KeepRunningActivity>();
const names = new Map<symbol, string>();
const listeners = new Set<() => void>();
let progressWindow: Window | null = null;
let progressView: ProgressView | null = null;
let opening: Promise<void> | null = null;
let leaving = false;
// An idle window closes itself after this delay; that is not the user opting out.
const IDLE_CLOSE_MS = 3000;
const HIDDEN_IDLE_CLOSE_MS = 90_000;
let idleClose: ReturnType<typeof setTimeout> | null = null;
let autoClosed: Window | null = null;
const attempted = new Set<symbol>();
const dismissed = new Set<symbol>();
// Browsers show one PiP window at a time and close it when another tab opens
// one. Tabs therefore share their tasks so a single window shows them all.
const tab = Math.random().toString(36).slice(2);
const others = new Map<string, Map<string, KeepRunningActivity>>();
let host: string | null = null;
let answered: (() => void) | null = null;
let named = 0;
let channel: BroadcastChannel | null | undefined;
let ready = Promise.resolve();

function pictureInPicture() {
  return typeof window === "undefined" ? undefined
    : (window as Window & { documentPictureInPicture?: PictureInPicture }).documentPictureInPicture;
}

// Document PiP floats a real window on desktop Chrome/Edge. Where it is absent,
// window.open still makes a separate window on a desktop browser (Safari,
// Firefox) but a disruptive new tab on phones, which cannot float anything. Only
// offer "Pop out" where it actually floats; on phones the on-page progress stays.
function canPopOut() {
  if (typeof window === "undefined") return false;
  if (pictureInPicture()) return true;
  return !window.matchMedia?.("(pointer: coarse) and (hover: none)")?.matches;
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

// Whether the browser could change between a touch phone and a desktop pointer
// is effectively static, but subscribing keeps canPopOut correct if it does.
function subscribeFloatable(listener: () => void) {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return () => {};
  const media = window.matchMedia("(pointer: coarse) and (hover: none)");
  media.addEventListener?.("change", listener);
  return () => media.removeEventListener?.("change", listener);
}

function changed() {
  draw();
  for (const listener of listeners) listener();
}

function updated() {
  post({ type: "tasks", tab, tasks: [...localActivities()] });
  changed();
}

function forget(key: symbol) {
  activities.delete(key); names.delete(key); attempted.delete(key); dismissed.delete(key);
}

function hosting() {
  return Boolean(progressWindow && !progressWindow.closed);
}

function connect() {
  if (channel !== undefined) return channel;
  if (typeof window === "undefined" || typeof BroadcastChannel === "undefined") return channel = null;
  channel = new BroadcastChannel("exoplanet-world-progress");
  channel.onmessage = ({ data }: MessageEvent<ProgressMessage>) => receive(data);
  window.addEventListener("pagehide", () => { leaving = true; post({ type: "gone", tab }); });
  window.addEventListener("pageshow", event => {
    leaving = false;
    if (event.persisted) { post({ type: "hello", tab }); updated(); }
  });
  post({ type: "hello", tab });
  // Let a tab already showing the window answer before opening one here.
  ready = new Promise(resolve => setTimeout(resolve, 100));
  return channel;
}
if (typeof window !== "undefined") connect();

function post(message: ProgressMessage) {
  connect()?.postMessage(message);
}

function receive(message: ProgressMessage) {
  if (message.type === "hello") {
    if (hosting()) post({ type: "host", tab });
    post({ type: "tasks", tab, tasks: [...localActivities()] });
    return;
  }
  if (message.type === "focus") {
    if (hosting()) { progressWindow!.focus(); post({ type: "host", tab }); }
    return;
  }
  if (message.type === "tasks") {
    if (message.tasks.length) others.set(message.tab, new Map(message.tasks)); else others.delete(message.tab);
  } else if (message.type === "host") { host = message.tab; answered?.(); }
  else {
    if (message.type === "gone") others.delete(message.tab);
    if (host === message.tab) host = null;
    // Closing the shared window opts out every tab's running tasks.
    if (message.type === "closed" && message.dismissed) for (const key of activities.keys()) dismissed.add(key);
  }
  changed();
}

const MAX_HEIGHT = 340;
const STYLE = `:root{color-scheme:light;--text:#16181d;--muted:#5b6170;--track:#e3e6ec;--fill:#49a675;--surface:#ffffff}
:root[data-theme=dark]{color-scheme:dark;--text:#eef0f4;--muted:#a3a9b6;--track:#2c313b;--fill:#6cbb91;--surface:#15181e}
body{box-sizing:border-box;height:100vh;margin:0;padding:12px 14px;background:var(--surface);color:var(--text);font:13px/1.4 system-ui,-apple-system,sans-serif;display:flex;flex-direction:column}
#tasks{flex:1;min-height:0;overflow-y:auto;scrollbar-gutter:stable}
strong{display:block;margin:0 0 4px;font-size:15px}section+section{margin-top:14px}strong,p{overflow-wrap:anywhere}
p{margin:0 0 8px;white-space:pre-line}.track{height:6px;border-radius:3px;background:var(--track);overflow:hidden}
.track i{display:block;height:100%;background:var(--fill)}.indeterminate i{width:35%;animation:scan 1.5s ease-in-out infinite alternate}
@keyframes scan{to{transform:translateX(185%)}}@media(prefers-reduced-motion:reduce){.indeterminate i{animation:none}}
.hint{flex:none;margin:10px 0 0;color:var(--muted);font-size:12px}`;

function localActivities() {
  const local = new Map<string, KeepRunningActivity>();
  for (const [key, activity] of activities) {
    let name = activity.id ?? names.get(key);
    if (!name) names.set(key, name = `${tab}:${++named}`);
    local.set(name, activity);
  }
  return local;
}

function currentActivities() {
  // A task may also be displayed in its own page or another tab. Show it once.
  const current = localActivities(), tabs = new Set<string>();
  if ([...current.values()].some(activity => activity.runtime !== "helper")) tabs.add(tab);
  for (const [other, tasks] of others) for (const [key, activity] of tasks) {
    if (!current.has(key)) current.set(key, activity);
    if (activity.runtime !== "helper") tabs.add(other);
  }
  return { current, tabs: tabs.size };
}

function draw() {
  if (!progressWindow || progressWindow.closed || !progressView) return;
  const page = progressWindow.document;
  const view = progressView;
  const { current, tabs } = currentActivities();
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
    const moved = before !== row;
    if (moved) view.tasks.insertBefore(row, before ?? null);
    title.id = index ? `title-${index}` : "title";
    if (title.textContent !== activity.title) title.textContent = activity.title;
    const percent = activity.percent !== null && Number.isFinite(activity.percent) ? Math.min(100, Math.max(0, activity.percent)) : null;
    message.id = index ? `message-${index}` : "message";
    const text = activity.message + (percent === null || activity.showPercent === false ? "" : ` · ${Math.round(percent)}%`);
    if (message.textContent !== text) message.textContent = text;
    const className = `track${percent === null ? " indeterminate" : ""}`;
    const restyled = track.className !== className;
    if (restyled) track.className = className;
    // A moving bar restarts whenever its row is added or moved. Start each one at the point a shared
    // clock has reached in the 3-second sweep, so every moving bar in the window travels together.
    if (percent === null && (moved || restyled)) bar.style.animationDelay = `-${Date.now() % 3000}ms`;
    else if (percent !== null && bar.style.animationDelay) bar.style.animationDelay = "";
    track.setAttribute("aria-label", activity.title); track.setAttribute("aria-valuetext", text);
    if (percent !== null) { track.setAttribute("aria-valuemin", "0"); track.setAttribute("aria-valuemax", "100"); track.setAttribute("aria-valuenow", String(Math.round(percent))); }
    else for (const attribute of ["aria-valuemin", "aria-valuemax", "aria-valuenow"]) track.removeAttribute(attribute);
    bar.id = index ? `bar-${index}` : "bar";
    const width = percent === null ? "" : `${percent}%`;
    if (bar.style.width !== width) bar.style.width = width;
    index++;
  }
  const hint = !current.size ? "No active tasks." : tabs > 1 ? "Keep each task's tab open." : tabs ? "Keep the main tab open." : "Local helper";
  if (view.hint.textContent !== hint) view.hint.textContent = hint;
  fit();
  closeWhenIdle(!current.size);
}

// A short grace period keeps the window through the gap between consecutive
// tasks, such as saving an observation and then starting its reduction.
function closeWhenIdle(idle: boolean) {
  if (!idle) {
    if (idleClose) { clearTimeout(idleClose); idleClose = null; }
    return;
  }
  if (idleClose) return;
  idleClose = setTimeout(() => {
    idleClose = null;
    if (!hosting() || currentActivities().current.size) return;
    autoClosed = progressWindow;
    progressWindow!.close();
  // A tab in the background gets its timers slowed, so the gap between two automatic steps can outlast
  // the short grace. Closing then would let the browser slow the tab further and stall the next step.
  }, typeof document !== "undefined" && document.hidden ? HIDDEN_IDLE_CLOSE_MS : IDLE_CLOSE_MS);
}

// Resizing needs user activation in this tab or the window, so a task from
// another tab scrolls until the next click here. Never shrink a user's resize.
function fit() {
  const opened = progressWindow, tasks = progressView?.tasks;
  if (!opened || opened.closed || !tasks || !(navigator.userActivation?.isActive || opened.navigator?.userActivation?.isActive)) return;
  const extra = Math.min(tasks.scrollHeight - tasks.clientHeight, MAX_HEIGHT - opened.innerHeight);
  if (extra > 1) try { opened.resizeBy(0, extra); } catch {}
}

function requestProgressWindow(automatic: boolean): Promise<void> {
  const picture = pictureInPicture();
  if (typeof window === "undefined") return Promise.resolve();
  if (hosting()) {
    if (!automatic) progressWindow!.focus();
    return Promise.resolve();
  }
  // Opening here would close the window another tab shows. A tab that closed
  // without notice cannot answer, so the button then opens it here instead.
  if (host) {
    if (automatic) return Promise.resolve();
    return new Promise<boolean>(resolve => {
      const timer = setTimeout(() => resolve(false), 300);
      answered = () => { clearTimeout(timer); resolve(true); };
      post({ type: "focus", tab });
    }).then(alive => {
      answered = null;
      if (!alive) { host = null; return requestProgressWindow(false); }
    });
  }
  if (opening) return opening;
  const request = (async () => {
    // Start at the current tasks' height; fit() grows it when a click allows.
    const height = Math.min(MAX_HEIGHT, 56 + currentActivities().current.size * 74);
    const opened = picture ? await picture.requestWindow({ width: 300, height, preferInitialWindowPlacement: true })
      : window.open("", "", `popup,width=300,height=${height}`);
    if (!opened) throw new Error("Allow popups for this site, then retry.");
    if (automatic && !activities.size) { opened.close(); return; }
    const page = opened.document;
    page.title = "Exoplanet World progress";
    // The window's own color-scheme query can disagree with the system; the opener's follows it.
    const scheme = window.matchMedia?.("(prefers-color-scheme: dark)");
    const theme = () => page.documentElement.setAttribute("data-theme", scheme?.matches ? "dark" : "light");
    theme(); scheme?.addEventListener("change", theme);
    const style = page.createElement("style");
    style.textContent = STYLE;
    page.head.append(style);
    const tasks = page.createElement("main"); tasks.id = "tasks"; tasks.tabIndex = 0; tasks.setAttribute("aria-label", "Active tasks");
    const hint = page.createElement("p"); hint.id = "hint"; hint.className = "hint";
    page.body.replaceChildren(tasks, hint);
    page.addEventListener("pointerdown", fit);
    // Regular popups do not automatically close with their opener like PiP.
    const close = () => opened.close();
    window.addEventListener("pagehide", close, { once: true });
    opened.addEventListener("pagehide", () => {
      window.removeEventListener("pagehide", close);
      scheme?.removeEventListener("change", theme);
      if (progressWindow !== opened) return;
      progressWindow = null;
      progressView = null;
      if (idleClose) { clearTimeout(idleClose); idleClose = null; }
      const automatic = autoClosed === opened;
      if (automatic) autoClosed = null;
      // Closing PiP opts out for the activities already running. A new Local
      // operation can open it again; progress ticks cannot reopen this one.
      // An idle window that closed itself opts nothing out.
      const optOut = !leaving && !automatic;
      if (optOut) for (const key of activities.keys()) dismissed.add(key);
      post({ type: "closed", tab, dismissed: optOut });
      changed();
    });
    progressWindow = opened;
    progressView = { tasks, hint, rows: new Map() };
    host = null;
    post({ type: "host", tab });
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
  if (typeof navigator === "undefined" || !pictureInPicture()) return;
  void ready.then(() => {
    if (!navigator.userActivation?.isActive || hosting() || host || opening) return;
    const eligible = [...activities.keys()].some(key => !attempted.has(key) && !dismissed.has(key));
    if (!eligible) return;
    for (const key of activities.keys()) attempted.add(key);
    // Browsers can still deny the request. Local computation continues normally
    // and the explicit button remains available for a later user gesture.
    return requestProgressWindow(true);
  }).catch(() => {});
}

/** Shows a browser computation in the progress window while it is open. */
export function useKeepRunning(activity: KeepRunningActivity | null) {
  const key = useRef(Symbol("activity"));
  const supported = useSyncExternalStore(subscribe, () => typeof window !== "undefined", () => false);
  const open = useSyncExternalStore(subscribe, () => hosting() || Boolean(host), () => false);
  const title = activity?.title, message = activity?.message, percent = activity?.percent, showPercent = activity?.showPercent, runtime = activity?.runtime, activityId = activity?.id;
  useEffect(() => {
    const id = key.current;
    if (title === undefined || message === undefined || percent === undefined) forget(id);
    else activities.set(id, { id: activityId, title, message, percent, showPercent, runtime });
    updated();
    autoOpenProgressWindow();
  }, [title, message, percent, showPercent, runtime, activityId]);
  useEffect(() => {
    const id = key.current;
    return () => { forget(id); updated(); };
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
    for (const [id, key] of keys.current) if (!ids.has(id)) { forget(key); keys.current.delete(id); }
    for (const record of records) {
      const key = keys.current.get(record.id) ?? Symbol(record.id);
      keys.current.set(record.id, key); activities.set(key, record);
    }
    updated(); autoOpenProgressWindow();
  }, [snapshot]);
  useEffect(() => {
    const registered = keys.current;
    return () => { for (const key of registered.values()) forget(key); registered.clear(); updated(); };
  }, []);
}

export function ProgressWindowButton() {
  const open = useSyncExternalStore(subscribe, () => hosting() || Boolean(host), () => false);
  // Server and first client render agree on false, then the real capability.
  const available = useSyncExternalStore(subscribeFloatable, canPopOut, () => false);
  const [error, setError] = useState("");
  if (!available) return null;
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
