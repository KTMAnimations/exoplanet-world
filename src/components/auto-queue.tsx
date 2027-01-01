"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { CheckCircle2, CirclePause, LoaderCircle, RotateCcw, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { BrowserJob, BrowserWorkspace } from "../../services/browser_runner/client";
import { ExecutionContext, ObservationFetchContext, ObservationLoadingContext } from "@/lib/execution-context";
import { ApiResponseError, apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { followJob, stopFollowing, track } from "@/lib/activity-client";
import type { JobRecord } from "@/lib/jobs";
import { candidateInformationPrefix, isCandidate } from "@/lib/planet-parameters";
import { ARCHIVE_NAME as ARCHIVE_NAMES, isArchiveSource } from "@/lib/archive-providers";
import type { ReductionSelection } from "@/lib/reduction-selection";
import { reductionProgress } from "@/lib/reduction-progress";
import { saveExecutionChoice } from "@/lib/reduction-execution";
import { navigateInPlace } from "@/lib/in-place-navigation";
import { AUTO_IMPORT_ENDPOINT, NOIRLAB_RETRY_VERSION, autoOpenFailure, autoRetryLater, autoDiskBudget, autoDiskNeed, fitAutoDisk, autoDownloadAhead, appendAutoNote, autoOpeningMessage, withoutStallNote, autoQueueProgress, autoProgressTasks, autoCandidate, autoReclaims, autoImportOutcome, autoReady, autoStep, autoWeight, currentAutoItems, enqueueAuto, retryFailedAuto, retryFailedImports, retryableFailure, resolveAutoQueue, removeAutoImport, retryStoppedAuto,
  autoDownloadTurn, autoRetryPause, autoSavePending, autoImportBody, autoImportReady, autoImportPause, heldSourceCount, remainingImportPause, settleCatalogCheck, recheckImports, settleAutoImport, updateAutoItem, type AutoFacts, type AutoImportProvider, type AutoQueueItem } from "@/lib/auto-queue";
import { backgroundTimeout } from "@/lib/background-timer";
import { noteAutoImported, reportAutoReview, useBrowserDevice, setAutoHost, setAutoImportStage, setAutoLaneStage, setAutoQueueStage, useAutoCapacity, useAutoHost, useAutoImports, useAutoLane, useAutoMode, useAutoQueue, useAutoMoving, useAutoReviewMessage, useAutoStage, useSiteUpdating } from "@/lib/auto-mode";
import { setConcurrentObservations } from "@/lib/local-compute-budget";
import { ProgressWindowButton, useKeepRunningTasks } from "./keep-running";
import { NavigationProgress } from "@/components/navigation-progress";
import type { AutoReviewStatus } from "./auto-review";

const ObservationSelection = dynamic(() => import("./observation-selection").then(module => module.ObservationSelection), { loading: () => null });

const nothing = () => {};
type Change = (update: (items: AutoQueueItem[]) => AutoQueueItem[]) => void;

//runs the auto queue in background

//browser storage use, checked each minute
function useBrowserStorageUse(): { used: number; quota: number } | null {
  const [use, setUse] = useState<{ used: number; quota: number } | null>(null);
  useEffect(() => {
    let stopped = false;
    const look = async () => {
      const estimate = await globalThis.navigator?.storage?.estimate?.().catch(() => undefined);
      if (stopped || typeof estimate?.usage !== "number" || !estimate.quota) return;
      const next = { used: estimate.usage, quota: estimate.quota };
      //skip renders for small changes
      setUse(current => current && Math.abs(current.used - next.used) < 1e8 && current.quota === next.quota ? current : next);
    };
    void look();
    const timer = window.setInterval(() => void look(), 60_000);
    return () => { stopped = true; window.clearInterval(timer); };
  }, []);
  return use;
}

export function AutoQueueRunner({ user, jobs, browserJobs, visible, loaded, executionFor, onImported, onChanged, acquire, release, offload, viewing, startServer, prepare, openingProgress = {} }: {
  user: { id: string; observerCode: string | null } | null;
  //the account records
  jobs: JobRecord[];
  //this browser copies
  browserJobs: (BrowserJob & { controlledHere?: true })[];
  //observations as listed on page
  visible: JobRecord[];
  //both lists read so missing means gone
  loaded: boolean;
  //where listed observation would run
  executionFor: (job: JobRecord) => "browser" | "server";
  //queued dataset started importing so it's observation
  onImported: (job: JobRecord) => void;
  //account record changed through queue
  onChanged: (job: JobRecord) => void;
  acquire: (id: string) => Promise<BrowserWorkspace>;
  release: (id: string) => boolean;
  offload: (id: string) => Promise<JobRecord>;
  viewing?: string;
  startServer: (job: JobRecord, selection: ReductionSelection) => Promise<unknown>;
  //copy frames into browser before turn
  prepare?: (id: string, sourceReady: boolean, downloadOnly: true | "checks-only" | "recent") => Promise<void>;
  //progress of each observation being copied
  openingProgress?: Record<string, string>;
}) {
  const { enabled } = useAutoMode();
  const userId = user?.id;
  const { items, change } = useAutoQueue(userId);
  const stage = useAutoStage();
  const device = useBrowserDevice(userId);
  const imports = useAutoImports(userId);
  const nextImport = imports.items.find(autoImportReady);
  const pending = enabled && (Boolean(nextImport) || items.some(item => item.state === "waiting" || item.state === "working"));

  //one tab runs the queue
  const [hold, setHold] = useState<"none" | "elsewhere" | "here">("none");
  useEffect(() => {
    if (!userId || !pending) return;
    let free: (() => void) | undefined, disposed = false;
    const keep = () => new Promise<void>(resolve => {
      if (disposed) { resolve(); return; }
      free = resolve; setHold("here");
    });
    const name = `exoplanet-auto-queue:${userId}`;
    void (async () => {
      if (!navigator.locks) { await keep(); return; }
      const taken = await navigator.locks.request(name, { ifAvailable: true }, lock => lock ? keep().then(() => true) : false);
      if (taken || disposed) return;
      setHold("elsewhere");
      await navigator.locks.request(name, keep);
    })().catch(() => {});
    return () => { disposed = true; free?.(); setHold("none"); };
  }, [userId, pending]);
  const owner = hold === "here";

  //index each observation once per update
  const accounts = useMemo(() => new Map(jobs.map(job => [job.id, job])), [jobs]);
  const { byId, stored } = useMemo(() => {
    const byId = new Map<string, AutoFacts>(), stored = new Set<string>();
    for (const [id, account] of accounts) byId.set(id, { account, stored: false });
    for (const job of browserJobs) {
      if (job.serverMode) continue;
      stored.add(job.id);
      const known: AutoFacts = byId.get(job.id) ?? { stored: true };
      known.stored = true;
      if (job.controlledHere) known.local ??= job;
      if (job.attempt === known.account?.execution?.attempt) known.saved ??= job;
      if (autoSavePending(job)) known.unsaved = true;
      byId.set(job.id, known);
    }
    return { byId, stored };
  }, [browserJobs, accounts]);
  const facts = (jobId: string) => byId.get(jobId);
  //retry pauses use this ticking clock
  const [now, setNow] = useState(() => Date.now());
  //observations with data join queue oldest first
  const queued = useMemo(() => new Set(items.map(item => item.id)), [items]);
  const candidates = enabled && loaded ? visible.filter(job => !queued.has(job.id) && job.submission?.state !== "submitted"
    && byId.has(job.id)
    && autoCandidate(job, stored.has(job.id), device, now, job.state === "failed" ? accounts.get(job.id) ?? null : job))
    .sort((left, right) => Date.parse(left.createdAt) - Date.parse(right.createdAt) || left.id.localeCompare(right.id)) : [];
  const candidateKey = candidates.map(job => job.id).join();
  useEffect(() => {
    if (!pending) return;
    let cancel = () => {};
    const tick = () => { setNow(Date.now()); cancel = backgroundTimeout(tick, 5000); };
    cancel = backgroundTimeout(tick, 0);
    return () => cancel();
  }, [pending]);
  const settled = loaded ? resolveAutoQueue(items, facts, now, device) : items;
  const stale = settled !== items;
  useEffect(() => {
    if (!loaded || !enabled || !(stale || candidateKey)) return;
    change(list => candidates.reduce((queue, job) => enqueueAuto(queue, { id: job.id, name: job.target ?? job.sourceName, execution: executionFor(job) }), resolveAutoQueue(list, facts, Date.now(), device)));
    //lists compared through stale and candidateKey
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, enabled, stale, candidateKey, change]);

  const turn = autoDownloadTurn(items, jobs, stored, Boolean(stage?.userId === userId && stage?.imports.importing), now);
  //take as many lanes as cores allow
  const updating = useSiteUpdating(), moving = useAutoMoving();
  const capacity = useAutoCapacity();
  const weight = (item: AutoQueueItem) => autoWeight(jobs.find(job => job.id === item.id) ?? browserJobs.find(job => job.id === item.id));
  const disk = useBrowserStorageUse();
  const diskBudget = autoDiskBudget(disk?.quota, disk?.used);
  const diskNeed = (item: AutoQueueItem) => autoDiskNeed(jobs.find(job => job.id === item.id) ?? browserJobs.find(job => job.id === item.id), stored.has(item.id));
  const picked = owner ? currentAutoItems(turn.candidates, item => autoReady(item, facts(item.id), device, now), capacity, weight) : [];
  const chosen = disk ? fitAutoDisk(picked, disk.used, diskBudget, diskNeed) : picked;
  const lanes = updating || moving ? chosen.filter(item => item.state === "working") : chosen;
  const driving = owner && enabled && loaded && !updating && !moving && turn.delivery ? [...lanes, turn.delivery] : lanes;

  //archive picks imported one at time
  const canImport = !updating && (!moving || lanes.some(item => !stage?.lanes.find(lane => lane.id === item.id)?.needsReload))
    && turn.canImport(lanes);
  const [importTick, setImportTick] = useState(0);
  const importing = useRef(false);
  const importAfter = useRef<ReturnType<typeof autoImportPause> | null>(null);
  const activeDownload = turn.active;
  const held = heldSourceCount(jobs);
  const importKey = nextImport?.key;
  const changeImports = imports.change;
  const checkAt = Math.min(...imports.items.map(item => item.state !== "failed" ? item.checkAt ?? Infinity : Infinity));
  useEffect(() => {
    if (!enabled || !loaded || !Number.isFinite(checkAt)) return;
    return backgroundTimeout(() => changeImports(list => recheckImports(list)), Math.max(0, checkAt - Date.now() + 50));
  }, [enabled, loaded, checkAt, changeImports]);
  useEffect(() => {
    if (!owner || !enabled || !loaded || !nextImport || importing.current || !canImport) return;
    const wait = remainingImportPause(importAfter.current, activeDownload, undefined, held);
    if (wait > 0) return backgroundTimeout(() => setImportTick(tick => tick + 1), wait);
    const storageWaits = importAfter.current?.storageWaits;
    importAfter.current = null;
    importing.current = true;
    const item = nextImport;
    setAutoImportStage({ importing: { name: item.name, ...(item.night ? { night: item.night } : {}) } });
    void (async () => {
      try {
        const ask = async (confirmImport: boolean) => {
          const response = await fetch(AUTO_IMPORT_ENDPOINT[item.provider], { method: "POST", headers: { "Content-Type": "application/json" }, signal: AbortSignal.timeout(120_000),
            body: autoImportBody(item, imports.items, confirmImport) });
          const text = await response.text();
          let body: unknown = text;
          try { body = JSON.parse(text); } catch { /*plain text refusal*/ }
          return autoImportOutcome<JobRecord>(response.status, body);
        };
        let outcome = await ask(false);
        //import anyway when aavso did not answer
        if (outcome.kind === "confirm") outcome = await ask(true);
        if (outcome.kind === "confirm") outcome = { kind: "later", message: "The server asked twice to confirm this import." };
        if (outcome.kind === "imported") { if (userId) noteAutoImported(userId, item.key, outcome.job.id); onImported(outcome.job); }
        else if (outcome.kind === "later") importAfter.current = autoImportPause(outcome, activeDownload, undefined, { held, storageWaits });
        setAutoImportStage({ note: outcome.kind === "later" ? outcome.message : null });
        changeImports(list => settleAutoImport(list, item.key, outcome));
      } catch {
        //connection dropped so dataset keeps place
        importAfter.current = autoImportPause("");
        setAutoImportStage({ note: "Could not reach the server to start this import." });
        changeImports(list => settleAutoImport(list, item.key, { kind: "later", message: "Could not reach the server to start this import." }));
      } finally { importing.current = false; setAutoImportStage({ importing: null }); setImportTick(tick => tick + 1); }
    })();
    //nextImport followed through its key
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [owner, enabled, loaded, importKey, canImport, activeDownload, held, importTick, changeImports]);

  //extra interpreters judged against cores left
  const local = lanes.filter(item => item.execution === "browser").length;
  useEffect(() => { setConcurrentObservations(local); return () => setConcurrentObservations(1); }, [local]);

  //copy next night's frames while others run
  const nightAhead = !owner || !enabled || !loaded || updating || moving ? null : autoDownloadAhead(turn.candidates, lanes, jobs,
    new Set(browserJobs.filter(job => job.controlledHere).map(job => job.id)), stored);
  //copy ahead only with disk to spare
  const reserved = lanes.filter(item => item.execution === "browser").slice(nightAhead?.recent ? 0 : 1).reduce((sum, item) => sum + diskNeed(item), 0);
  const nextNight = nightAhead?.recent && (!disk || viewing || capacity.memory < 2)
    || nightAhead && disk && disk.used + reserved + autoDiskNeed(jobs.find(job => job.id === nightAhead.id)) > diskBudget ? null : nightAhead;
  const aheadId = nextNight?.id, aheadReady = nextNight?.ready ?? false;
  const recent = nextNight?.recent;
  //start checks during otherwise idle downloads
  const warmChecks = aheadId === activeDownload && !aheadReady && !lanes.length && !viewing && capacity.memory >= 1.2
    && !browserJobs.some(job => job.controlledHere && !job.serverMode && ["running", "queued"].includes(job.state));
  const copied = useRef(new Map<string, Set<string>>());
  useEffect(() => {
    for (const id of copied.current.keys()) {
      const job = jobs.find(job => job.id === id);
      if (!job || !["queued", "running", "ready"].includes(job.state)) copied.current.delete(id);
    }
    if (!aheadId || !prepare) return;
    const key = recent ? "recent" : aheadReady ? "ready" : warmChecks ? "warm" : "copy";
    const stages = copied.current.get(aheadId) ?? new Set<string>();
    if (stages.has(key) || key === "copy" && stages.has("warm") || recent && stages.size) return;
    stages.add(key);
    copied.current.set(aheadId, stages);
    void prepare(aheadId, aheadReady, recent ? "recent" : warmChecks ? "checks-only" : true);
  }, [aheadId, aheadReady, recent, warmChecks, prepare, jobs]);

  //check metadata before restoring expired frames
  const reviews = useMemo(() => items.filter(item => (item.state === "review" || item.state === "waiting" && item.checkAt !== undefined) && item.id !== viewing && item.catalogChecked
    && (item.candidate || item.note?.startsWith(candidateInformationPrefix))), [items, viewing]);
  const nextCheck = reviews.map(item => ({ id: item.id, name: item.candidate ?? jobs.find(job => job.id === item.id)?.target ?? item.name,
    at: item.checkAt ?? 0 })).filter(check => isCandidate(check.name)).sort((a, b) => a.at - b.at)[0];
  const checkId = nextCheck?.id, checkName = nextCheck?.name, due = nextCheck?.at;
  useEffect(() => {
    if (!enabled || !loaded || !checkId || !checkName || due === undefined) return;
    const controller = new AbortController();
    const cancel = backgroundTimeout(async () => {
      let ready = false, temporary = true;
      try {
        const response = await fetch(`/api/candidate-parameters?${new URLSearchParams({ name: checkName, auto: "true" })}`,
          { cache: "no-store", signal: AbortSignal.any([controller.signal, AbortSignal.timeout(50_000)]) });
        const body = await response.json();
        ready = response.ok && body.ready === true;
        temporary = response.status !== 409 || body.temporary !== false;
      } catch { /*retry temporary catalog failures*/ }
      if (!controller.signal.aborted) change(list => settleCatalogCheck(list, checkId, checkName, due, ready, temporary));
    }, Math.max(0, due - Date.now()));
    return () => { controller.abort(); cancel(); };
  }, [enabled, loaded, checkId, checkName, due, change]);

  //settled observations give back worker and memory
  const released = useRef(new Set<string>());
  const offloading = useRef(new Map<string, number>());
  const [retryOffload, setRetryOffload] = useState(0);
  useEffect(() => {
    if (!enabled || !reviews.length) return;
    return backgroundTimeout(() => setRetryOffload(tick => tick + 1), 60_000);
  }, [enabled, reviews, retryOffload]);
  useEffect(() => {
    for (const item of items) {
      if (item.state === "waiting" && item.checkAt === undefined || item.state === "working") { released.current.delete(item.id); offloading.current.delete(item.id); continue; }
      if (released.current.has(item.id) && !reviews.includes(item)) continue;
      const saved = browserJobs.find(job => job.id === item.id && !job.serverMode);
      if (saved?.state === "succeeded" && !saved.synced) continue;
      const job = jobs.find(job => job.id === item.id);
      //let the failure reach the account
      if (saved?.controlledHere && saved.registered && saved.state === "failed" && job?.execution?.attempt === saved.attempt
        && ["ready", "queued", "running"].includes(job.state)) continue;
      if (enabled && loaded && reviews.includes(item) && (item.checkAt ?? 0) > Date.now() && job?.state === "ready" && !job.submission && isArchiveSource(job.sourceName)
        && (saved ? saved.state === "ready" && job.execution?.attempt === saved.attempt : !job.execution && !job.inputs?.expired)) {
        if ((offloading.current.get(item.id) ?? 0) > Date.now()) continue;
        offloading.current.set(item.id, Infinity);
        const operation = saved ? offload(item.id) : fetch(`/api/jobs/${item.id}/inputs`, {
          method: "POST", headers: { "Content-Type": "application/json" }, signal: AbortSignal.timeout(60_000), body: JSON.stringify({ action: "offload" }),
        }).then(response => readApiResponse<{ job: JobRecord }>(response, "Could not release archive inputs")).then(result => result.job);
        void operation.then(updated => {
          onChanged(updated);
          importAfter.current = null;
          setImportTick(tick => tick + 1);
        }).catch(() => { offloading.current.set(item.id, Date.now() + 30_000); });
        continue;
      }
      if (released.current.has(item.id) || offloading.current.get(item.id) === Infinity) continue;
      //retry after the workspace becomes idle
      if (release(item.id)) released.current.add(item.id);
    }
  }, [items, reviews, jobs, browserJobs, enabled, loaded, release, offload, onChanged, retryOffload]);

  const elsewhere = hold === "elsewhere";
  useEffect(() => {
    setAutoQueueStage(userId && enabled ? { userId, owner, elsewhere } : null);
  }, [userId, enabled, owner, elsewhere]);
  useEffect(() => () => { setAutoQueueStage(null); setAutoImportStage({ importing: null, note: null }); }, []);

  //browser reductions publish their own rows
  useKeepRunningTasks(owner && pending ? autoProgressTasks({ items, imports: imports.items, jobs: visible, stage, updating, moving }) : []);

  if (!userId) return null;
  return <>{driving.map(item => <AutoLane key={item.id} item={item} userId={userId} connected={Boolean(user?.observerCode)} device={device} change={change}
    controlled={browserJobs.find(job => job.id === item.id && job.controlledHere && !job.serverMode)} account={jobs.find(job => job.id === item.id)} savedHere={stored.has(item.id)}
    onChanged={onChanged} acquire={acquire} startServer={startServer} opening={openingProgress[item.id]} />)}</>;
}

//one observation the queue is working on
function AutoLane({ item: current, userId, connected, device, change, controlled, account, savedHere, onChanged, acquire, startServer, opening }: {
  item: AutoQueueItem; userId: string; connected: boolean; device: string | null; change: Change;
  //copy this tab controls plus account record
  controlled: (BrowserJob & { controlledHere?: true }) | undefined; account: JobRecord | undefined;
  //this browser stores the files
  savedHere: boolean;
  onChanged: (job: JobRecord) => void;
  acquire: (id: string) => Promise<BrowserWorkspace>;
  startServer: (job: JobRecord, selection: ReductionSelection) => Promise<unknown>;
  //measured copy into this browser
  opening?: string;
}) {
  const id = current.id;
  const [held, setHeld] = useState<BrowserWorkspace | null>(null);
  const step = autoStep(current, controlled, account, savedHere, device);
  const stepKey = JSON.stringify(step);
  const reviewMessage = useAutoReviewMessage(id);
  //hidden copy drives review off screen
  const hosted = useAutoHost() === id;
  const lane = useAutoLane(id);
  const [starting, setStarting] = useState(false);
  const acquiring = useRef(false);
  const restoring = useRef<"attempts" | "interruptions" | null>(null);
  //bumped to ask again after busy
  const [restoreTry, setRestoreTry] = useState(0);
  const retrying = useRef(false);
  const reclaiming = useRef(false);

  const execution = current.execution, itemState = current.state, itemNote = current.note;
  const controlledState = controlled?.state;
  useEffect(() => {
    if (step.kind === "settle") {
      change(list => updateAutoItem(list, id, { state: step.state, note: step.state === "done" ? current.saving ? undefined : appendAutoNote(withoutStallNote(itemNote), step.note) : step.note ?? itemNote, bad: step.bad,
        ...(step.saving ? { saving: true, openAfter: Date.now() + 60_000 } : current.saving ? { saving: undefined, openAfter: undefined } : {}),
        ...(step.bad === "Unusable flat frames" ? { flatRecovery: "tried" } : {}),
        ...(step.bad === "Target lost" ? { rotationRecovery: "tried", iooRecovery: "tried", microRecovery: "tried", lcoMaskRecovery: "tried",
          noirlabRetryVersion: NOIRLAB_RETRY_VERSION } : {}) }));
      return;
    }
    if (step.kind === "again") {
      //account restarts failed import or server run
      if (retrying.current) return;
      retrying.current = true;
      void (async () => {
        try {
          const { job } = await readApiResponse<{ job?: JobRecord }>(await fetch(`/api/jobs/${id}/retry`, {
            method: "POST", headers: { "X-Auto-Queue": "1" },
          }), "Could not retry this observation");
          if (job) onChanged(job);
          const count = step.delivery ? "deliveryAttempts" : "attempts";
          change(list => updateAutoItem(list, id, { state: "waiting", [count]: (list.find(item => item.id === id)?.[count] ?? 0) + 1, retriedAt: Date.now(),
            ...(current.flatRecovery === "pending" ? { flatRecovery: "tried" } : {}) }));
        } catch (reason) {
          //no answer keeps place and retries later
          const error = reason instanceof ApiResponseError ? reason : undefined;
          change(list => updateAutoItem(list, id, error && !autoRetryLater(error.status, error.message)
            ? { state: "failed", note: apiErrorMessage(error, "Could not retry this observation") }
            : autoRetryPause(error?.status, error?.message)));
        } finally { retrying.current = false; }
      })();
      return;
    }
    if (step.kind === "fetch") {
      //expired frames get downloaded again
      if (retrying.current) return;
      retrying.current = true;
      void (async () => {
        try {
          const response = await fetch(`/api/jobs/${id}/inputs`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "restore", auto: true }) });
          const outcome = autoImportOutcome<JobRecord>(response.status, await response.json().catch(() => null));
          if (outcome.kind === "imported") onChanged(outcome.job);
          const count = step.delivery ? "deliveryAttempts" : "attempts";
          change(list => updateAutoItem(list, id, outcome.kind === "failed" ? { state: "failed", note: outcome.message } : { state: "waiting", retriedAt: Date.now(),
            ...(outcome.kind === "imported" ? { [count]: (list.find(item => item.id === id)?.[count] ?? 0) + 1 } : {}) }));
        } catch {
          change(list => updateAutoItem(list, id, { state: "waiting", retriedAt: Date.now() }));
        } finally { retrying.current = false; }
      })();
      return;
    }
    if (itemState === "waiting") change(list => updateAutoItem(list, id, { state: "working", note: withoutStallNote(itemNote) }));
    //count restores so failing runs give up
    const restored = restoring.current;
    const recovered = current.iooRecovery === "pending" ? { iooRecovery: "review" as const }
      : current.microRecovery === "pending" ? { microRecovery: "review" as const }
      : current.lcoMaskRecovery === "pending" ? { lcoMaskRecovery: "tried" as const, recovery: current.recovery ?? "reference" as const }
      : current.rotationRecovery === "pending" ? { rotationRecovery: "tried" as const } : null;
    if (restored && controlledState && controlledState !== "failed") {
      restoring.current = null;
      change(list => updateAutoItem(list, id, { [restored]: (list.find(item => item.id === id)?.[restored] ?? 0) + 1,
        ...recovered }));
    } else if (step.kind === "review" && recovered) {
      change(list => updateAutoItem(list, id, recovered));
    }
    if (execution !== "browser") return;
    if (step.kind === "reclaim") {
      //release stale assignment and open it here
      if (reclaiming.current) return;
      reclaiming.current = true;
      const counted = (list: AutoQueueItem[]) => autoReclaims(list.find(item => item.id === id) ?? {}) + 1;
      void (async () => {
        try {
          const response = await fetch(`/api/jobs/${id}/execution`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ execution: "server", attempt: step.attempt }) });
          if (response.status === 409 && (await response.clone().json().catch(() => null))?.sourceRequired) {
            change(list => updateAutoItem(list, id, { state: "failed", reclaims: counted(list), note: "The copy in this browser was lost and the account has no other. Add the data again." }));
            return;
          }
          const { job } = await readApiResponse<{ job: JobRecord }>(response, "Could not open this observation again");
          onChanged(job);
          change(list => updateAutoItem(list, id, { reclaims: counted(list) }));
        } catch (reason) {
          //refusal counts as a try
          change(list => updateAutoItem(list, id, reason instanceof ApiResponseError && !autoRetryLater(reason.status, reason.message)
            ? { state: "waiting", reclaims: counted(list), retriedAt: Date.now() } : { state: "waiting", retriedAt: Date.now() }));
        } finally { reclaiming.current = false; }
      })();
      return;
    }
    //server still preparing so wait
    const serverPreparing = step.kind === "wait" && !controlled && !savedHere;
    if (!held && !acquiring.current && !serverPreparing) {
      acquiring.current = true;
      void acquire(id).then(setHeld, reason => {
        if (reason instanceof ApiResponseError && reason.status === 413) {
          saveExecutionChoice(userId, id, "server");
          change(list => updateAutoItem(list, id, { execution: "server", note: "Too large for this browser. Run on the server." }));
        } else change(list => updateAutoItem(list, id, autoOpenFailure(list.find(item => item.id === id) ?? {}, apiErrorMessage(reason, "Could not open this observation"))));
      }).finally(() => { acquiring.current = false; });
    }
    if (step.kind === "recover-archive" && held && !reclaiming.current) {
      reclaiming.current = true;
      const sourceAttempts = (current.sourceAttempts ?? 0) + 1;
      void held.recoverArchive(id, step.attempt).then(job => {
        onChanged(job);
        setHeld(null);
        change(list => updateAutoItem(list, id, { state: "waiting", sourceAttempts, note: undefined, openAfter: undefined }));
      }).catch(reason => {
        const saved = held.jobs.get(id);
        if (saved?.state !== "failed" || saved.attempt !== step.attempt || held.controlTransferred) return;
        change(list => updateAutoItem(list, id, { state: "waiting", sourceAttempts, openAfter: Date.now() + 60_000,
          note: apiErrorMessage(reason, "Could not restore the archive originals") }));
      }).finally(() => { reclaiming.current = false; });
      return;
    }
    if (step.kind === "restore" && held && !restoring.current) {
      restoring.current = step.count;
      void held.fetch(`/api/jobs/${id}/retry`, { method: "POST" }).then(response => readApiResponse(response, "Could not restore this observation"))
        .catch(reason => {
          //busy browser means ask again shortly
          if (reason instanceof ApiResponseError && reason.status === 409) {
            if (restoreTry >= 2) {
              restoring.current = null;
              change(list => updateAutoItem(list, id, { state: "waiting", openAfter: Date.now() + 60_000 }));
              return;
            }
            backgroundTimeout(() => { restoring.current = null; setRestoreTry(count => count + 1); }, 20_000);
            return;
          }
          const message = apiErrorMessage(reason, "Could not restore this observation");
          change(list => updateAutoItem(list, id, reason instanceof ApiResponseError && autoRetryLater(reason.status, message)
            ? { state: "waiting", openAfter: Date.now() + 60_000 } : autoOpenFailure(list.find(item => item.id === id) ?? {}, message)));
        });
    }
    //step compared by value through stepKey
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, userId, stepKey, itemState, itemNote, execution, controlledState, held, acquire, change, restoreTry, current.rotationRecovery, current.iooRecovery, current.microRecovery, current.lcoMaskRecovery, current.recovery, current.flatRecovery, current.saving]);

  const reviewJob = step.kind === "review" ? current.execution === "server" ? account : held ? controlled : undefined : undefined;
  const report = reviewJob?.sourceName.toLowerCase().endsWith(".txt");
  const reviewing = Boolean(reviewJob) && !report;
  useEffect(() => {
    //reports go to their page for refit
    if (report) change(list => updateAutoItem(list, id, { state: "review", note: "Open this report to refit it." }));
  }, [id, report, change]);

  const message = step.kind === "wait" ? step.message : step.kind === "restore" ? step.count === "interruptions" ? "Restoring the interrupted run" : "Running it again after a failure" : step.kind === "again" ? "Trying again"
    : step.kind === "fetch" || step.kind === "recover-archive" ? "Getting the data again"
    : step.kind === "review" && reviewMessage ? reviewMessage : step.kind === "open" ? autoOpeningMessage(opening) : "Opening";
  const percent = step.kind === "wait" || step.kind === "open" ? reductionProgress(message)?.percent ?? null : null;
  const headless = reviewing && !hosted;
  const needsReload = step.kind === "wait" && Boolean(step.needsReload);
  useEffect(() => {
    setAutoLaneStage(id, { id, message, percent, reviewing, headless, needsReload });
  }, [id, message, percent, reviewing, headless, needsReload]);
  useEffect(() => () => setAutoLaneStage(id, null), [id]);

  //only one review copy takes steps
  if (!reviewJob || !headless || !lane?.reviewing || !lane.headless) return null;
  const receive = (status: AutoReviewStatus) => reportAutoReview(userId, id, status);
  const start = async (selection: ReductionSelection, verifyLcoMotion?: boolean | "catalog") => {
    setStarting(true);
    track(current.execution === "browser" ? "run_local" : "run_server");
    followJob(id, "run");
    try {
      if (current.execution === "browser") {
        if (!held) throw new Error("Observation workspace closed.");
        await readApiResponse(await held.fetch(`/api/jobs/${id}/run`, { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ selection, ...(verifyLcoMotion ? { verifyLcoMotion } : {}) }) }), "Could not start EXOTIC");
      } else await startServer(reviewJob, selection);
    } catch (error) { stopFollowing(id); track("start_error"); throw error; }
    finally { setStarting(false); }
  };
  const review = <ObservationSelection key={id} auto headless job={reviewJob.reviewedBy || !account?.reviewedBy ? reviewJob : { ...reviewJob, reviewedBy: account.reviewedBy }} connected={connected} disabled={starting}
    recovery={current.recovery}
    recheckFrames={current.microRecovery === "review" || current.microRecovery === "pending" || account?.reviewedBy === "auto"}
    recoverLiverpool={current.iooRecovery === "review" || current.iooRecovery === "pending"} onConnect={nothing} onStart={start} onAuto={receive} />;
  return <div hidden>{current.execution === "browser" && held
    ? <ExecutionContext value="browser"><ObservationFetchContext value={held.fetch}><ObservationLoadingContext value={held.message}>{review}</ObservationLoadingContext></ObservationFetchContext></ExecutionContext>
    : review}</div>;
}

//mounted beside review while on screen
export function AutoHost({ id }: { id: string }) {
  useEffect(() => { setAutoHost(id); return () => setAutoHost(null); }, [id]);
  return null;
}

//whether auto mode drives this review
export function useAutoDriving(id: string) {
  const stage = useAutoStage();
  const hosted = useAutoHost() === id;
  const lane = stage?.lanes.find(entry => entry.id === id);
  return stage && lane?.reviewing && !lane.headless && hosted ? stage.userId : null;
}

//one line queue summary
//queue banner above observation list
export function AutoQueueStatus({ userId, jobs, away = false }: { userId?: string; jobs: JobRecord[]; away?: boolean }) {
  const { enabled } = useAutoMode();
  const { items, change } = useAutoQueue(userId);
  const { items: imports, change: changeImports } = useAutoImports(userId);
  const stage = useAutoStage();
  const updating = useSiteUpdating(), moving = useAutoMoving();
  if (!userId) return null;
  //bad data is not offered again
  const failed = items.some(retryableFailure) || imports.some(retryableFailure);
  //heading switch already shows auto mode
  if (!items.some(item => item.state !== "done") && !imports.length) return null;
  const { summary, activity } = autoQueueProgress({ items, imports, jobs, stage, updating, moving });
  const open = items.some(item => item.state === "waiting" || item.state === "working") || imports.some(item => item.state === "waiting");
  //switch off pauses queue it keeps
  const active = enabled && activity.active;
  return <section className={`auto-banner${active ? " auto-banner--active" : ""}`} role="status" aria-live="polite">
    <div className="auto-banner__head">
      {!enabled ? <CirclePause aria-hidden="true" /> : active ? <LoaderCircle className="spin" aria-hidden="true" /> : <CheckCircle2 aria-hidden="true" />}
      <strong>Auto mode</strong><span>{summary}</span>
      <span className="auto-banner__actions">
        {away && <Link href="/observations" onClick={event => navigateInPlace(event, "/observations")}>Observations<NavigationProgress /></Link>}
        {enabled && open && !stage?.elsewhere && <ProgressWindowButton />}
        {failed && !away && <button type="button" className="secondary-button" onClick={() => { change(retryFailedAuto); changeImports(retryFailedImports); }}><RotateCcw aria-hidden="true" />Try failed again</button>}
      </span>
    </div>
    {enabled && activity.percent !== null && <span className="run-meter" role="progressbar" aria-label="Auto queue progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.floor(activity.percent)}><i style={{ width: `${activity.percent}%` }} /></span>}
    <small>{enabled ? activity.line : "Paused"}</small>
  </section>;
}

const ARCHIVE_NAME: Record<AutoImportProvider, string> = ARCHIVE_NAMES;

const NONE: ReadonlySet<string> = new Set();
//queued or running observations being retried
export function useAutoRetrying(userId: string | undefined): ReadonlySet<string> {
  const { items } = useAutoQueue(userId);
  return useMemo(() => new Set(items.filter(item => item.state === "waiting" || item.state === "working").map(item => item.id)), [items]);
}

//observations this tab's queue is working on
export function useAutoOpening(): ReadonlySet<string> {
  const stage = useAutoStage();
  return useMemo(() => stage?.lanes.length ? new Set(stage.lanes.map(lane => lane.id)) : NONE, [stage]);
}

//observations closed for unusable data
export function useAutoBad(userId: string | undefined): ReadonlyMap<string, string> {
  const { items } = useAutoQueue(userId);
  return useMemo(() => new Map(items.flatMap(item => item.state === "failed" && item.bad ? [[item.id, item.bad] as const] : [])), [items]);
}

//queued datasets with no observation yet
export function useAutoPickCount(userId: string | undefined, badOnly = false) {
  const { items } = useAutoImports(userId);
  return badOnly ? items.filter(item => item.bad).length : items.length;
}

//queued archive datasets shown as rows
export function AutoPickRows({ userId, badOnly }: { userId: string; badOnly?: boolean }) {
  const { items, change } = useAutoImports(userId);
  //newest first like observations
  return <>{items.filter(item => badOnly === undefined || Boolean(item.bad) === badOnly).reverse().map(item => <div key={item.key} className="observation-row observation-row--pick">
    <span className={`job-state job-state--${item.state === "waiting" ? "queued" : "failed"}`}>{item.bad ? "bad data" : item.state === "review" || item.exhausted ? "failed" : item.state === "failed" ? "not imported" : "queued"}</span>
    <div><strong>{item.name}</strong><small>{ARCHIVE_NAME[item.provider]}{item.night ? ` · ${item.night}` : ""}</small>
      {item.state !== "waiting" ? <small className="auto-queue-line auto-queue-line--stopped">{item.note}</small> : <small className="auto-queue-line">{item.checkAt ? "Waiting to retry import" : "In the auto queue"}</small>}</div>
    <span>{item.frames ? `${item.frames} frames` : ""}</span><time>{new Date(item.addedAt).toLocaleDateString()}</time>
    <button type="button" className="observation-row__remove" aria-label={`Remove ${item.name}${item.night ? `, ${item.night},` : ""} from the queue`} title="Remove from the queue"
      onClick={() => change(list => removeAutoImport(list, item.key))}><X /></button>
  </div>)}</>;
}

//observation's place in auto queue
export function AutoQueueRow({ item, enabled, bad }: { item?: AutoQueueItem; enabled: boolean; /*why the data is unusable*/ bad?: string | null }) {
  const stage = useAutoStage();
  if (!item || item.state === "done") return bad ? <small className="auto-queue-line auto-queue-line--stopped">{bad}</small> : null;
  const live = item.state === "working" ? stage?.lanes.find(lane => lane.id === item.id) ?? null : null;
  if (item.state === "waiting") return <small className="auto-queue-line">{item.saving ? `Saving results to your account${item.note ? `. Last try: ${item.note}` : ""}` : item.checkAt ? "Waiting for catalog data" : "In the auto queue"}</small>;
  if (item.state === "working" && !enabled) return <small className="auto-queue-line">Auto mode paused</small>;
  //started run waits for runs beside it
  const held = !live && stage && !stage.elsewhere && stage.lanes.length > 0;
  if (item.state === "working") return <>
    <small className="auto-queue-line" role="status">Auto mode: {live?.message || (held ? "waiting for the runs ahead of it" : "running")}</small>
    {live && live.percent !== null && <span className="run-meter auto-queue-meter" role="progressbar" aria-label={live.message} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.floor(live.percent)}><i style={{ width: `${live.percent}%` }} /></span>}
  </>;
  //row label says bad data already
  if (item.state === "failed" && item.bad) return <small className="auto-queue-line auto-queue-line--stopped">{item.bad}{item.note ? `: ${item.note}` : ""}</small>;
  if (item.state === "review" || item.exhausted) {
    const reason = item.note || item.reviewReason || bad;
    return reason ? <small className="auto-queue-line auto-queue-line--stopped">{reason}</small> : null;
  }
  return <small className="auto-queue-line auto-queue-line--stopped">Auto mode failed{item.note ? `: ${item.note}` : ""}</small>;
}

//same pause as submit all trash
const CLEAR_ARMED_MS = 3000;
//empty unimported picks after second press
export function AutoQueueClear({ userId }: { userId: string }) {
  const { items, change } = useAutoImports(userId);
  const [armed, setArmed] = useState(false);
  //red label lapses without second press
  useEffect(() => {
    if (!armed) return;
    const timer = setTimeout(() => setArmed(false), CLEAR_ARMED_MS);
    return () => clearTimeout(timer);
  }, [armed]);
  if (!items.length) return null;
  const count = items.length.toLocaleString();
  return <button type="button" className={`text-button auto-queue-clear${armed ? " auto-queue-clear--armed" : ""}`}
    title={armed ? "Press again to clear" : undefined} aria-label={armed ? `Press again to remove ${count} queued ${items.length === 1 ? "dataset" : "datasets"}` : undefined}
    onClick={() => { if (!armed) { setArmed(true); return; } setArmed(false); change(list => list.length ? [] : list); }}>Clear queue ({count})</button>;
}

//switch retries stopped observations when enabled
export function AutoModeSwitch({ userId }: { userId: string }) {
  const { enabled, setEnabled } = useAutoMode();
  const { change } = useAutoQueue(userId);
  return <label className="auto-switch"><input type="checkbox" role="switch" checked={enabled}
    onChange={event => { if (event.target.checked) change(retryStoppedAuto); setEnabled(event.target.checked); }} />Auto mode</label>;
}
