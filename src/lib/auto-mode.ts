"use client";

import { reportClientProblem } from "@/lib/client-log";
import { useCallback, useMemo, useSyncExternalStore } from "react";
import { addAutoImport, appendAutoNote, autoImportKey, autoReviewStop, autoStopPaused, parseAutoImports, parseAutoQueue, removeAutoImport, updateAutoItem, type AutoImport, type AutoImportProvider, type AutoQueueItem } from "./auto-queue";

// Kept in this browser: whether the admin token was entered here, whether auto mode is on, and each account's queue.
// The token gates features still being tried out. It is not a security boundary: auto mode does nothing an
// account cannot already do by hand.
const UNLOCKED = "exoplanet-world:admin-unlocked";
const ENABLED = "exoplanet-world:auto-mode";
const queueKey = (userId: string) => `exoplanet-world:auto-queue:2:${userId}`;

const listeners = new Set<() => void>();
function subscribe(listener: () => void) {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => { listeners.delete(listener); window.removeEventListener("storage", listener); };
}
function read(key: string) {
  try { return window.localStorage.getItem(key); } catch { return null; }
}
function write(key: string, value: string | null) {
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
  } catch { /* Without storage the setting lasts until the page closes its listeners; nothing else depends on it. */ }
  for (const listener of [...listeners]) listener();
}

export function useAutoMode() {
  const unlocked = useSyncExternalStore(subscribe, () => read(UNLOCKED) === "1", () => false);
  const on = useSyncExternalStore(subscribe, () => read(ENABLED) === "1", () => false);
  const setEnabled = useCallback((value: boolean) => write(ENABLED, value ? "1" : null), []);
  const setUnlocked = useCallback((value: boolean) => {
    write(UNLOCKED, value ? "1" : null);
    if (!value) write(ENABLED, null);
  }, []);
  return { unlocked, enabled: unlocked && on, setEnabled, setUnlocked };
}

export function useAutoQueue(userId: string | undefined) {
  const text = useSyncExternalStore(subscribe, () => userId ? read(queueKey(userId)) : null, () => null);
  const items = useMemo(() => parseAutoQueue(text), [text]);
  /** Applies a change to the saved queue, so two changes in one tick both land. */
  const change = useCallback((update: (items: AutoQueueItem[]) => AutoQueueItem[]) => {
    if (!userId) return;
    const current = parseAutoQueue(read(queueKey(userId)));
    const next = update(current);
    if (next !== current) write(queueKey(userId), next.length ? JSON.stringify(next) : null);
  }, [userId]);
  return { items, change };
}

/** Archive datasets picked for the queue and not yet imported. */
const importsKey = (userId: string) => `exoplanet-world:auto-imports:${userId}`;
export function useAutoImports(userId: string | undefined) {
  const text = useSyncExternalStore(subscribe, () => userId ? read(importsKey(userId)) : null, () => null);
  const items = useMemo(() => parseAutoImports(text), [text]);
  const change = useCallback((update: (items: AutoImport[]) => AutoImport[]) => {
    if (!userId) return;
    const current = parseAutoImports(read(importsKey(userId)));
    const next = update(current);
    if (next !== current) write(importsKey(userId), next.length ? JSON.stringify(next) : null);
  }, [userId]);
  return { items, change };
}

// Observations the queue imported in this tab, by archive dataset, so the archive lists can link to them.
const importedRuns = new Map<string, string>();
let importedVersion = 0;
export function noteAutoImported(userId: string, key: string, jobId: string) {
  importedRuns.set(`${userId}:${key}`, jobId);
  importedVersion += 1;
  for (const listener of [...stageListeners]) listener();
}

/** What the archive lists need from the queue: whether a dataset is picked, and how to pick or drop it. */
export type AutoPicks = {
  find(provider: AutoImportProvider, runId: string): AutoImport | undefined;
  /** The observation the queue made from this dataset, once it is imported. */
  job(provider: AutoImportProvider, runId: string): string | undefined;
  /** Whether any of these observations is in the queue, waiting to run or running. */
  queued(ids: string[]): boolean;
  add(provider: AutoImportProvider, run: { runId: string; name: string; query?: unknown; night?: string; frames?: number }): void;
  remove(provider: AutoImportProvider, runId: string): void;
};
export function useAutoPicks(userId: string | undefined): AutoPicks {
  const { items, change } = useAutoImports(userId);
  const queue = useAutoQueue(userId).items;
  const version = useSyncExternalStore(subscribeStage, () => importedVersion, () => 0);
  return useMemo(() => ({
    queued: ids => queue.some(item => (item.state === "waiting" || item.state === "working") && ids.includes(item.id)),
    find: (provider, runId) => items.find(item => item.key === autoImportKey(provider, runId)),
    job: (provider, runId) => version >= 0 && userId ? importedRuns.get(`${userId}:${autoImportKey(provider, runId)}`) : undefined,
    add: (provider, run) => change(list => addAutoImport(list, { provider, ...run })),
    remove: (provider, runId) => change(list => removeAutoImport(list, autoImportKey(provider, runId))),
  }), [items, queue, change, version, userId]);
}

/** The id this browser's local runs are registered under, once it has made one. */
export function useBrowserDevice(userId: string | undefined) {
  return useSyncExternalStore(subscribe, () => userId ? read(`exoplanet-browser-device:${userId}`) : null, () => null);
}

/** Hands an observation back to the person. It stays marked so auto mode does not take it again. */
export function releaseAutoItem(userId: string, id: string) {
  const current = parseAutoQueue(read(queueKey(userId)));
  const next = updateAutoItem(current, id, { state: "review", note: "Left for you to review." });
  if (next !== current) write(queueKey(userId), JSON.stringify(next));
}

/** What the queue is doing now, published by the tab that runs it. Not saved: it describes live work.
 *  `reviewing` means auto mode is taking the review steps for `id`. `headless` means the queue is taking them
 *  out of sight, on a hidden copy of the review; otherwise the observation's own page takes them, in view.
 *  `elsewhere` means another tab holds the queue. */
export type AutoStage = { userId: string; id: string | null; message: string; percent: number | null; reviewing: boolean; headless: boolean; elsewhere: boolean };
let stage: AutoStage | null = null;
const stageListeners = new Set<() => void>();
export function setAutoStage(next: AutoStage | null) {
  if (stage === next || stage && next && (Object.keys(next) as (keyof AutoStage)[]).every(key => stage![key] === next[key])) return;
  stage = next;
  for (const listener of [...stageListeners]) listener();
}
const subscribeStage = (listener: () => void) => { stageListeners.add(listener); return () => { stageListeners.delete(listener); }; };
export function useAutoStage() {
  return useSyncExternalStore(subscribeStage, () => stage, () => null);
}

// The observation whose review page is on screen in this tab. Auto mode takes that review's steps on the page
// itself, where they can be watched, and only one copy of a review may take steps at a time.
let host: string | null = null;
export function setAutoHost(id: string | null) {
  if (host === id) return;
  host = id;
  for (const listener of [...stageListeners]) listener();
}
export function useAutoHost() {
  return useSyncExternalStore(subscribeStage, () => host, () => null);
}

// True while a deployment is letting running work finish. The job list reports it, and the queue starts nothing new until it clears.
let updating = false;
export function setSiteUpdating(value: boolean) {
  if (updating === value) return;
  updating = value;
  for (const listener of [...stageListeners]) listener();
}
export function useSiteUpdating() {
  return useSyncExternalStore(subscribeStage, () => updating, () => false);
}

// What the review being driven last reported, for the queue's progress line.
let reviewMessage: { id: string; message: string } | null = null;
export function useAutoReviewMessage(id: string | undefined) {
  const current = useSyncExternalStore(subscribeStage, () => reviewMessage, () => null);
  return current && current.id === id ? current.message : null;
}
/** Records what a driven review reports: its current step, a choice it made, or that it needs a person. */
export function reportAutoReview(userId: string, id: string, status: { state: "working" | "blocked"; message: string; note?: string; bad?: string }) {
  const current = parseAutoQueue(read(queueKey(userId)));
  const item = current.find(entry => entry.id === id);
  // A report may arrive in the render before the queue marks the observation as the one it is working on.
  if (!item || item.state !== "working" && item.state !== "waiting") return;
  let next = current;
  if (status.state === "blocked") {
    // The review stays on screen for a moment after a stop sends the entry round again; its repeat is not a second stop.
    if (autoStopPaused(item)) return;
    const stop = autoReviewStop(status, item);
    next = updateAutoItem(current, id, stop);
    // Every stop is written to the service log with its reason, so one seen in a single browser can be diagnosed.
    reportClientProblem({ kind: "auto-stop", jobId: id, message: status.message.slice(0, 300), detail: `${stop.state}${stop.bad ? `: ${stop.bad}` : ""}` });
  }
  else {
    if (reviewMessage?.id !== id || reviewMessage.message !== status.message) {
      reviewMessage = { id, message: status.message };
      for (const listener of [...stageListeners]) listener();
    }
    if (status.note) next = updateAutoItem(current, id, { note: appendAutoNote(item.note, status.note) });
  }
  if (next !== current) write(queueKey(userId), JSON.stringify(next));
}
