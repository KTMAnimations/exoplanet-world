"use client";

import { useCallback, useMemo, useSyncExternalStore } from "react";
import { parseAutoQueue, updateAutoItem, type AutoQueueItem } from "./auto-queue";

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

/** Hands an observation back to the person. It stays marked so auto mode does not take it again. */
export function releaseAutoItem(userId: string, id: string) {
  const current = parseAutoQueue(read(queueKey(userId)));
  const next = updateAutoItem(current, id, { state: "review", note: "Left for you to review." });
  if (next !== current) write(queueKey(userId), JSON.stringify(next));
}

/** What the queue is doing now, published by the tab that runs it. Not saved: it describes live work.
 *  `reviewing` means auto mode is taking the review steps for `id`, so its page must not offer them too.
 *  `elsewhere` means another tab holds the queue. */
export type AutoStage = { userId: string; id: string | null; message: string; percent: number | null; reviewing: boolean; elsewhere: boolean };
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
