"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ArrowUpRight, Check, LoaderCircle, Trash2, X } from "lucide-react";
import type { JobRecord } from "@/lib/jobs";
import { isArchiveSource } from "@/lib/archive-providers";
import { fitSnr } from "@/lib/fit-snr";
import { plotKey, plotsShown, resultsUnsaved, reviewPlots, submittable, type PlotStatus } from "@/lib/submit-all";
import { ResultPlot } from "@/components/result-plot";
import type { SubmissionServiceProgress } from "@/lib/submission";
import { supportUrl } from "@/lib/support";

const observationPath = (id: string) => `/observations/${encodeURIComponent(id)}`;

type Outcome = { state: "waiting" | "submitting" | "submitted" | "failed" | "uncertain"; message?: string;
  /** The steps AAVSO's upload finished before it stopped, shown with a failure. */
  steps?: string[] };

function detail(job: JobRecord) {
  const quality = job.quality, snr = fitSnr(quality);
  return [job.observedAt?.slice(0, 10), job.telescope,
    typeof quality?.transitDepthPercent === "number" ? `Depth ${quality.transitDepthPercent}${typeof quality.transitDepthUncertaintyPercent === "number" ? ` ± ${quality.transitDepthUncertaintyPercent}` : ""} %` : null,
    snr !== null ? `SNR ${snr.toFixed(1)}` : null,
    quality?.transitOutsideFrames ? "Transit not placed in the frames" : null].filter(Boolean).join(" · ");
}

const pause = (milliseconds: number) => new Promise(resolve => setTimeout(resolve, milliseconds));
/** How long a pressed trash stays red waiting for the second press that deletes. */
export const DELETE_ARMED_MS = 3000;

/** The page's single-submission pipeline: the same connection check, upload, progress and outcome handling
 * as pressing Submit on one observation. Submit all only chains it, and only for the runs ticked in its review list:
 * nothing is sent when the button is pressed, and a run whose plots are not on screen cannot be ticked. */
export type SubmissionPipeline = {
  submit: (job: JobRecord) => Promise<void>;
  /** A submission or its connection check is under way. */
  busy: boolean;
  progress: SubmissionServiceProgress | null;
  error: string;
  /** The sign-in window is open: the saved login could not reconnect by itself. */
  connectOpen: boolean;
};

export function SubmitAll({ jobs, observerCode, onUpdated, pipeline, onDelete, slot }: {
  jobs: readonly JobRecord[]; observerCode: string; onUpdated: (job: JobRecord) => void; pipeline: SubmissionPipeline;
  /** Deletes a run left unticked in the review list. An archive import's dataset is marked as bad as well. */
  onDelete?: (job: JobRecord) => void;
  /** Where the button goes when the queue is mounted with the dashboard: the Observations page head, or null
   *  while another page is open. The queue keeps sending either way. Left out, the button is drawn in place. */
  slot?: HTMLElement | null;
}) {
  const candidates = submittable(jobs);
  const [open, setOpen] = useState(false);
  const [queue, setQueue] = useState<JobRecord[]>([]);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [plots, setPlots] = useState<Record<string, PlotStatus>>({});
  const [outcomes, setOutcomes] = useState<Record<string, Outcome>>({});
  const [running, setRunning] = useState(false);
  const [notice, setNotice] = useState("");
  const [sending, setSending] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [stopped, setStopped] = useState(false);
  /** The unticked run whose deletion is waiting for a second press. Its results cannot be brought back. */
  const [deleting, setDeleting] = useState<string | null>(null);
  // Leaving Observations hides the list, as closing it does. Sending carries on.
  const [shownIn, setShownIn] = useState(slot);
  if (shownIn !== slot) { setShownIn(slot); if (slot === null) setOpen(false); }
  const stopping = useRef(false);
  // The queue outlives many renders. It reads the page's current jobs and pipeline, never a stale copy.
  const live = useRef({ jobs, pipeline });
  const receiptChanged = useRef<(() => void) | null>(null);
  useEffect(() => {
    live.current = { jobs, pipeline };
    receiptChanged.current?.();
  }, [jobs, pipeline]);
  useEffect(() => () => { stopping.current = true; receiptChanged.current = null; }, []);
  // A trash pressed once goes back to grey if the second press does not follow.
  useEffect(() => {
    if (!deleting) return;
    const timer = setTimeout(() => setDeleting(null), DELETE_ARMED_MS);
    return () => clearTimeout(timer);
  }, [deleting]);
  // Runs still saving to the account when the list opened. This browser saves them by itself; each is ticked once it lands.
  const saving = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!open || Object.keys(outcomes).length || !saving.current.size) return;
    const landed = queue.map(job => jobs.find(item => item.id === job.id) ?? job)
      .filter(job => saving.current.has(job.id) && !resultsUnsaved(job)).map(job => job.id);
    if (!landed.length) return;
    landed.forEach(id => saving.current.delete(id));
    setChosen(current => new Set([...current, ...landed]));
  }, [jobs, open, queue, outcomes]);
  const dialog = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (!open) return;
    // Keyboard focus moves into the list and returns to the button that opened it.
    const opener = document.activeElement as HTMLElement | null;
    dialog.current?.focus();
    // A focused control can leave the page (Submit, Retry plot). The next key still belongs to this dialog.
    const recover = (event: KeyboardEvent) => {
      if (document.activeElement && document.activeElement !== document.body) return;
      if (event.key === "Escape") setOpen(false); else dialog.current?.focus();
    };
    document.addEventListener("keydown", recover, true);
    return () => { document.removeEventListener("keydown", recover, true); opener?.focus?.(); };
  }, [open]);
  if (!candidates.length && !open && !running) return null;

  const begin = () => {
    setQueue(candidates); setChosen(new Set(candidates.filter(job => !resultsUnsaved(job)).map(job => job.id)));
    saving.current = new Set(candidates.filter(resultsUnsaved).map(job => job.id));
    setPlots({}); setOutcomes({}); setNotice(""); setDeleting(null); setOpen(true);
  };
  const remove = (job: JobRecord) => {
    onDelete?.(job);
    setDeleting(null);
    setChosen(current => { const next = new Set(current); next.delete(job.id); return next; });
    const rest = queue.filter(item => item.id !== job.id);
    setQueue(rest);
    if (!rest.length) setOpen(false);
  };
  const plotStatus = (key: string, status: PlotStatus) => setPlots(current => current[key] === status ? current : { ...current, [key]: status });
  /** Ticked, saved to the account, and both plots on screen. Only these are sent. */
  const selectable = (job: JobRecord) => !resultsUnsaved(job) && plotsShown(job, plots) === "ready";
  // Rows show each run as the page has it now, so a save that lands while the list is open shows at once.
  const rows = queue.map(job => jobs.find(item => item.id === job.id) ?? job);
  const selected = rows.filter(job => chosen.has(job.id) && selectable(job));
  /** A run can be ticked or unticked unless it cannot be sent at all. Its tick shows while its plots load. */
  const choosable = (job: JobRecord) => !resultsUnsaved(job) && plotsShown(job, plots) !== "unavailable";
  const loadingPlots = rows.some(job => chosen.has(job.id) && choosable(job) && !selectable(job));
  const idle = async (limit: number) => {
    for (let waited = 0, quiet = 0; waited < limit; waited += 500) {
      if (stopping.current) return false;
      quiet = live.current.pipeline.busy ? 0 : quiet + 1;
      if (quiet >= 2) return true;
      await pause(500);
    }
    return false;
  };
  const submitOne = async (job: JobRecord): Promise<Outcome & { reconnect?: boolean; review?: boolean; searchUnavailable?: boolean }> => {
    const latest = () => live.current.jobs.find(item => item.id === job.id);
    const before = latest()?.submission?.attemptedAt ?? "";
    let steps: string[] = [];
    const ready = !live.current.pipeline.busy || await idle(120_000);
    if (stopping.current) return { state: "failed", message: "Cancelled before submitting." };
    if (!ready) return { state: "failed", message: "Another submission is still running. Not sent." };
    const candidate = latest();
    const reportHash = (item: JobRecord) => item.artifacts.find(file => file.kind === "report")?.sha256;
    if (!candidate || !submittable([candidate]).length || resultsUnsaved(candidate) || reportHash(job) !== reportHash(candidate)) {
      return { state: "failed", review: true, message: "The observation changed. Review it before submitting." };
    }
    await live.current.pipeline.submit(candidate);
    // Receipts and confirmed search outages both settle this queue item.
    const settled = () => {
      const result = latest()?.submission;
      return result && (result.attemptedAt ?? "") !== before
        && (result.state === "submitted" || (result.state === "failed" && result.searchUnavailable));
    };
    for (let waited = 0, quiet = 0; waited < 420_000; waited += 500) {
      if (!settled()) await new Promise<void>(resolve => {
        const finish = () => {
          clearTimeout(timer);
          receiptChanged.current = null;
          resolve();
        };
        const timer = setTimeout(finish, 500);
        receiptChanged.current = () => { if (settled()) finish(); };
      });
      const { jobs: now, pipeline: current } = live.current;
      if (current.progress?.completed?.length) steps = current.progress.completed;
      const submission = now.find(item => item.id === job.id)?.submission;
      const fresh = Boolean(submission && (submission.attemptedAt ?? "") !== before);
      if (fresh && submission!.state === "submitted") return { state: "submitted", message: submission!.message };
      if (fresh && submission!.state === "failed" && submission!.searchUnavailable) {
        return { state: "failed", message: submission!.message, searchUnavailable: true, steps };
      }
      quiet = current.busy || submission?.state === "submitting" ? 0 : quiet + 1;
      if (quiet < 2) continue;
      const detail = steps.length ? { steps } : {};
      if (fresh && submission!.state === "uncertain") return { state: "uncertain", message: submission!.message, ...detail };
      if (fresh && submission!.state === "failed") return { state: "failed", message: submission!.message, reconnect: current.connectOpen, ...detail };
      return { state: "failed", message: current.connectOpen ? "AAVSO needs you to sign in." : current.error || "Not submitted.", reconnect: current.connectOpen, ...detail };
    }
    return { state: "uncertain", message: "Outcome unconfirmed. Check AAVSO before retrying.", ...(steps.length ? { steps } : {}) };
  };
  const progress = sending ? pipeline.progress : null;
  const attemptId = sending ? jobs.find(job => job.id === sending)?.submission?.attemptId : undefined;
  // Cancel stops the queue. The run being sent is cancelled too while AAVSO has not received it; after that it finishes.
  const cancellable = Boolean(progress?.cancellable && attemptId && progress.attempt_id === attemptId);
  const cancel = async () => {
    stopping.current = true; setStopped(true);
    if (!sending || !cancellable) { setNotice("The upload in progress can no longer be cancelled. The rest will not be sent."); return; }
    setCancelling(true); setNotice("");
    try {
      const response = await fetch(`/api/jobs/${sending}/submit`, { method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ attemptId }), signal: AbortSignal.timeout(20_000) });
      const payload = await response.json().catch(() => ({})) as { job?: JobRecord; error?: string };
      if (payload.job) onUpdated(payload.job);
      setNotice(response.ok ? "Cancelled. The rest were not sent." : payload.error ?? "Cancellation could not be confirmed. The rest will not be sent.");
    } catch { setNotice("Cancellation could not be confirmed. The rest will not be sent."); }
    finally { setCancelling(false); }
  };
  const run = async () => {
    if (!selected.length) return;
    stopping.current = false; setStopped(false); setRunning(true); setNotice("");
    setOutcomes(Object.fromEntries(selected.map(job => [job.id, { state: "waiting" } as Outcome])));
    for (const job of selected) {
      if (stopping.current) break;
      setOutcomes(current => ({ ...current, [job.id]: { state: "submitting" } }));
      setSending(job.id);
      const outcome = await submitOne(job);
      setSending(null);
      setOutcomes(current => ({ ...current, [job.id]: outcome }));
      if (outcome.searchUnavailable) {
        if (job !== selected.at(-1)) setNotice("AAVSO search is unavailable. The remaining observations were not sent.");
        break;
      }
      if (outcome.review) { setNotice("An observation changed. The remaining observations were not sent."); break; }
      if (outcome.reconnect) { setNotice("AAVSO needs you to sign in again. The remaining observations were not sent."); break; }
      // An unconfirmed upload must be checked before anything else is sent under the same account.
      if (outcome.state === "uncertain") { setNotice("Stopped: one outcome is unconfirmed. Check it on AAVSO before sending the rest."); break; }
      // Ordinary failures already passed two idle checks inside submitOne.
    }
    setSending(null); setRunning(false);
  };
  // Closing only hides the window; the queue keeps sending and the button reopens it.
  const close = () => setOpen(false);
  const keys = (event: React.KeyboardEvent<HTMLElement>) => {
    if (event.key === "Escape") { event.stopPropagation(); close(); return; }
    if (event.key !== "Tab") return;
    // Tab stays inside the dialog.
    const stops = Array.from(event.currentTarget.querySelectorAll<HTMLElement>("a[href], button:not(:disabled), input:not(:disabled)"))
      .filter(stop => stop.getClientRects().length);
    const first = stops[0], last = stops.at(-1), active = document.activeElement;
    if (!first || !last) { event.preventDefault(); return; }
    if (event.shiftKey ? active === first || active === event.currentTarget : active === last) {
      event.preventDefault(); (event.shiftKey ? last : first).focus();
    }
  };
  const sent = Object.values(outcomes).filter(outcome => outcome.state === "submitted").length;
  const started = Object.keys(outcomes).length > 0;

  const button = running ? <button className="secondary-button" onClick={() => setOpen(true)}><LoaderCircle className="spin" aria-hidden="true" />Submitting {Math.min(Object.values(outcomes).filter(outcome => outcome.state !== "waiting").length, Object.keys(outcomes).length)} of {Object.keys(outcomes).length}</button>
    : <button className="secondary-button" onClick={begin}>Submit all ({candidates.length})</button>;
  return <>
    {slot === undefined ? button : slot ? createPortal(button, slot) : null}
    {open && <div className="modal-layer" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) close(); }}>
      <section className="modal submit-all" role="dialog" aria-modal="true" aria-labelledby="submit-all-title" tabIndex={-1} ref={dialog} onKeyDown={keys}>
        <button className="modal-close" onClick={close} aria-label="Close"><X /></button>
        <h2 id="submit-all-title">{started ? "Submit to AAVSO" : "Review before submitting"}</h2>
        <p>Observer {observerCode}{started ? ` · ${sent} submitted` : ""}</p>
        <ul className="submit-all-list">{rows.map(job => {
          const outcome = outcomes[job.id];
          const problem = outcome?.state === "failed" || outcome?.state === "uncertain";
          const step = outcome?.state === "submitting" && sending === job.id ? progress : null;
          const name = job.target ?? job.sourceName;
          // The plots are for choosing. Once sending starts the rows show progress only.
          const review = !started && !resultsUnsaved(job);
          const archive = isArchiveSource(job.sourceName);
          // A run the person has unticked can be deleted from here. Deleting takes a second press.
          const removable = review && !running && Boolean(onDelete) && !(chosen.has(job.id) && choosable(job));
          return <li key={job.id}>
            <label><input type="checkbox" checked={chosen.has(job.id) && choosable(job)} disabled={running || started || !choosable(job)}
              onChange={() => setChosen(current => { const next = new Set(current); if (!next.delete(job.id)) next.add(job.id); return next; })} />
              <span><strong>{name}</strong><small>{detail(job)}</small>
                {!outcome && resultsUnsaved(job) && <small><LoaderCircle className="spin" aria-hidden="true" /> Saving results to your account{(job as JobRecord & { syncError?: string }).syncError ? `. Last try: ${(job as JobRecord & { syncError?: string }).syncError}` : ""}</small>}
                {(step?.completed ?? outcome?.steps)?.map(done => <small key={done}><Check aria-hidden="true" /> {done}</small>)}
                {outcome?.message && <small className={problem ? "star-error" : undefined}>{outcome.message}</small>}
                {problem && <small className="submit-all-links"><Link href={observationPath(job.id)}>Open observation</Link>
                  {/site|equipment|observing setup|account settings/i.test(outcome?.message ?? "") && <a href="https://apps.aavso.org/v2/accounts/settings/sites/" target="_blank" rel="noreferrer">Review AAVSO setup</a>}
                  <a href={supportUrl(job.id, "submission")}>Contact support</a></small>}</span></label>
            {outcome && <span className="submit-all-state" role="status">{outcome.state === "submitting" ? <><LoaderCircle className="spin" aria-hidden="true" />{step?.message ?? "Submitting"}</>
              : outcome.state === "submitted" ? <><Check aria-hidden="true" />Submitted</> : outcome.state === "waiting" ? (running ? "Waiting" : "Not sent") : outcome.state === "uncertain" ? "Unconfirmed" : "Not submitted"}</span>}
            {removable && <button type="button" className={`observation-row__remove observation-row__remove--delete${deleting === job.id ? " observation-row__remove--armed" : ""}`}
                aria-label={`Delete ${name}`} title={`${deleting === job.id ? "Press again to delete" : "Delete"}${archive ? " and mark as bad data" : ""}`}
                onClick={() => deleting === job.id ? remove(job) : setDeleting(job.id)}><Trash2 aria-hidden="true" /></button>}
            {review && <div className="submit-all-plots">
              {reviewPlots(job).map(plot => <div key={plot.key}>{plot.url
                ? <ResultPlot key={plot.url} url={plot.url} label={plot.label} target={name} thumbnail onStatus={status => plotStatus(plotKey(job, plot), status)} />
                : <div className="plot-missing">No {plot.label.toLowerCase()} in this run</div>}</div>)}
              {plotsShown(job, plots) === "unavailable" && <small className="star-error">A plot could not be shown. Submit this run from its results page.</small>}
              <a href={observationPath(job.id)} target="_blank" rel="noreferrer">Open results <ArrowUpRight aria-hidden="true" /></a>
            </div>}
          </li>;
        })}</ul>
        {notice && <p className="field-note field-note--error" role="alert">{notice}</p>}
        <div className="modal-actions">
          {running ? <button className="secondary-button" disabled={cancelling || stopped && !cancellable} onClick={() => void cancel()}>{cancelling ? "Cancelling…" : "Cancel"}</button>
            : <button className="secondary-button" onClick={close}>{started ? "Close" : "Cancel"}</button>}
          {!started && <button className="primary-button" disabled={!selected.length || loadingPlots} onClick={() => void run()}>{loadingPlots ? "Loading plots…" : `Submit ${selected.length} to AAVSO`}</button>}
        </div>
      </section>
    </div>}
  </>;
}
