"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { holdReloadForWindow } from "@/lib/reload-holds";

//progress watches tasks, never owns them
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
//idle close is not opting out
const IDLE_CLOSE_MS = 3000;
const HIDDEN_IDLE_CLOSE_MS = 90_000;
let idleClose: ReturnType<typeof setTimeout> | null = null;
let autoClosed: Window | null = null;
const attempted = new Set<symbol>();
const dismissed = new Set<symbol>();
//tabs share tasks for one pip window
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

//offer pop out only where it floats
function canPopOut() {
  if (typeof window === "undefined") return false;
  if (pictureInPicture()) return true;
  return !window.matchMedia?.("(pointer: coarse) and (hover: none)")?.matches;
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

//subscribe in case pointer type changes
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
  //let a tab already showing window answer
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
    //closing shared window opts out all tasks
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
.track i{display:block;height:100%;background:var(--fill)}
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
  //show a task once across tabs
  const current = localActivities(), tabs = new Set<string>();
  if ([...current.values()].some(activity => activity.runtime !== "helper")) tabs.add(tab);
  for (const [other, tasks] of others) for (const [key, activity] of tasks) {
    if (!current.has(key)) current.set(key, activity);
    if (activity.runtime !== "helper") tabs.add(other);
  }
  return { current, tabs: tabs.size };
}

//visible queue or progress window
function keepAwake(view: Window) {
  if (!view.navigator?.wakeLock) return;
  let lock: WakeLockSentinel | undefined, pending = false, stopped = false;
  const acquire = async () => {
    if (stopped || pending || lock && !lock.released || view.document.visibilityState !== "visible") return;
    pending = true;
    try {
      lock = await view.navigator.wakeLock?.request("screen");
      if (stopped) await lock?.release();
    } catch { /*respect browser power policy*/ }
    finally { pending = false; }
  };
  const page = view.document;
  page.addEventListener("visibilitychange", acquire);
  void acquire();
  return () => {
    stopped = true;
    page.removeEventListener("visibilitychange", acquire);
    void lock?.release().catch(() => {});
  };
}

let releaseProgressLock: (() => void) | undefined;

function draw() {
  if (!progressWindow || progressWindow.closed || !progressView) return;
  const page = progressWindow.document;
  const view = progressView;
  const { current, tabs } = currentActivities();
  if (tabs) releaseProgressLock ??= keepAwake(progressWindow);
  else { releaseProgressLock?.(); releaseProgressLock = undefined; }
  for (const [key, nodes] of view.rows) if (!current.has(key)) {
    nodes.row.remove(); view.rows.delete(key);
  }
  let index = 0;
  const keys = [...view.rows.keys(), ...[...current.keys()].filter(key => !view.rows.has(key))];
  for (const key of keys) {
    const activity = current.get(key)!;
    let nodes = view.rows.get(key);
    if (!nodes) {
      const row = page.createElement("section"), title = page.createElement("strong"), message = page.createElement("p");
      const track = page.createElement("div"), bar = page.createElement("i");
      track.setAttribute("role", "progressbar"); track.append(bar); row.append(title, message, track);
      nodes = { row, title, message, track, bar }; view.rows.set(key, nodes);
    }
    const { row, title, message, track, bar } = nodes;
    //keep live rows in place
    const before = view.tasks.children[index];
    if (before !== row) view.tasks.insertBefore(row, before ?? null);
    title.id = index ? `title-${index}` : "title";
    if (title.textContent !== activity.title) title.textContent = activity.title;
    const percent = activity.percent !== null && Number.isFinite(activity.percent)
      && activity.percent >= 0 && activity.percent <= 100 ? activity.percent : null;
    message.id = index ? `message-${index}` : "message";
    const text = activity.message + (percent === null || activity.showPercent === false ? "" : ` · ${Math.floor(percent * 10) / 10}%`);
    if (message.textContent !== text) message.textContent = text;
    track.className = "track";
    track.hidden = percent === null;
    track.setAttribute("aria-label", activity.title); track.setAttribute("aria-valuetext", text);
    if (percent !== null) { track.setAttribute("aria-valuemin", "0"); track.setAttribute("aria-valuemax", "100"); track.setAttribute("aria-valuenow", String(Math.floor(percent * 10) / 10)); }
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

//short grace between consecutive tasks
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
  //hidden tabs get a longer idle grace
  }, typeof document !== "undefined" && document.hidden ? HIDDEN_IDLE_CLOSE_MS : IDLE_CLOSE_MS);
}

//resize needs a click so never shrink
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
  //opening here would close other window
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
    //start at current tasks height
    const { current } = currentActivities();
    //reserve room for queue and import
    const queue = current.has("auto-queue");
    const height = Math.min(MAX_HEIGHT, queue ? 92 + Math.max(2, current.size) * 80 : 56 + current.size * 74);
    const width = queue ? 340 : 300;
    const opened = picture ? await picture.requestWindow({ width, height, preferInitialWindowPlacement: true })
      : window.open("", "", `popup,width=${width},height=${height}`);
    if (!opened) throw new Error("Allow popups for this site, then retry.");
    if (automatic && !activities.size) { opened.close(); return; }
    const page = opened.document;
    page.title = "Exoplanet World progress";
    //opener color scheme follows the system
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
    //popups do not close with opener
    const close = () => opened.close();
    window.addEventListener("pagehide", close, { once: true });
    opened.addEventListener("pagehide", () => {
      window.removeEventListener("pagehide", close);
      scheme?.removeEventListener("change", theme);
      if (progressWindow !== opened) return;
      releaseProgressLock?.();
      releaseProgressLock = undefined;
      progressWindow = null;
      holdReloadForWindow("pop-out", false);
      progressView = null;
      if (idleClose) { clearTimeout(idleClose); idleClose = null; }
      const automatic = autoClosed === opened;
      if (automatic) autoClosed = null;
      //pip close opts out running activities only
      const optOut = !leaving && !automatic;
      if (optOut) for (const key of activities.keys()) dismissed.add(key);
      post({ type: "closed", tab, dismissed: optOut });
      changed();
    });
    progressWindow = opened;
    holdReloadForWindow("pop-out", true);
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
    //browser may deny request so button stays
    return requestProgressWindow(true);
  }).catch(() => {});
}

//shows browser computation in progress window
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

//register controller tasks for whole lifetime
export function useKeepRunningTasks(tasks: (KeepRunningActivity & { id: string })[]) {
  const active = tasks.some(task => task.runtime !== "helper");
  useEffect(() => active ? keepAwake(window) : undefined, [active]);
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

//opens or focuses the progress window
export function ProgressWindowButton() {
  //server and first render agree on false
  const available = useSyncExternalStore(subscribeFloatable, canPopOut, () => false);
  const [error, setError] = useState("");
  if (!available) return null;
  return <span className="keep-running-action"><button type="button" className="text-button" onClick={() => {
    setError(""); void openProgressWindow().catch(reason => setError(reason instanceof Error ? reason.message : "Could not open progress. Retry."));
  }}>Pop out</button>{error && <span role="alert" style={{ display: "block", whiteSpace: "normal" }}>{error}</span>}</span>;
}

export function KeepRunningTasks({ activities: tasks }: { activities: (KeepRunningActivity & { id: string })[] }) {
  useKeepRunningTasks(tasks);
  return tasks.length ? <ProgressWindowButton /> : null;
}

//compact control for progress bars
export function KeepRunningAction({ activity }: { activity: KeepRunningActivity | null }) {
  useKeepRunning(activity);
  return activity ? <ProgressWindowButton /> : null;
}

export function KeepRunningNote({ activity }: { activity: KeepRunningActivity }) {
  return <small className="single-task__note"><KeepRunningAction activity={activity} /></small>;
}
