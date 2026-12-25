"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { CheckCircle2, LoaderCircle, RotateCcw, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { BrowserJob, BrowserWorkspace } from "../../services/browser_runner/client";
import { ExecutionContext, ObservationFetchContext, ObservationLoadingContext } from "@/lib/execution-context";
import { ApiResponseError, apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { followJob, stopFollowing, track } from "@/lib/activity-client";
import type { JobRecord } from "@/lib/jobs";
import { ARCHIVE_NAME as ARCHIVE_NAMES } from "@/lib/archive-providers";
import type { ReductionSelection } from "@/lib/reduction-selection";
import { reductionProgress } from "@/lib/reduction-progress";
import { saveExecutionChoice } from "@/lib/reduction-execution";
import { navigateInPlace } from "@/lib/in-place-navigation";
import { AUTO_IMPORT_AHEAD, AUTO_IMPORT_ENDPOINT, autoDownloadAhead, appendAutoNote, autoOpeningMessage, withoutStallNote, autoActivity, autoCandidate, autoReclaims, autoImportOutcome, autoQueueSummary, autoReady, autoStep, autoWeight, currentAutoItems, enqueueAuto, retryFailedAuto, retryFailedImports, reconcileAuto, removeAutoImport, retryStoppedAuto,
  settleAutoImport, updateAutoItem, type AutoFacts, type AutoImportProvider, type AutoQueueItem } from "@/lib/auto-queue";
import { backgroundTimeout } from "@/lib/background-timer";
import { noteAutoImported, reportAutoReview, useBrowserDevice, setAutoHost, setAutoImportStage, setAutoLaneStage, setAutoQueueStage, useAutoCapacity, useAutoHost, useAutoImports, useAutoLane, useAutoMode, useAutoQueue, useAutoMoving, useAutoReviewMessage, useAutoStage, useSiteUpdating } from "@/lib/auto-mode";
import { setConcurrentObservations } from "@/lib/local-compute-budget";
import { ProgressWindowButton, useKeepRunningTasks } from "./keep-running";
import { NavigationProgress } from "@/components/navigation-progress";
import type { AutoReviewStatus } from "./auto-review";

const ObservationSelection = dynamic(() => import("./observation-selection").then(module => module.ObservationSelection), { loading: () => null });

const nothing = () => {};
/** Observations already submitted, which the Submitted tab lists instead of Your reductions. */
const submittedIds = (jobs: JobRecord[]) => new Set(jobs.filter(job => job.submission?.state === "submitted").map(job => job.id));

type Change = (update: (items: AutoQueueItem[]) => AutoQueueItem[]) => void;

/** Runs the auto queue: several observations at a time, each through the same opening, review and EXOTIC run a
 *  person would take, in its own worker. It lives in the dashboard layout so the queue keeps going on any page.
 *  Shows nothing. */
export function AutoQueueRunner({ user, jobs, browserJobs, visible, loaded, executionFor, onImported, onChanged, acquire, release, startServer, prepare, openingProgress = {} }: {
  user: { id: string; observerCode: string | null } | null;
  /** The account's records. */
  jobs: JobRecord[];
  /** This browser's copies. Only one this tab controls reports live progress. */
  browserJobs: (BrowserJob & { controlledHere?: true })[];
  /** The observations as the Observations page lists them. */
  visible: JobRecord[];
  /** Both lists above have been read, so an observation missing from them is gone. */
  loaded: boolean;
  /** Where an observation already in the list would run. */
  executionFor: (job: JobRecord) => "browser" | "server";
  /** An archive dataset the queue was holding has started importing: it is an observation now. */
  onImported: (job: JobRecord) => void;
  /** The account's record of an observation changed through the queue. */
  onChanged: (job: JobRecord) => void;
  acquire: (id: string) => Promise<BrowserWorkspace>;
  release: (id: string) => void;
  startServer: (job: JobRecord, selection: ReductionSelection) => Promise<unknown>;
  /** Copies an archive import's frames into this browser before its turn, without starting its analysis. */
  prepare?: (id: string, sourceReady: boolean, downloadOnly: true) => Promise<void>;
  /** How far each observation being copied into this browser has got. */
  openingProgress?: Record<string, string>;
}) {
  const { enabled } = useAutoMode();
  const userId = user?.id;
  const { items, change } = useAutoQueue(userId);
  const stage = useAutoStage();
  const device = useBrowserDevice(userId);
  const imports = useAutoImports(userId);
  const nextImport = imports.items.find(item => item.state === "waiting");
  const pending = enabled && (Boolean(nextImport) || items.some(item => item.state === "waiting" || item.state === "working"));

  // One tab runs the queue. A second tab shows it and takes over when the first closes.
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

  const facts = (jobId: string): AutoFacts | undefined => {
    const saved = browserJobs.filter(job => job.id === jobId && !job.serverMode);
    const account = jobs.find(job => job.id === jobId);
    return saved.length || account ? { local: saved.find(job => job.controlledHere), account, stored: saved.length > 0 } : undefined;
  };
  // With auto mode on, every observation that has its data and has not been run joins the queue, oldest first.
  // The queue then follows the observations: one deleted, started by hand or finished elsewhere leaves it.
  const stored = new Set(browserJobs.filter(job => !job.serverMode).map(job => job.id));
  const candidates = enabled && loaded ? visible.filter(job => !items.some(item => item.id === job.id) && job.submission?.state !== "submitted"
    && (stored.has(job.id) || jobs.some(account => account.id === job.id)) && autoCandidate(job, stored.has(job.id), device))
    .sort((left, right) => Date.parse(left.createdAt) - Date.parse(right.createdAt) || left.id.localeCompare(right.id)) : [];
  const candidateKey = candidates.map(job => job.id).join();
  // The pauses before a retry are measured against this clock, which ticks while the queue has work.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!pending) return;
    let cancel = () => {};
    const tick = () => { setNow(Date.now()); cancel = backgroundTimeout(tick, 5000); };
    cancel = backgroundTimeout(tick, 0);
    return () => cancel();
  }, [pending]);
  const settled = loaded ? reconcileAuto(items, facts, now, device) : items;
  const stale = settled !== items;
  useEffect(() => {
    if (!loaded || !enabled || !(stale || candidateKey)) return;
    change(list => candidates.reduce((queue, job) => enqueueAuto(queue, { id: job.id, name: job.target ?? job.sourceName, execution: executionFor(job) }), reconcileAuto(list, facts, Date.now(), device)));
    // The lists are compared through `stale` and `candidateKey`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, enabled, stale, candidateKey, change]);

  // Datasets picked from the archives are imported one request at a time, and only a few ahead of the
  // observations being run. The server refuses more than a handful of waiting imports; this never asks for more.
  const ahead = items.filter(item => item.state === "waiting").length;
  const [importTick, setImportTick] = useState(0);
  const importing = useRef(false);
  const importAfter = useRef(0);
  const importKey = nextImport?.key;
  const changeImports = imports.change;
  useEffect(() => {
    if (!owner || !enabled || !loaded || !nextImport || importing.current || ahead >= AUTO_IMPORT_AHEAD) return;
    const wait = importAfter.current - Date.now();
    if (wait > 0) return backgroundTimeout(() => setImportTick(tick => tick + 1), wait);
    importing.current = true;
    const item = nextImport;
    setAutoImportStage({ importing: { name: item.name, ...(item.night ? { night: item.night } : {}) } });
    void (async () => {
      try {
        const ask = async (confirmImport: boolean) => {
          const response = await fetch(AUTO_IMPORT_ENDPOINT[item.provider], { method: "POST", headers: { "Content-Type": "application/json" }, signal: AbortSignal.timeout(120_000),
            body: JSON.stringify({ runId: item.runId, confirmImport, ...(item.query === undefined ? {} : { query: item.query }) }) });
          const text = await response.text();
          let body: unknown = text;
          try { body = JSON.parse(text); } catch { /* A plain-text refusal. */ }
          return autoImportOutcome<JobRecord>(response.status, body);
        };
        let outcome = await ask(false);
        // Nothing in the workspace and AAVSO did not answer: import it anyway. A second confirm cannot follow.
        if (outcome.kind === "confirm") outcome = await ask(true);
        if (outcome.kind === "confirm") outcome = { kind: "later", message: "The server asked twice to confirm this import." };
        if (outcome.kind === "imported") { if (userId) noteAutoImported(userId, item.key, outcome.job.id); onImported(outcome.job); }
        else if (outcome.kind === "later") importAfter.current = Date.now() + 30_000;
        setAutoImportStage({ note: outcome.kind === "later" ? outcome.message : null });
        changeImports(list => settleAutoImport(list, item.key, outcome));
      } catch {
        // The connection dropped. The dataset keeps its place.
        importAfter.current = Date.now() + 30_000;
        setAutoImportStage({ note: "Could not reach the server to start this import." });
        changeImports(list => settleAutoImport(list, item.key, { kind: "later", message: "Could not reach the server to start this import." }));
      } finally { importing.current = false; setAutoImportStage({ importing: null }); setImportTick(tick => tick + 1); }
    })();
    // `nextImport` is followed through its key; `onImported` is the dashboard's current handler.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [owner, enabled, loaded, importKey, ahead, importTick, changeImports]);

  // Each observation in hand has its own lane below. As many are taken as this computer's cores and memory
  // allow. While a deployment waits for running work to finish, those in hand carry on and no other is begun.
  // The same holds while this page waits to reload onto a newer release.
  const updating = useSiteUpdating(), moving = useAutoMoving();
  const capacity = useAutoCapacity();
  const weight = (item: AutoQueueItem) => autoWeight(jobs.find(job => job.id === item.id) ?? browserJobs.find(job => job.id === item.id));
  const chosen = owner ? currentAutoItems(items, item => autoReady(item, facts(item.id), device, now), capacity, weight) : [];
  const lanes = updating || moving ? chosen.filter(item => item.state === "working") : chosen;
  // The extra interpreters one observation may start are judged against the cores left for each.
  const local = lanes.filter(item => item.execution === "browser").length;
  useEffect(() => { setConcurrentObservations(local); return () => setConcurrentObservations(1); }, [local]);

  // While every observation in hand is past its download, the next night's frames are copied into this browser,
  // so its turn starts with them in place. Only the frames: its analysis starts when it is taken.
  const nextNight = updating || moving ? null : autoDownloadAhead(items, lanes, jobs,
    new Set(browserJobs.filter(job => job.controlledHere).map(job => job.id)), stored);
  const aheadId = nextNight?.id, aheadReady = nextNight?.ready ?? false;
  const copied = useRef(new Set<string>());
  useEffect(() => {
    if (!aheadId || !prepare || copied.current.has(`${aheadId}:${aheadReady}`)) return;
    copied.current.add(`${aheadId}:${aheadReady}`);
    void prepare(aheadId, aheadReady, true);
  }, [aheadId, aheadReady, prepare]);

  // A settled observation gives its worker and memory back, which makes room for the next. One whose results
  // have not reached the account keeps its workspace, which goes on retrying the save.
  const released = useRef(new Set<string>());
  useEffect(() => {
    for (const item of items) {
      if (item.state === "waiting" || item.state === "working") { released.current.delete(item.id); continue; }
      if (released.current.has(item.id)) continue;
      const saved = browserJobs.find(job => job.id === item.id && job.controlledHere);
      if (saved?.state === "succeeded" && !saved.synced) continue;
      released.current.add(item.id);
      release(item.id);
    }
  }, [items, browserJobs, release]);

  const elsewhere = hold === "elsewhere";
  useEffect(() => {
    setAutoQueueStage(userId && enabled ? { userId, elsewhere } : null);
  }, [userId, enabled, elsewhere]);
  useEffect(() => () => { setAutoQueueStage(null); setAutoImportStage({ importing: null, note: null }); }, []);

  // The pop-out progress window closes when it has nothing to show, and only a click can open it again. The
  // queue keeps one entry there from its first observation to its last, so the window lasts the whole queue.
  // Each run in progress has its own entry; this one names an observation only while a single one is being reviewed.
  const summary = autoQueueSummary(items, imports.items, submittedIds(jobs));
  const only = lanes.length === 1 ? stage?.lanes.find(lane => lane.id === lanes[0].id) : undefined;
  const onlyJob = only ? browserJobs.find(job => job.id === only.id && job.controlledHere && !job.serverMode) : undefined;
  const reducing = Boolean(onlyJob && ["queued", "running"].includes(onlyJob.state));
  const step = only?.message && !reducing ? `${jobs.find(job => job.id === only.id)?.target ?? onlyJob?.target ?? lanes[0].name}: ${only.message}` : "";
  useKeepRunningTasks(owner && pending ? [{ id: "auto-queue", title: "Auto queue", percent: null,
    message: step || summary || "Working" }] : []);

  if (!userId) return null;
  return <>{lanes.map(item => <AutoLane key={item.id} item={item} userId={userId} connected={Boolean(user?.observerCode)} device={device} change={change}
    controlled={browserJobs.find(job => job.id === item.id && job.controlledHere && !job.serverMode)} account={jobs.find(job => job.id === item.id)} savedHere={stored.has(item.id)}
    onChanged={onChanged} acquire={acquire} startServer={startServer} opening={openingProgress[item.id]} />)}</>;
}

/** One observation the queue is working on: brings it into this browser, restores or retries it after a failure,
 *  and drives a hidden copy of its review until EXOTIC has started. Shows nothing. */
function AutoLane({ item: current, userId, connected, device, change, controlled, account, savedHere, onChanged, acquire, startServer, opening }: {
  item: AutoQueueItem; userId: string; connected: boolean; device: string | null; change: Change;
  /** The copy this tab controls, and the account's record. */
  controlled: (BrowserJob & { controlledHere?: true }) | undefined; account: JobRecord | undefined;
  /** This browser stores the observation's files. */
  savedHere: boolean;
  onChanged: (job: JobRecord) => void;
  acquire: (id: string) => Promise<BrowserWorkspace>;
  startServer: (job: JobRecord, selection: ReductionSelection) => Promise<unknown>;
  /** The measured copy into this browser, while it runs. */
  opening?: string;
}) {
  const id = current.id;
  const [held, setHeld] = useState<BrowserWorkspace | null>(null);
  const step = autoStep(current, controlled, account, savedHere, device);
  const stepKey = JSON.stringify(step);
  const reviewMessage = useAutoReviewMessage(id);
  // The review on screen takes its own steps where they can be watched; this lane drives a hidden copy otherwise.
  const hosted = useAutoHost() === id;
  const lane = useAutoLane(id);
  const [starting, setStarting] = useState(false);
  const acquiring = useRef(false);
  const restoring = useRef<"attempts" | "interruptions" | null>(null);
  // Bumped to ask again after the browser was busy with another calculation.
  const [restoreTry, setRestoreTry] = useState(0);
  const retrying = useRef(false);
  const reclaiming = useRef(false);

  const execution = current.execution, itemState = current.state, itemNote = current.note;
  const controlledState = controlled?.state;
  useEffect(() => {
    if (step.kind === "settle") {
      change(list => updateAutoItem(list, id, { state: step.state, note: step.state === "done" ? appendAutoNote(withoutStallNote(itemNote), step.note) : step.note ?? itemNote, bad: step.bad }));
      return;
    }
    if (step.kind === "again") {
      // A failed import or server run: the account starts it over. The observation goes back to waiting, so
      // the rest of the queue carries on while it is fetched and inspected again.
      if (retrying.current) return;
      retrying.current = true;
      void (async () => {
        try {
          const { job } = await readApiResponse<{ job?: JobRecord }>(await fetch(`/api/jobs/${id}/retry`, { method: "POST" }), "Could not retry this observation");
          if (job) onChanged(job);
          change(list => updateAutoItem(list, id, { state: "waiting", attempts: (list.find(item => item.id === id)?.attempts ?? 0) + 1, retriedAt: Date.now() }));
        } catch (reason) {
          // No answer at all (the connection dropped, or the page is being reloaded mid-request) says nothing about
          // the observation: it keeps its place and is asked for again after the pause. Only a refusal stops it.
          change(list => updateAutoItem(list, id, reason instanceof ApiResponseError ? { state: "failed", note: apiErrorMessage(reason, "Could not retry this observation") } : { state: "waiting", retriedAt: Date.now() }));
        } finally { retrying.current = false; }
      })();
      return;
    }
    if (step.kind === "fetch") {
      // Its frames expired while it waited. The night is downloaded from its archive again into the same
      // observation, which goes back to waiting while that runs. No room yet, or no answer, waits and asks again.
      if (retrying.current) return;
      retrying.current = true;
      void (async () => {
        try {
          const response = await fetch(`/api/jobs/${id}/inputs`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "restore" }) });
          const outcome = autoImportOutcome<JobRecord>(response.status, await response.json().catch(() => null));
          if (outcome.kind === "imported") onChanged(outcome.job);
          change(list => updateAutoItem(list, id, outcome.kind === "failed" ? { state: "failed", note: outcome.message } : { state: "waiting", retriedAt: Date.now(),
            ...(outcome.kind === "imported" ? { attempts: (list.find(item => item.id === id)?.attempts ?? 0) + 1 } : {}) }));
        } catch {
          change(list => updateAutoItem(list, id, { state: "waiting", retriedAt: Date.now() }));
        } finally { retrying.current = false; }
      })();
      return;
    }
    if (itemState === "waiting") change(list => updateAutoItem(list, id, { state: "working", note: withoutStallNote(itemNote) }));
    // A restored run has left its failed state: count the restore, so a run that keeps failing is given up on.
    const restored = restoring.current;
    if (restored && controlledState && controlledState !== "failed") {
      restoring.current = null;
      change(list => updateAutoItem(list, id, { [restored]: (list.find(item => item.id === id)?.[restored] ?? 0) + 1 }));
    }
    if (execution !== "browser") return;
    if (step.kind === "reclaim") {
      // A tab that closed, crashed or reloaded while opening this observation, or a browser that went silent, left
      // the account pointing at a copy nothing is working on. Release that assignment and open it here again.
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
          // No answer says nothing about the observation: it is asked for again after the pause. A refusal counts
          // as a try, and the queue gives up once the tries run out.
          change(list => updateAutoItem(list, id, reason instanceof ApiResponseError
            ? { state: "waiting", reclaims: counted(list), retriedAt: Date.now() } : { state: "waiting", retriedAt: Date.now() }));
        } finally { reclaiming.current = false; }
      })();
      return;
    }
    if (!held && !acquiring.current) {
      acquiring.current = true;
      void acquire(id).then(setHeld, reason => {
        if (reason instanceof ApiResponseError && reason.status === 413) {
          saveExecutionChoice(userId, id, "server");
          change(list => updateAutoItem(list, id, { execution: "server", note: "Too large for this browser. Run on the server." }));
        } else change(list => updateAutoItem(list, id, { state: "failed", note: apiErrorMessage(reason, "Could not open this observation") }));
      }).finally(() => { acquiring.current = false; });
    }
    if (step.kind === "restore" && held && !restoring.current) {
      restoring.current = step.count;
      void held.fetch(`/api/jobs/${id}/retry`, { method: "POST" }).then(response => readApiResponse(response, "Could not restore this observation"))
        .catch(reason => {
          // Busy with another calculation: that says nothing about this observation. Ask again shortly.
          if (reason instanceof ApiResponseError && reason.status === 409) {
            backgroundTimeout(() => { restoring.current = null; setRestoreTry(count => count + 1); }, 20_000);
            return;
          }
          change(list => updateAutoItem(list, id, { state: "failed", note: apiErrorMessage(reason, "Could not restore this observation") }));
        });
    }
    // `step` is compared by value through stepKey.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, userId, stepKey, itemState, itemNote, execution, controlledState, held, acquire, change, restoreTry]);

  const reviewJob = step.kind === "review" ? current.execution === "server" ? account : held ? controlled : undefined : undefined;
  const report = reviewJob?.sourceName.toLowerCase().endsWith(".txt");
  const reviewing = Boolean(reviewJob) && !report;
  useEffect(() => {
    // A report is refit, not reviewed frame by frame: leave it to its page.
    if (report) change(list => updateAutoItem(list, id, { state: "review", note: "Open this report to refit it." }));
  }, [id, report, change]);

  const message = step.kind === "wait" ? step.message : step.kind === "restore" ? step.count === "interruptions" ? "Restoring the interrupted run" : "Running it again after a failure" : step.kind === "again" ? "Trying again"
    : step.kind === "fetch" ? "Getting the data again"
    : step.kind === "review" && reviewMessage ? reviewMessage : step.kind === "open" ? autoOpeningMessage(opening) : "Opening";
  const percent = step.kind === "wait" || step.kind === "open" ? reductionProgress(message)?.percent ?? null : null;
  const headless = reviewing && !hosted;
  useEffect(() => {
    setAutoLaneStage(id, { id, message, percent, reviewing, headless });
  }, [id, message, percent, reviewing, headless]);
  useEffect(() => () => setAutoLaneStage(id, null), [id]);

  // Only one copy of a review takes steps. The stage says this hidden copy is the one before it mounts, and the
  // observation's page waits for the stage to say otherwise before taking them itself.
  if (!reviewJob || !headless || !lane?.reviewing || !lane.headless) return null;
  const receive = (status: AutoReviewStatus) => reportAutoReview(userId, id, status);
  const start = async (selection: ReductionSelection) => {
    setStarting(true);
    track(current.execution === "browser" ? "run_local" : "run_server");
    followJob(id, "run");
    try {
      if (current.execution === "browser") {
        if (!held) throw new Error("Observation workspace closed.");
        await readApiResponse(await held.fetch(`/api/jobs/${id}/run`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ selection }) }), "Could not start EXOTIC");
      } else await startServer(reviewJob, selection);
    } catch (error) { stopFollowing(id); track("start_error"); throw error; }
    finally { setStarting(false); }
  };
  const review = <ObservationSelection key={id} auto headless job={reviewJob} connected={connected} disabled={starting} onConnect={nothing} onStart={start} onAuto={receive} />;
  return <div hidden>{current.execution === "browser" && held
    ? <ExecutionContext value="browser"><ObservationFetchContext value={held.fetch}><ObservationLoadingContext value={held.message}>{review}</ObservationLoadingContext></ObservationFetchContext></ExecutionContext>
    : review}</div>;
}

/** Mounted beside an observation's review while it is on screen. */
export function AutoHost({ id }: { id: string }) {
  useEffect(() => { setAutoHost(id); return () => setAutoHost(null); }, [id]);
  return null;
}

/** Whether auto mode is taking this review's steps on the page itself, and the account whose queue it is. */
export function useAutoDriving(id: string) {
  const stage = useAutoStage();
  const hosted = useAutoHost() === id;
  const lane = stage?.lanes.find(entry => entry.id === id);
  return stage && lane?.reviewing && !lane.headless && hosted ? stage.userId : null;
}

/** One line for the queue: how many observations are running, waiting or stopped. Each observation's own
 *  row in Observations carries its progress. Away from that list the line names the one running and links there. */
/** The queue's banner above the observation list: overall progress, and what the queue is doing now or why
 *  it is waiting, so a queue that is importing or held never looks stuck. Each observation's own progress is
 *  in its row. */
export function AutoQueueStatus({ userId, jobs, away = false }: { userId?: string; jobs: JobRecord[]; away?: boolean }) {
  const { enabled } = useAutoMode();
  const { items, change } = useAutoQueue(userId);
  const { items: imports, change: changeImports } = useAutoImports(userId);
  const stage = useAutoStage();
  const updating = useSiteUpdating(), moving = useAutoMoving();
  if (!enabled || !userId) return null;
  const submitted = submittedIds(jobs);
  const summary = autoQueueSummary(items, imports, submitted);
  // Bad data is not offered again: the same frames fail the same way.
  const failed = items.some(item => item.state === "failed" && !item.bad) || imports.some(item => item.state === "failed");
  // The switch in the page heading already shows that auto mode is on; runs that succeeded show it in their rows.
  if (!items.some(item => item.state !== "done") && !imports.length) return null;
  const label = (job: JobRecord | undefined, fallback: string) => job?.target ?? job?.sourceName.replace(/\.(zip|tar|gz|fits?)$/i, "") ?? fallback;
  const working = new Set(items.filter(item => item.state === "working").map(item => item.id));
  // The bar covers the same runs as the line: one that was submitted has left Your reductions.
  const activity = autoActivity({ items: items.filter(item => item.state !== "done" || !submitted.has(item.id)), imports, updating, moving, elsewhere: Boolean(stage?.elsewhere),
    lanes: (stage?.lanes ?? []).map(lane => ({ name: label(jobs.find(job => job.id === lane.id), items.find(item => item.id === lane.id)?.name ?? "Observation"), message: lane.message, percent: lane.percent })),
    serverImports: jobs.filter(job => (job.state === "queued" || job.state === "running") && job.execution?.kind !== "local" && !working.has(job.id))
      .map(job => ({ name: label(job, "Dataset"), message: job.message })),
    importing: stage?.imports.importing ?? null, importNote: stage?.imports.note ?? null });
  const open = items.some(item => item.state === "waiting" || item.state === "working") || imports.some(item => item.state === "waiting");
  return <section className={`auto-banner${activity.active ? " auto-banner--active" : ""}`} role="status" aria-live="polite">
    <div className="auto-banner__head">
      {activity.active ? <LoaderCircle className="spin" aria-hidden="true" /> : <CheckCircle2 aria-hidden="true" />}
      <strong>Auto mode</strong><span>{summary}</span>
      <span className="auto-banner__actions">
        {away && <Link href="/observations" onClick={event => navigateInPlace(event, "/observations")}>Observations<NavigationProgress /></Link>}
        {open && !stage?.elsewhere && <ProgressWindowButton />}
        {failed && !away && <button type="button" className="secondary-button" onClick={() => { change(retryFailedAuto); changeImports(retryFailedImports); }}><RotateCcw aria-hidden="true" />Try failed again</button>}
      </span>
    </div>
    {activity.percent !== null && <span className="run-meter" role="progressbar" aria-label="Auto queue progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.floor(activity.percent)}><i style={{ width: `${activity.percent}%` }} /></span>}
    <small>{activity.line}</small>
  </section>;
}

const ARCHIVE_NAME: Record<AutoImportProvider, string> = ARCHIVE_NAMES;

const NONE: ReadonlySet<string> = new Set();
/** Observations the queue is about to run or is running. A failed one among them is being tried again, so its
 *  row in Observations stops saying failed as soon as it is back in the queue. */
export function useAutoRetrying(userId: string | undefined): ReadonlySet<string> {
  const { enabled } = useAutoMode();
  const { items } = useAutoQueue(userId);
  return useMemo(() => enabled ? new Set(items.filter(item => item.state === "waiting" || item.state === "working").map(item => item.id)) : NONE, [enabled, items]);
}

/** Observations this tab's queue is working on right now: opening, checking or running them. */
export function useAutoOpening(): ReadonlySet<string> {
  const stage = useAutoStage();
  return useMemo(() => stage?.lanes.length ? new Set(stage.lanes.map(lane => lane.id)) : NONE, [stage]);
}

/** Observations the queue closed because their data cannot give a light curve, with the short reason. */
export function useAutoBad(userId: string | undefined): ReadonlyMap<string, string> {
  const { items } = useAutoQueue(userId);
  return useMemo(() => new Map(items.flatMap(item => item.state === "failed" && item.bad ? [[item.id, item.bad] as const] : [])), [items]);
}

/** How many queued datasets have no observation yet, so the list is not called empty while it holds them. */
export function useAutoPickCount(userId: string | undefined) {
  const { enabled } = useAutoMode();
  const count = useAutoImports(userId).items.length;
  return enabled ? count : 0;
}

/** Queued archive datasets the server has not been asked for yet, as rows of the observation list. They are
 *  part of the queue like the observations below them; each becomes an observation when its turn comes. */
export function AutoPickRows({ userId }: { userId: string }) {
  const { enabled } = useAutoMode();
  const { items, change } = useAutoImports(userId);
  if (!enabled) return null;
  // Newest first, like the observations.
  return <>{[...items].reverse().map(item => <div key={item.key} className="observation-row observation-row--pick">
    <span className={`job-state job-state--${item.state === "failed" ? "failed" : "queued"}`}>{item.state === "failed" ? "not imported" : "queued"}</span>
    <div><strong>{item.name}</strong><small>{ARCHIVE_NAME[item.provider]}{item.night ? ` · ${item.night}` : ""}</small>
      {item.state === "failed" ? <small className="auto-queue-line auto-queue-line--stopped">{item.note}</small> : <small className="auto-queue-line">In the auto queue</small>}</div>
    <span>{item.frames ? `${item.frames} frames` : ""}</span><time>{new Date(item.addedAt).toLocaleDateString()}</time>
    <button type="button" className="observation-row__remove" aria-label={`Remove ${item.name}${item.night ? `, ${item.night},` : ""} from the queue`} title="Remove from the queue"
      onClick={() => change(list => removeAutoImport(list, item.key))}><X /></button>
  </div>)}</>;
}

/** An observation's place in the auto queue, shown in its row in Observations: waiting, what auto mode is
 *  doing to it now, or why auto mode stopped. Shows nothing for one that is not queued or has finished. */
export function AutoQueueRow({ userId, id, bad }: { userId: string; id: string; /** Why the observation's data is unusable, when its run failed for that. */ bad?: string | null }) {
  const { enabled } = useAutoMode();
  const { items } = useAutoQueue(userId);
  const stage = useAutoStage();
  const item = items.find(entry => entry.id === id);
  if (!item || item.state === "done" || !enabled && (item.state === "waiting" || item.state === "working")) return bad ? <small className="auto-queue-line auto-queue-line--stopped">{bad}</small> : null;
  const live = item.state === "working" ? stage?.lanes.find(lane => lane.id === id) ?? null : null;
  if (item.state === "waiting") return <small className="auto-queue-line">In the auto queue</small>;
  // One this tab's queue has started but is not on now waits for the runs beside it to finish.
  const held = !live && stage && !stage.elsewhere && stage.lanes.length > 0;
  if (item.state === "working") return <>
    <small className="auto-queue-line" role="status">Auto mode: {live?.message || (held ? "waiting for the runs ahead of it" : "running")}</small>
    {live && live.percent !== null && <span className="run-meter auto-queue-meter" role="progressbar" aria-label={live.message} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.floor(live.percent)}><i style={{ width: `${live.percent}%` }} /></span>}
  </>;
  // The row's own label already says "bad data"; this line gives the reason and EXOTIC's words.
  if (item.state === "failed" && item.bad) return <small className="auto-queue-line auto-queue-line--stopped">{item.bad}{item.note ? `: ${item.note}` : ""}</small>;
  return <small className="auto-queue-line auto-queue-line--stopped">{item.state === "review" ? "Needs review" : "Auto mode failed"}{item.note ? `: ${item.note}` : ""}</small>;
}

/** The switch at the top of Observations and New reduction. Turning it on also retries the observations that stopped. */
export function AutoModeSwitch({ userId }: { userId: string }) {
  const { enabled, setEnabled } = useAutoMode();
  const { change } = useAutoQueue(userId);
  return <label className="auto-switch"><input type="checkbox" role="switch" checked={enabled}
    onChange={event => { if (event.target.checked) change(retryStoppedAuto); setEnabled(event.target.checked); }} />Auto mode</label>;
}
