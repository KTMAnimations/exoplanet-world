"use client";

import { useEffect, useRef, useSyncExternalStore } from "react";

// A hidden tab also loses CPU priority. Like a video's mini player, a Document
// Picture-in-Picture window is visible, so while it is open the browser keeps
// this tab's computation at full priority. The window only shows progress;
// closing it never stops the run.
export type KeepRunningActivity = { title: string; message: string; percent: number | null };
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

const STYLE = `:root{color-scheme:light dark;--text:#16181d;--muted:#5b6170;--track:#e3e6ec;--fill:#2f6fde;--surface:#ffffff}
@media (prefers-color-scheme:dark){:root{--text:#eef0f4;--muted:#a3a9b6;--track:#2c313b;--fill:#6c9cf0;--surface:#15181e}}
body{margin:0;padding:14px 16px;background:var(--surface);color:var(--text);font:13px/1.4 system-ui,-apple-system,sans-serif}
small{color:var(--muted);letter-spacing:.06em;font-size:10px}strong{display:block;margin:2px 0 4px;font-size:15px}
p{margin:0 0 8px}.track{height:6px;border-radius:3px;background:var(--track);overflow:hidden}
.track i{display:block;height:100%;background:var(--fill);transition:width .3s}.hint{margin:10px 0 0;color:var(--muted);font-size:12px}`;

function draw() {
  if (!progressWindow || progressWindow.closed) return;
  const page = progressWindow.document;
  const current = [...activities.values()].at(-1);
  const text = (id: string, value: string) => { const node = page.getElementById(id); if (node) node.textContent = value; };
  text("title", current?.title ?? "Finished");
  text("message", current ? current.percent === null ? current.message : `${current.message} · ${Math.round(current.percent)}%`
    : "Return to the Exoplanet World tab to continue.");
  text("hint", current ? "Keep this window open to run at full speed in the background. Closing it does not stop the run." : "You can close this window.");
  const bar = page.getElementById("bar");
  if (bar) bar.style.width = `${current ? current.percent ?? 0 : 100}%`;
}

function requestProgressWindow(automatic: boolean): Promise<void> {
  const picture = pictureInPicture();
  if (!picture) return Promise.resolve();
  if (progressWindow && !progressWindow.closed) {
    if (!automatic) progressWindow.focus();
    return Promise.resolve();
  }
  if (opening) return opening;
  const request = (async () => {
    const opened = await picture.requestWindow({ width: 340, height: 170 });
    if (automatic && !activities.size) { opened.close(); return; }
    const page = opened.document;
    page.title = "Exoplanet World progress";
    const style = page.createElement("style");
    style.textContent = STYLE;
    page.head.append(style);
    const label = page.createElement("small"); label.textContent = "EXOPLANET WORLD";
    const title = page.createElement("strong"); title.id = "title";
    const message = page.createElement("p"); message.id = "message"; message.setAttribute("role", "status");
    const track = page.createElement("div"); track.className = "track";
    const bar = page.createElement("i"); bar.id = "bar"; track.append(bar);
    const hint = page.createElement("p"); hint.id = "hint"; hint.className = "hint";
    page.body.append(label, title, message, track, hint);
    opened.addEventListener("pagehide", () => {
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
  const supported = useSyncExternalStore(subscribe, () => Boolean(pictureInPicture()), () => false);
  const open = useSyncExternalStore(subscribe, () => Boolean(progressWindow), () => false);
  const title = activity?.title, message = activity?.message, percent = activity?.percent;
  useEffect(() => {
    const id = key.current;
    if (title === undefined || message === undefined || percent === undefined) {
      activities.delete(id); attempted.delete(id); dismissed.delete(id);
    } else activities.set(id, { title, message, percent });
    changed();
    autoOpenProgressWindow();
  }, [title, message, percent]);
  useEffect(() => {
    const id = key.current;
    return () => { activities.delete(id); attempted.delete(id); dismissed.delete(id); changed(); };
  }, []);
  return { supported, open };
}

/** Compact control for progress bars that already describe the activity. */
export function KeepRunningAction({ activity }: { activity: KeepRunningActivity }) {
  const { supported, open } = useKeepRunning(activity);
  if (!supported) return null;
  return open ? <span className="keep-running-action">Running at full speed in the background</span>
    : <button type="button" className="text-button keep-running-action" title="Hidden tabs run slower. The progress window keeps this running at full speed while you use other tabs or apps."
      onClick={() => void openProgressWindow().catch(() => {})}>Keep running in background</button>;
}

export function KeepRunningNote({ activity }: { activity: KeepRunningActivity }) {
  const { supported, open } = useKeepRunning(activity);
  if (!supported) return <small className="single-task__note">Keep this tab visible and your computer awake.</small>;
  return <small className="single-task__note">{open
    ? "Running at full speed while the progress window is open. Keep your computer awake."
    : <>Keep your computer awake. Hidden tabs run slower: to use other tabs or apps, <button type="button" className="text-button"
      onClick={() => void openProgressWindow().catch(() => {})}>open a progress window</button>.</>}</small>;
}
