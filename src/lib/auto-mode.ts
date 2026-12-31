"use client";

import { reportClientProblem } from "@/lib/client-log";
import { correctedQueue, type NoirlabCorrections } from "./noirlab-corrections";
import { useCallback, useMemo, useSyncExternalStore } from "react";
import { AUTO_LANES_LIMIT, AUTO_MEMORY_STOP, NOIRLAB_RETRY_VERSION, addAutoImport, autoCapacity, autoImportKey, autoReviewStop, autoStopPaused, parseAutoImports, parseAutoQueue, removeAutoImport, updateAutoItem, type AutoCapacity, type AutoImport, type AutoImportProvider, type AutoQueueItem } from "./auto-queue";

//auto mode and queue stay in browser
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
  } catch { /*setting lasts until page closes without storage*/ }
  for (const listener of [...listeners]) listener();
}

//auto mode on until switched off
export function useAutoMode() {
  const enabled = useSyncExternalStore(subscribe, () => read(ENABLED) !== "0", () => false);
  const setEnabled = useCallback((value: boolean) => write(ENABLED, value ? "1" : "0"), []);
  return { enabled, setEnabled };
}

export function useAutoQueue(userId: string | undefined) {
  const text = useSyncExternalStore(subscribe, () => userId ? read(queueKey(userId)) : null, () => null);
  const items = useMemo(() => parseAutoQueue(text), [text]);
  //apply changes so same tick both land
  const change = useCallback((update: (items: AutoQueueItem[]) => AutoQueueItem[]) => {
    if (!userId) return;
    const current = parseAutoQueue(read(queueKey(userId)));
    const next = update(current);
    if (next !== current) write(queueKey(userId), next.length ? JSON.stringify(next) : null);
  }, [userId]);
  return { items, change };
}

//observations auto mode still plans to run
export function autoQueuedIds(userId: string): Set<string> {
  return new Set(parseAutoQueue(read(queueKey(userId))).filter(item => item.state === "waiting" || item.state === "working").map(item => item.id));
}

//archive datasets picked but not imported
const importsKey = (userId: string) => `exoplanet-world:auto-imports:${userId}`;

export async function restoreNoirlabQueue(owner: string, batch: NoirlabCorrections) {
  const key = `exoplanet-world:noirlab:${owner}:${batch.revision}`;
  const restore = async () => {
    const saved = localStorage.getItem(key);
    const device = saved?.split(":")[0] || crypto.randomUUID();
    const claim = async (received: boolean) => {
      const response = await fetch("/api/noirlab/corrections", {
        method: "POST", headers: { "Content-Type": "application/json" }, signal: AbortSignal.timeout(8000),
        body: JSON.stringify({ owner, revision: batch.revision, device, received }),
      });
      return response.ok && (await response.json()).claimed;
    };
    const merge = (add: boolean, preview = false) => {
      const queue = parseAutoQueue(localStorage.getItem(queueKey(owner)));
      const imports = parseAutoImports(localStorage.getItem(importsKey(owner)));
      const result = correctedQueue(queue, imports, add ? batch : { ...batch, imports: [] });
      if (!result) return false;
      if (preview) return true;
      if (result.queue.length !== queue.length) localStorage.setItem(queueKey(owner), JSON.stringify(result.queue));
      if (add || result.imports.length !== imports.length) localStorage.setItem(importsKey(owner), JSON.stringify(result.imports));
      for (const listener of [...listeners]) listener();
      return true;
    };
    merge(false);
    if (!batch.imports.length) return;
    if (!saved) localStorage.setItem(key, device);
    if (!saved?.endsWith(":saved")) {
      //claim only with room to spare
      if (!merge(true, true) || !await claim(false) || !merge(true)) return;
      localStorage.setItem(key, device + ":saved");
    }
    await claim(true);
  };
  if (navigator.locks) await navigator.locks.request(key, restore);
  else await restore();
}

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

//observations queue imported in this tab
const importedRuns = new Map<string, string>();
let importedVersion = 0;
export function noteAutoImported(userId: string, key: string, jobId: string) {
  importedRuns.set(`${userId}:${key}`, jobId);
  importedVersion += 1;
  for (const listener of [...stageListeners]) listener();
}

//what archive lists need from queue
export type AutoPicks = {
  find(provider: AutoImportProvider, runId: string): AutoImport | undefined;
  //observation made from this dataset
  job(provider: AutoImportProvider, runId: string): string | undefined;
  //any observation waiting or running
  queued(ids: string[]): boolean;
  add(provider: AutoImportProvider, run: { runId: string; name: string; query?: unknown; night?: string; frames?: number }): void;
  remove(provider: AutoImportProvider, runId: string): void;
};
export function useAutoPicks(userId: string | undefined): AutoPicks {
  const { items, change } = useAutoImports(userId);
  const queue = useAutoQueue(userId).items;
  const version = useSyncExternalStore(subscribeStage, () => importedVersion, () => 0);
  const queued = useMemo(() => new Set(queue.filter(item => item.state === "waiting" || item.state === "working").map(item => item.id)), [queue]);
  const byKey = useMemo(() => new Map(items.map(item => [item.key, item])), [items]);
  return useMemo(() => ({
    queued: ids => ids.some(id => queued.has(id)),
    find: (provider, runId) => byKey.get(autoImportKey(provider, runId)),
    job: (provider, runId) => version >= 0 && userId ? importedRuns.get(`${userId}:${autoImportKey(provider, runId)}`) : undefined,
    add: (provider, run) => change(list => addAutoImport(list, { provider, ...run })),
    remove: (provider, runId) => change(list => removeAutoImport(list, autoImportKey(provider, runId))),
  }), [byKey, queued, change, version, userId]);
}

//id this browser registers local runs under
export function useBrowserDevice(userId: string | undefined) {
  return useSyncExternalStore(subscribe, () => userId ? read(`exoplanet-browser-device:${userId}`) : null, () => null);
}

//hand observation back so auto skips it
export function releaseAutoItem(userId: string, id: string) {
  const current = parseAutoQueue(read(queueKey(userId)));
  const next = updateAutoItem(current, id, { state: "review", note: "Left for you to review.", candidate: undefined, checkAt: undefined });
  if (next !== current) write(queueKey(userId), JSON.stringify(next));
}

//live queue state published by running tab
export type AutoLaneStage = { id: string; message: string; percent: number | null; reviewing: boolean; headless: boolean; needsReload?: boolean };
//import step shown to the user
export type AutoImportStage = { importing: { name: string; night?: string } | null; note: string | null };
type AutoQueueStage = { userId: string; owner: boolean; elsewhere: boolean };
export type AutoStage = AutoQueueStage & { lanes: AutoLaneStage[]; imports: AutoImportStage };
let stage: AutoStage | null = null;
let queueStage: AutoQueueStage | null = null;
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
//queue owner and whether tab runs it
export function setAutoQueueStage(next: AutoQueueStage | null) {
  if (queueStage === next || queueStage && next && queueStage.userId === next.userId
      && queueStage.elsewhere === next.elsewhere && queueStage.owner === next.owner) return;
  queueStage = next;
  publishStage();
}
//one observation being worked on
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
//queue state for one observation here
export function useAutoLane(id: string | undefined) {
  const current = useAutoStage();
  return id && current?.lanes.find(lane => lane.id === id) || null;
}

//saved lane count overrides core count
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

//review page on screen takes steps itself
let host: string | null = null;
export function setAutoHost(id: string | null) {
  if (host === id) return;
  host = id;
  for (const listener of [...stageListeners]) listener();
}
export function useAutoHost() {
  return useSyncExternalStore(subscribeStage, () => host, () => null);
}

//queue starts nothing during deployment
let updating = false;
export function setSiteUpdating(value: boolean) {
  if (updating === value) return;
  updating = value;
  for (const listener of [...stageListeners]) listener();
}
export function useSiteUpdating() {
  return useSyncExternalStore(subscribeStage, () => updating, () => false);
}

//page release and the server release
export const PAGE_BUILD = process.env.EXOPLANET_WORLD_BUILD ?? null;
let siteBuild: string | null = null;
export function setSiteBuild(value: string | null) {
  if (siteBuild === value) return;
  siteBuild = value;
  for (const listener of [...stageListeners]) listener();
}
//true when server is newer than page
export const siteOutdated = () => Boolean(PAGE_BUILD && siteBuild && siteBuild !== PAGE_BUILD);
export const currentSiteBuild = () => siteBuild;
//queue waits to reload onto newer release
let moving = false;
export function setAutoMoving(value: boolean) {
  if (moving === value) return;
  moving = value;
  for (const listener of [...stageListeners]) listener();
}
export function useAutoMoving() {
  return useSyncExternalStore(subscribeStage, () => moving, () => false);
}

//last message from driven review
export function useAutoReviewMessage(id: string | undefined) {
  return useSyncExternalStore(subscribeStage, () => id ? reviewMessages.get(id) ?? null : null, () => null);
}
//record what a driven review reports
const loggedChoices = new Set<string>();

export function reportAutoReview(userId: string, id: string, status: { state: "working" | "blocked"; message: string; candidate?: string; temporary?: boolean; note?: string; bad?: string }) {
  const current = parseAutoQueue(read(queueKey(userId)));
  const item = current.find(entry => entry.id === id);
  //report may arrive before queue marks it
  if (!item || item.state !== "working" && item.state !== "waiting") return;
  let next = current;
  if (status.state === "blocked") {
    //repeat is not a new stop
    if (autoStopPaused(item)) return;
    const stop = autoReviewStop(status, item);
    next = updateAutoItem(current, id, { ...stop, noirlabRetryVersion: NOIRLAB_RETRY_VERSION, reviewRecovery: true,
      memoryRetry: item.memoryRetry || status.message === AUTO_MEMORY_STOP });
    //log every stop with its reason
    reportClientProblem({ kind: "auto-stop", jobId: id, message: status.message.slice(0, 300), detail: `${stop.state}${stop.bad ? `: ${stop.bad}` : ""}` });
  }
  else {
    if (reviewMessages.get(id) !== status.message) {
      reviewMessages.set(id, status.message);
      for (const listener of [...stageListeners]) listener();
    }
    //log auto mode choices once
    if (status.note && !loggedChoices.has(`${id}:${status.note}`)) {
      if (loggedChoices.size >= 2000) loggedChoices.clear();
      loggedChoices.add(`${id}:${status.note}`);
      reportClientProblem({ kind: "auto-choice", jobId: id, message: status.note.slice(0, 300) });
    }
  }
  if (next !== current) write(queueKey(userId), JSON.stringify(next));
}
