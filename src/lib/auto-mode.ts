"use client";

import { reportClientProblem } from "@/lib/client-log";
import { useCallback, useMemo, useSyncExternalStore } from "react";
import { AUTO_LANES_LIMIT, addAutoImport, appendAutoNote, autoCapacity, autoImportKey, autoReviewStop, autoStopPaused, parseAutoImports, parseAutoQueue, removeAutoImport, updateAutoItem, type AutoCapacity, type AutoImport, type AutoImportProvider, type AutoQueueItem } from "./auto-queue";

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
 *  `lanes` are the observations being worked on. For each, `reviewing` means auto mode is taking its review's
 *  steps, and `headless` that it takes them out of sight, on a hidden copy of the review; otherwise the
 *  observation's own page takes them, in view. `elsewhere` means another tab holds the queue. */
export type AutoLaneStage = { id: string; message: string; percent: number | null; reviewing: boolean; headless: boolean };
/** The import step: the dataset the server is being asked for now, and why the last request was put off. */
export type AutoImportStage = { importing: { name: string; night?: string } | null; note: string | null };
export type AutoStage = { userId: string; elsewhere: boolean; lanes: AutoLaneStage[]; imports: AutoImportStage };
let stage: AutoStage | null = null;
let queueStage: Pick<AutoStage, "userId" | "elsewhere"> | null = null;
const laneStages = new Map<string, AutoLaneStage>();
let importStage: AutoImportStage = { importing: null, note: null };
const reviewMessages = new Map<string, string>();
const stageListeners = new Set<() => void>();
function publishStage() {
  stage = queueStage ? { ...queueStage, lanes: [...laneStages.values()], imports: importStage } : null;
  for (const listener of [...stageListeners]) listener();
}
export function setAutoImportStage(next: Partial<AutoImportStage>) {
  const merged = { ...importStage, ...next };
  if (merged.note === importStage.note && JSON.stringify(merged.importing) === JSON.stringify(importStage.importing)) return;
  importStage = merged;
  publishStage();
}
/** The queue itself: whose it is and whether this tab runs it. Null while auto mode is off. */
export function setAutoQueueStage(next: Pick<AutoStage, "userId" | "elsewhere"> | null) {
  if (queueStage === next || queueStage && next && queueStage.userId === next.userId && queueStage.elsewhere === next.elsewhere) return;
  queueStage = next;
  publishStage();
}
/** One observation being worked on; null once the queue has let go of it. */
export function setAutoLaneStage(id: string, next: AutoLaneStage | null) {
  const current = laneStages.get(id);
  if (!next) {
    reviewMessages.delete(id);
    if (!current) return;
    laneStages.delete(id);
  } else {
    if (current && (Object.keys(next) as (keyof AutoLaneStage)[]).every(key => current[key] === next[key])) return;
    laneStages.set(id, next);
  }
  publishStage();
}
const subscribeStage = (listener: () => void) => { stageListeners.add(listener); return () => { stageListeners.delete(listener); }; };
export function useAutoStage() {
  return useSyncExternalStore(subscribeStage, () => stage, () => null);
}
/** What the queue is doing with one observation, or null when it is not working on it in this tab. */
export function useAutoLane(id: string | undefined) {
  const current = useAutoStage();
  return id && current?.lanes.find(lane => lane.id === id) || null;
}

// How many observations this browser works on at once. A number saved under this key replaces the count
// taken from the computer's cores, for a test or a computer that should be left some room.
const LANES = "exoplanet-world:auto-lanes";
const SERIAL: AutoCapacity = { lanes: 1, memory: Infinity };
let capacity: { key: string; value: AutoCapacity } | null = null;
function readCapacity() {
  const chosen = read(LANES) ?? "";
  if (capacity?.key === chosen) return capacity.value;
  const measured = autoCapacity(navigator.hardwareConcurrency, (navigator as Navigator & { deviceMemory?: number }).deviceMemory);
  const lanes = /^[1-9]$/.test(chosen) ? Math.min(AUTO_LANES_LIMIT, Number(chosen)) : measured.lanes;
  capacity = { key: chosen, value: { ...measured, lanes } };
  return capacity.value;
}
export function useAutoCapacity(): AutoCapacity {
  return useSyncExternalStore(subscribe, readCapacity, () => SERIAL);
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

/** The release this page's code came from, and the one the server now runs, as its health check reports it. */
export const PAGE_BUILD = process.env.EXOPLANET_WORLD_BUILD ?? null;
let siteBuild: string | null = null;
export function setSiteBuild(value: string | null) {
  if (siteBuild === value) return;
  siteBuild = value;
  for (const listener of [...stageListeners]) listener();
}
/** True once the server runs a newer release than this page. */
export const siteOutdated = () => Boolean(PAGE_BUILD && siteBuild && siteBuild !== PAGE_BUILD);
export const currentSiteBuild = () => siteBuild;
// Set while auto mode waits to reload this page onto a newer release: the queue starts nothing new meanwhile, so
// the runs in hand can finish and the page can go between them.
let moving = false;
export function setAutoMoving(value: boolean) {
  if (moving === value) return;
  moving = value;
  for (const listener of [...stageListeners]) listener();
}
export function useAutoMoving() {
  return useSyncExternalStore(subscribeStage, () => moving, () => false);
}

/** What the review being driven for an observation last reported, for its row's progress line. */
export function useAutoReviewMessage(id: string | undefined) {
  return useSyncExternalStore(subscribeStage, () => id ? reviewMessages.get(id) ?? null : null, () => null);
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
    if (reviewMessages.get(id) !== status.message) {
      reviewMessages.set(id, status.message);
      for (const listener of [...stageListeners]) listener();
    }
    if (status.note) next = updateAutoItem(current, id, { note: appendAutoNote(item.note, status.note) });
  }
  if (next !== current) write(queueKey(userId), JSON.stringify(next));
}
