"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import type { BrowserJob, BrowserWorkspace } from "../../services/browser_runner/client";
import { ExecutionContext, ObservationFetchContext, ObservationLoadingContext } from "@/lib/execution-context";
import { ApiResponseError, apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { followJob, stopFollowing, track } from "@/lib/activity-client";
import type { JobRecord } from "@/lib/jobs";
import type { ReductionSelection } from "@/lib/reduction-selection";
import { reductionProgress } from "@/lib/reduction-progress";
import { saveExecutionChoice } from "@/lib/reduction-execution";
import { autoCandidate, autoQueueCounts, autoReady, autoStep, currentAutoItem, enqueueAuto, reconcileAuto, retryStoppedAuto, updateAutoItem, type AutoFacts, type AutoQueueItem } from "@/lib/auto-queue";
import { setAutoStage, useAutoMode, useAutoQueue, useAutoStage } from "@/lib/auto-mode";
import { NavigationProgress } from "@/components/navigation-progress";
import type { AutoReviewStatus } from "./auto-review";

const ObservationSelection = dynamic(() => import("./observation-selection").then(module => module.ObservationSelection), { loading: () => null });

const addNote = (existing: string | undefined, note: string | undefined) => !note || existing?.includes(note) ? existing : existing ? `${existing} · ${note}` : note;
const nothing = () => {};

/** Runs the auto queue: one observation at a time, through the same opening, review and EXOTIC run a person
 *  would take. It lives in the dashboard layout so the queue keeps going on any page. Shows nothing. */
export function AutoQueueRunner({ user, jobs, browserJobs, visible, loaded, openId, executionFor, acquire, release, startServer }: {
  user: { id: string; observerCode: string | null } | null;
  /** The account's records. */
  jobs: JobRecord[];
  /** This browser's copies. Only one this tab controls reports live progress. */
  browserJobs: (BrowserJob & { controlledHere?: true })[];
  /** The observations as the Observations page lists them. */
  visible: JobRecord[];
  /** Both lists above have been read, so an observation missing from them is gone. */
  loaded: boolean;
  /** The observation whose page is open. A person may be reviewing it, so the queue does not start on it. */
  openId?: string;
  /** Where an observation already in the list would run. */
  executionFor: (job: JobRecord) => "browser" | "server";
  acquire: (id: string) => Promise<BrowserWorkspace>;
  release: (id: string) => void;
  startServer: (job: JobRecord, selection: ReductionSelection) => Promise<unknown>;
}) {
  const { enabled } = useAutoMode();
  const userId = user?.id;
  const { items, change } = useAutoQueue(userId);
  const stage = useAutoStage();
  const pending = enabled && items.some(item => item.state === "waiting" || item.state === "working");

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
    && (stored.has(job.id) || jobs.some(account => account.id === job.id)) && autoCandidate(job, stored.has(job.id)))
    .sort((left, right) => Date.parse(left.createdAt) - Date.parse(right.createdAt) || left.id.localeCompare(right.id)) : [];
  const candidateKey = candidates.map(job => job.id).join();
  const settled = loaded ? reconcileAuto(items, facts) : items;
  const stale = settled !== items;
  useEffect(() => {
    if (!loaded || !enabled || !(stale || candidateKey)) return;
    change(list => candidates.reduce((queue, job) => enqueueAuto(queue, { id: job.id, name: job.target ?? job.sourceName, execution: executionFor(job) }), reconcileAuto(list, facts)));
    // The lists are compared through `stale` and `candidateKey`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, enabled, stale, candidateKey, change]);

  const current = owner ? currentAutoItem(items, item => autoReady(item, facts(item.id)), openId) : null;
  const id = current?.id;
  const controlled = id ? browserJobs.find(job => job.id === id && job.controlledHere && !job.serverMode) : undefined;
  const account = id ? jobs.find(job => job.id === id) : undefined;
  const savedHere = Boolean(id && stored.has(id));
  const [workspace, setWorkspace] = useState<{ id: string; client: BrowserWorkspace } | null>(null);
  const held = workspace && workspace.id === id ? workspace.client : null;
  const step = current ? autoStep(current, controlled, account, savedHere) : null;
  const stepKey = JSON.stringify(step);
  const [reviewNote, setReviewNote] = useState<{ id: string; message: string } | null>(null);
  const [starting, setStarting] = useState<string | null>(null);
  const acquiring = useRef<string | null>(null);
  const restoring = useRef<string | null>(null);

  const execution = current?.execution, itemState = current?.state, itemNote = current?.note, retried = current?.retried;
  const controlledState = controlled?.state;
  useEffect(() => {
    if (!id || !userId || !step) return;
    if (step.kind === "settle") {
      change(list => updateAutoItem(list, id, { state: step.state, note: step.state === "done" ? addNote(itemNote, step.note) : step.note ?? itemNote }));
      return;
    }
    if (itemState === "waiting") change(list => updateAutoItem(list, id, { state: "working" }));
    // A restored run has left its interrupted state: do not restore it a second time.
    if (restoring.current === id && !retried && controlledState && controlledState !== "failed") change(list => updateAutoItem(list, id, { retried: true }));
    if (execution !== "browser") return;
    if (!held && acquiring.current !== id) {
      acquiring.current = id;
      void acquire(id).then(client => setWorkspace({ id, client }), reason => {
        if (reason instanceof ApiResponseError && reason.status === 413) {
          saveExecutionChoice(userId, id, "server");
          change(list => updateAutoItem(list, id, { execution: "server", note: "Too large for this browser. Run on the server." }));
        } else change(list => updateAutoItem(list, id, { state: "failed", note: apiErrorMessage(reason, "Could not open this observation") }));
      }).finally(() => { if (acquiring.current === id) acquiring.current = null; });
    }
    if (step.kind === "restore" && held && restoring.current !== id) {
      restoring.current = id;
      void held.fetch(`/api/jobs/${id}/retry`, { method: "POST" }).then(response => readApiResponse(response, "Could not restore this observation"))
        .catch(reason => change(list => updateAutoItem(list, id, { state: "failed", note: apiErrorMessage(reason, "Could not restore this observation") })));
    }
    // `step` is compared by value through stepKey.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, userId, stepKey, itemState, itemNote, retried, execution, controlledState, held, acquire, change]);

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

  const message = !current || !step ? "" : step.kind === "wait" ? step.message : step.kind === "restore" ? "Restoring the interrupted run"
    : step.kind === "review" && reviewNote && reviewNote.id === id ? reviewNote.message : "Opening";
  const percent = step?.kind === "wait" ? reductionProgress(step.message)?.percent ?? null : null;
  const elsewhere = hold === "elsewhere";
  useEffect(() => {
    setAutoStage(userId && enabled ? { userId, id: id ?? null, message, percent, reviewing, elsewhere } : null);
  }, [userId, enabled, id, message, percent, reviewing, elsewhere]);
  useEffect(() => () => setAutoStage(null), []);

  const receive = (status: AutoReviewStatus) => {
    if (!id) return;
    if (status.state === "blocked") { change(list => updateAutoItem(list, id, { state: "review", note: status.message })); return; }
    setReviewNote(previous => previous?.id === id && previous.message === status.message ? previous : { id, message: status.message });
    const note = status.note;
    if (note) change(list => updateAutoItem(list, id, { note: addNote(list.find(item => item.id === id)?.note, note) }));
  };

  // The observation's own page stops offering the review before this copy starts taking its steps.
  if (!current || !id || !reviewJob || !reviewing || !stage?.reviewing || stage.id !== id) return null;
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
  const review = <ObservationSelection key={id} auto job={reviewJob} connected={Boolean(user?.observerCode)} disabled={starting === id} onConnect={nothing} onStart={start} onAuto={receive} />;
  return <div hidden>{current.execution === "browser" && held
    ? <ExecutionContext value="browser"><ObservationFetchContext value={held.fetch}><ObservationLoadingContext value={held.message}>{review}</ObservationLoadingContext></ObservationFetchContext></ExecutionContext>
    : review}</div>;
}

const queueSummary = (items: AutoQueueItem[]) => {
  const counts = autoQueueCounts(items);
  return ([[counts.working, "running"], [counts.waiting, "waiting"], [counts.review, counts.review === 1 ? "needs review" : "need review"], [counts.failed, "failed"]] as const)
    .filter(([count]) => count).map(([count, label]) => `${count} ${label}`).join(" · ");
};

/** One line for the queue: how many observations are running, waiting or stopped. Each observation's own
 *  row in Observations carries its progress. Away from that list the line names the one running and links there. */
export function AutoQueueStatus({ userId, jobs, away = false }: { userId?: string; jobs: JobRecord[]; away?: boolean }) {
  const { enabled } = useAutoMode();
  const { items } = useAutoQueue(userId);
  const stage = useAutoStage();
  if (!enabled || !userId) return null;
  const summary = queueSummary(items);
  if (!summary) return away ? <p className="auto-queue-note" role="status">Auto mode is on. Datasets you add are queued and run one at a time.</p> : null;
  const running = away ? items.find(item => item.state === "working" && stage?.id === item.id) : undefined;
  const name = running && (jobs.find(job => job.id === running.id)?.target ?? running.name);
  return <p className="auto-queue-note" role="status">Auto queue: {summary}{running && stage?.message ? ` · ${name}: ${stage.message}` : ""}
    {stage?.elsewhere ? " · Running in another tab." : ""}{away && <> <Link href="/observations">Observations<NavigationProgress /></Link></>}</p>;
}

/** An observation's place in the auto queue, shown in its row in Observations: waiting, what auto mode is
 *  doing to it now, or why auto mode stopped. Shows nothing for one that is not queued or has finished. */
export function AutoQueueRow({ userId, id }: { userId: string; id: string }) {
  const { enabled } = useAutoMode();
  const { items } = useAutoQueue(userId);
  const stage = useAutoStage();
  const item = items.find(entry => entry.id === id);
  if (!item || item.state === "done" || !enabled && (item.state === "waiting" || item.state === "working")) return null;
  const live = item.state === "working" && stage?.id === id ? stage : null;
  if (item.state === "waiting") return <small className="auto-queue-line">In the auto queue</small>;
  if (item.state === "working") return <>
    <small className="auto-queue-line" role="status">Auto mode: {live?.message || "running"}{item.note ? ` · ${item.note}` : ""}</small>
    {live && live.percent !== null && <span className="run-meter auto-queue-meter" role="progressbar" aria-label={live.message} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.floor(live.percent)}><i style={{ width: `${live.percent}%` }} /></span>}
  </>;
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
