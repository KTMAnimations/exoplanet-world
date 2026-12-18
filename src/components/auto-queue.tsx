"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { RotateCcw, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { BrowserJob, BrowserWorkspace } from "../../services/browser_runner/client";
import { ExecutionContext, ObservationFetchContext, ObservationLoadingContext } from "@/lib/execution-context";
import { ApiResponseError, apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { followJob, stopFollowing, track } from "@/lib/activity-client";
import type { JobRecord } from "@/lib/jobs";
import type { ReductionSelection } from "@/lib/reduction-selection";
import { reductionProgress } from "@/lib/reduction-progress";
import { saveExecutionChoice } from "@/lib/reduction-execution";
import { AUTO_IMPORT_AHEAD, AUTO_IMPORT_ENDPOINT, appendAutoNote, autoCandidate, autoImportOutcome, autoQueueCounts, autoReady, autoStep, currentAutoItem, enqueueAuto, retryFailedAuto, retryFailedImports, reconcileAuto, removeAutoImport, retryStoppedAuto,
  settleAutoImport, updateAutoItem, type AutoFacts, type AutoImport, type AutoImportProvider, type AutoQueueItem } from "@/lib/auto-queue";
import { backgroundTimeout } from "@/lib/background-timer";
import { noteAutoImported, reportAutoReview, useBrowserDevice, setAutoHost, setAutoStage, useAutoHost, useAutoImports, useAutoMode, useAutoQueue, useAutoReviewMessage, useAutoStage, useSiteUpdating } from "@/lib/auto-mode";
import { ProgressWindowButton, useKeepRunningTasks } from "./keep-running";
import { NavigationProgress } from "@/components/navigation-progress";
import type { AutoReviewStatus } from "./auto-review";

const ObservationSelection = dynamic(() => import("./observation-selection").then(module => module.ObservationSelection), { loading: () => null });

const nothing = () => {};

/** Runs the auto queue: one observation at a time, through the same opening, review and EXOTIC run a person
 *  would take. It lives in the dashboard layout so the queue keeps going on any page. Shows nothing. */
export function AutoQueueRunner({ user, jobs, browserJobs, visible, loaded, executionFor, onImported, onChanged, acquire, release, startServer }: {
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
  const now = Date.now();
  const settled = loaded ? reconcileAuto(items, facts, now, device) : items;
  const stale = settled !== items;
  useEffect(() => {
    if (!loaded || !enabled || !(stale || candidateKey)) return;
    change(list => candidates.reduce((queue, job) => enqueueAuto(queue, { id: job.id, name: job.target ?? job.sourceName, execution: executionFor(job) }), reconcileAuto(list, facts, Date.now(), device)));
    // The lists are compared through `stale` and `candidateKey`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, enabled, stale, candidateKey, change]);

  // Datasets picked from the archives are imported one request at a time, and only a few ahead of the
  // observation being run. The server refuses more than a handful of waiting imports; this never asks for more.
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
    void (async () => {
      try {
        const response = await fetch(AUTO_IMPORT_ENDPOINT[item.provider], { method: "POST", headers: { "Content-Type": "application/json" }, signal: AbortSignal.timeout(120_000),
          body: JSON.stringify({ runId: item.runId, confirmImport: false, ...(item.query === undefined ? {} : { query: item.query }) }) });
        const text = await response.text();
        let body: unknown = text;
        try { body = JSON.parse(text); } catch { /* A plain-text refusal. */ }
        const outcome = autoImportOutcome<JobRecord>(response.status, body);
        if (outcome.kind === "imported") { if (userId) noteAutoImported(userId, item.key, outcome.job.id); onImported(outcome.job); }
        else if (outcome.kind === "later") importAfter.current = Date.now() + 30_000;
        changeImports(list => settleAutoImport(list, item.key, outcome));
      } catch {
        // The connection dropped. The dataset keeps its place.
        importAfter.current = Date.now() + 30_000;
        changeImports(list => settleAutoImport(list, item.key, { kind: "later", message: "Could not reach the server to start this import." }));
      } finally { importing.current = false; setImportTick(tick => tick + 1); }
    })();
    // `nextImport` is followed through its key; `onImported` is the dashboard's current handler.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [owner, enabled, loaded, importKey, ahead, importTick, changeImports]);

  // While a deployment waits for running work to finish, the observation in hand carries on and no other is begun.
  const updating = useSiteUpdating();
  const next = owner ? currentAutoItem(items, item => autoReady(item, facts(item.id), device, now)) : null;
  const current = next && updating && next.state === "waiting" ? null : next;
  const id = current?.id;
  const controlled = id ? browserJobs.find(job => job.id === id && job.controlledHere && !job.serverMode) : undefined;
  const account = id ? jobs.find(job => job.id === id) : undefined;
  const savedHere = Boolean(id && stored.has(id));
  const [workspace, setWorkspace] = useState<{ id: string; client: BrowserWorkspace } | null>(null);
  const held = workspace && workspace.id === id ? workspace.client : null;
  const step = current ? autoStep(current, controlled, account, savedHere, device) : null;
  const stepKey = JSON.stringify(step);
  const reviewMessage = useAutoReviewMessage(id);
  // The review on screen takes its own steps where they can be watched; this runner drives a hidden copy otherwise.
  const hosted = useAutoHost() === id;
  const [starting, setStarting] = useState<string | null>(null);
  const acquiring = useRef<string | null>(null);
  const restoring = useRef<{ id: string; count: "attempts" | "interruptions" } | null>(null);
  const retrying = useRef<string | null>(null);
  const reclaiming = useRef<string | null>(null);

  const execution = current?.execution, itemState = current?.state, itemNote = current?.note;
  const controlledState = controlled?.state;
  useEffect(() => {
    if (!id || !userId || !step) return;
    if (step.kind === "settle") {
      change(list => updateAutoItem(list, id, { state: step.state, note: step.state === "done" ? appendAutoNote(itemNote, step.note) : step.note ?? itemNote, bad: step.bad }));
      return;
    }
    if (step.kind === "again") {
      // A failed import or server run: the account starts it over. The observation goes back to waiting, so
      // the rest of the queue carries on while it is fetched and inspected again.
      if (retrying.current === id) return;
      retrying.current = id;
      void (async () => {
        try {
          const { job } = await readApiResponse<{ job?: JobRecord }>(await fetch(`/api/jobs/${id}/retry`, { method: "POST" }), "Could not retry this observation");
          if (job) onChanged(job);
          change(list => updateAutoItem(list, id, { state: "waiting", attempts: (list.find(item => item.id === id)?.attempts ?? 0) + 1, retriedAt: Date.now() }));
        } catch (reason) {
          // No answer at all (the connection dropped, or the page is being reloaded mid-request) says nothing about
          // the observation: it keeps its place and is asked for again after the pause. Only a refusal stops it.
          change(list => updateAutoItem(list, id, reason instanceof ApiResponseError ? { state: "failed", note: apiErrorMessage(reason, "Could not retry this observation") } : { state: "waiting", retriedAt: Date.now() }));
        } finally { if (retrying.current === id) retrying.current = null; }
      })();
      return;
    }
    if (itemState === "waiting") change(list => updateAutoItem(list, id, { state: "working" }));
    // A restored run has left its failed state: count the restore, so a run that keeps failing is given up on.
    const restored = restoring.current;
    if (restored?.id === id && controlledState && controlledState !== "failed") {
      restoring.current = null;
      change(list => updateAutoItem(list, id, { [restored.count]: (list.find(item => item.id === id)?.[restored.count] ?? 0) + 1 }));
    }
    if (execution !== "browser") return;
    if (step.kind === "reclaim") {
      // A tab that closed or crashed while opening this observation left the account pointing at a copy this
      // browser no longer has. Nothing else holds it, so release that assignment and open it again.
      if (reclaiming.current === id) return;
      reclaiming.current = id;
      void (async () => {
        try {
          const response = await fetch(`/api/jobs/${id}/execution`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ execution: "server", attempt: step.attempt }) });
          if (response.status === 409 && (await response.clone().json().catch(() => null))?.sourceRequired) {
            change(list => updateAutoItem(list, id, { state: "review", reclaimed: true, note: "The copy in this browser was lost and the account has no other. Add the data again." }));
            return;
          }
          const { job } = await readApiResponse<{ job: JobRecord }>(response, "Could not open this observation again");
          onChanged(job);
          change(list => updateAutoItem(list, id, { reclaimed: true }));
        } catch (reason) {
          change(list => updateAutoItem(list, id, { state: "review", reclaimed: true, note: apiErrorMessage(reason, "Could not open this observation again") }));
        } finally { if (reclaiming.current === id) reclaiming.current = null; }
      })();
      return;
    }
    if (!held && acquiring.current !== id) {
      acquiring.current = id;
      void acquire(id).then(client => setWorkspace({ id, client }), reason => {
        if (reason instanceof ApiResponseError && reason.status === 413) {
          saveExecutionChoice(userId, id, "server");
          change(list => updateAutoItem(list, id, { execution: "server", note: "Too large for this browser. Run on the server." }));
        } else change(list => updateAutoItem(list, id, { state: "failed", note: apiErrorMessage(reason, "Could not open this observation") }));
      }).finally(() => { if (acquiring.current === id) acquiring.current = null; });
    }
    if (step.kind === "restore" && held && restoring.current?.id !== id) {
      restoring.current = { id, count: step.count };
      void held.fetch(`/api/jobs/${id}/retry`, { method: "POST" }).then(response => readApiResponse(response, "Could not restore this observation"))
        .catch(reason => change(list => updateAutoItem(list, id, { state: "failed", note: apiErrorMessage(reason, "Could not restore this observation") })));
    }
    // `step` is compared by value through stepKey.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, userId, stepKey, itemState, itemNote, execution, controlledState, held, acquire, change]);

  // A settled observation gives its worker and memory back before the next one starts. One whose results
  // have not reached the account keeps its workspace, which goes on retrying the save.
  const released = useRef(new Set<string>());
  useEffect(() => {
    for (const item of items) {
      if (item.state === "waiting" || item.state === "working") { released.current.delete(item.id); continue; }
      if (released.current.has(item.id)) continue;
      const local = browserJobs.find(job => job.id === item.id && job.controlledHere);
      if (local?.state === "succeeded" && !local.synced) continue;
      released.current.add(item.id);
      release(item.id);
    }
  }, [items, browserJobs, release]);
  const settledWorkspace = Boolean(workspace && !items.some(item => item.id === workspace.id && (item.state === "waiting" || item.state === "working")));
  useEffect(() => {
    if (!settledWorkspace) return;
    void Promise.resolve().then(() => setWorkspace(null));
  }, [settledWorkspace]);

  const reviewJob = current && step?.kind === "review" ? current.execution === "server" ? account : held ? controlled : undefined : undefined;
  const report = reviewJob?.sourceName.toLowerCase().endsWith(".txt");
  const reviewing = Boolean(reviewJob) && !report;
  useEffect(() => {
    // A report is refit, not reviewed frame by frame: leave it to its page.
    if (id && report) change(list => updateAutoItem(list, id, { state: "review", note: "Open this report to refit it." }));
  }, [id, report, change]);

  const message = !current || !step ? "" : step.kind === "wait" ? step.message : step.kind === "restore" ? step.count === "interruptions" ? "Restoring the interrupted run" : "Running it again after a failure" : step.kind === "again" ? "Trying again"
    : step.kind === "review" && reviewMessage ? reviewMessage : "Opening";
  const percent = step?.kind === "wait" ? reductionProgress(step.message)?.percent ?? null : null;
  const elsewhere = hold === "elsewhere";
  const headless = reviewing && !hosted;
  useEffect(() => {
    setAutoStage(userId && enabled ? { userId, id: id ?? null, message, percent, reviewing, headless, elsewhere } : null);
  }, [userId, enabled, id, message, percent, reviewing, headless, elsewhere]);
  useEffect(() => () => setAutoStage(null), []);

  // The pop-out progress window closes when it has nothing to show, and only a click can open it again. The
  // queue keeps one entry there from its first observation to its last, so the window lasts the whole queue.
  const summary = queueSummary(items, imports.items);
  const reducing = Boolean(controlled && ["queued", "running"].includes(controlled.state));
  useKeepRunningTasks(owner && pending ? [{ id: "auto-queue", title: "Auto queue", percent: null,
    message: `${summary}${current && message && !reducing ? ` · ${account?.target ?? controlled?.target ?? current.name}: ${message}` : ""}` }] : []);

  const receive = (status: AutoReviewStatus) => { if (userId && id) reportAutoReview(userId, id, status); };

  // Only one copy of a review takes steps. The stage says this hidden copy is the one before it mounts, and the
  // observation's page waits for the stage to say otherwise before taking them itself.
  if (!current || !id || !reviewJob || !headless || !stage?.reviewing || !stage.headless || stage.id !== id) return null;
  const start = async (selection: ReductionSelection) => {
    setStarting(id);
    track(current.execution === "browser" ? "run_local" : "run_server");
    followJob(id, "run");
    try {
      if (current.execution === "browser") {
        if (!held) throw new Error("Observation workspace closed.");
        await readApiResponse(await held.fetch(`/api/jobs/${id}/run`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ selection }) }), "Could not start EXOTIC");
      } else await startServer(reviewJob, selection);
    } catch (error) { stopFollowing(id); track("start_error"); throw error; }
    finally { setStarting(null); }
  };
  const review = <ObservationSelection key={id} auto headless job={reviewJob} connected={Boolean(user?.observerCode)} disabled={starting === id} onConnect={nothing} onStart={start} onAuto={receive} />;
  return <div hidden>{current.execution === "browser" && held
    ? <ExecutionContext value="browser"><ObservationFetchContext value={held.fetch}><ObservationLoadingContext value={held.message}>{review}</ObservationLoadingContext></ObservationFetchContext></ExecutionContext>
    : review}</div>;
}

function queueSummary(items: AutoQueueItem[], imports: AutoImport[]) {
  const counts = autoQueueCounts(items);
  // A dataset not imported yet is in the queue like any other: it waits its turn.
  const toImport = imports.filter(item => item.state === "waiting").length, notImported = imports.length - toImport;
  return ([[counts.working, "running"], [counts.waiting + toImport, "waiting"], [counts.review, counts.review === 1 ? "needs review" : "need review"], [counts.failed, "failed"],
    [counts.bad, "bad data"], [notImported, "not imported"]] as const).filter(([count]) => count).map(([count, label]) => `${count} ${label}`).join(" · ");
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
  return stage && stage.reviewing && stage.id === id && !stage.headless && hosted ? stage.userId : null;
}

/** One line for the queue: how many observations are running, waiting or stopped. Each observation's own
 *  row in Observations carries its progress. Away from that list the line names the one running and links there. */
export function AutoQueueStatus({ userId, jobs, away = false }: { userId?: string; jobs: JobRecord[]; away?: boolean }) {
  const { enabled } = useAutoMode();
  const { items, change } = useAutoQueue(userId);
  const { items: imports, change: changeImports } = useAutoImports(userId);
  const stage = useAutoStage();
  if (!enabled || !userId) return null;
  const summary = queueSummary(items, imports);
  // Bad data is not offered again: the same frames fail the same way.
  const failed = items.some(item => item.state === "failed" && !item.bad) || imports.some(item => item.state === "failed");
  if (!summary) return away ? <p className="auto-queue-note" role="status">Auto mode is on.</p> : null;
  const running = away ? items.find(item => item.state === "working" && stage?.id === item.id) : undefined;
  const name = running && (jobs.find(job => job.id === running.id)?.target ?? running.name);
  return <p className="auto-queue-note" role="status">Auto queue: {summary}{running && stage?.message ? ` · ${name}: ${stage.message}` : ""}
    {stage?.elsewhere ? " · Running in another tab." : ""}{away && <> <Link href="/observations">Observations<NavigationProgress /></Link></>}
    {(items.some(item => item.state === "waiting" || item.state === "working") || imports.some(item => item.state === "waiting")) && !stage?.elsewhere && <> <ProgressWindowButton /></>}
    {failed && !away && <> <button type="button" className="secondary-button" onClick={() => { change(retryFailedAuto); changeImports(retryFailedImports); }}><RotateCcw aria-hidden="true" />Try failed again</button></>}</p>;
}

const ARCHIVE_NAME: Record<AutoImportProvider, string> = { microobservatory: "MicroObservatory", lco: "Las Cumbres Observatory", liverpool: "Liverpool Telescope" };

const NONE: ReadonlySet<string> = new Set();
/** Observations the queue is about to run or is running. A failed one among them is being tried again, so its
 *  row in Observations stops saying failed as soon as it is back in the queue. */
export function useAutoRetrying(userId: string | undefined): ReadonlySet<string> {
  const { enabled } = useAutoMode();
  const { items } = useAutoQueue(userId);
  return useMemo(() => enabled ? new Set(items.filter(item => item.state === "waiting" || item.state === "working").map(item => item.id)) : NONE, [enabled, items]);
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
  const live = item.state === "working" && stage?.id === id ? stage : null;
  if (item.state === "waiting") return <small className="auto-queue-line">In the auto queue</small>;
  if (item.state === "working") return <>
    <small className="auto-queue-line" role="status">Auto mode: {live?.message || "running"}{item.note ? ` · ${item.note}` : ""}</small>
    {live && live.percent !== null && <span className="run-meter auto-queue-meter" role="progressbar" aria-label={live.message} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.floor(live.percent)}><i style={{ width: `${live.percent}%` }} /></span>}
  </>;
  // The row's own label already says "bad data"; this line gives the reason and EXOTIC's words.
  if (item.state === "failed" && item.bad) return <small className="auto-queue-line auto-queue-line--stopped">{item.bad}{item.note ? `: ${item.note}` : ""}</small>;
  return <small className="auto-queue-line auto-queue-line--stopped">{item.state === "review" ? "Needs review" : "Auto mode failed"}{item.note ? `: ${item.note}` : ""}</small>;
}

/** Settings: the admin token unlocks the switch in this browser; auto mode starts off. */
export function AutoModeSettings({ userId }: { userId: string }) {
  const { unlocked, enabled, setEnabled, setUnlocked } = useAutoMode();
  const { change } = useAutoQueue(userId);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const unlock = async () => {
    setBusy(true); setMessage("");
    try {
      const response = await fetch("/api/admin-token", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token }) });
      await readApiResponse(response, "Could not check the admin token");
      setUnlocked(true); setToken("");
    } catch (error) { setMessage(apiErrorMessage(error, "Could not check the admin token")); }
    finally { setBusy(false); }
  };
  return <section className="settings-section" aria-labelledby="auto-mode-heading">
    <header className="settings-section-heading"><h2 id="auto-mode-heading">Auto mode</h2></header>
    {unlocked ? <>
      <label className="settings-toggle"><input type="checkbox" checked={enabled} onChange={event => { if (event.target.checked) change(retryStoppedAuto); setEnabled(event.target.checked); }} /> Run every observation without review</label>
      <p className="settings-note">Observations that have their data and have not been run are queued, and so is each dataset you add. One at a time, each has its flagged frames excluded, keeps the plate-solved target and the suggested comparison stars, has every confirmation ticked, and runs EXOTIC. Nothing is submitted. Keep this tab open. Switching this on again retries the ones that stopped.</p>
      <div className="settings-account-actions"><button className="text-button" onClick={() => setUnlocked(false)}>Lock auto mode</button></div>
    </> : <form className="settings-key-form" onSubmit={event => { event.preventDefault(); void unlock(); }}>
      <label>Admin token<input type="password" autoComplete="off" value={token} onChange={event => setToken(event.target.value)} disabled={busy} /></label>
      <div className="settings-account-actions"><button className="secondary-button" disabled={busy || !token}>{busy ? "Checking…" : "Unlock"}</button></div>
    </form>}
    {message && <p role="alert" className="field-note field-note--error">{message}</p>}
  </section>;
}
