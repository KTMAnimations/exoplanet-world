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
import { backgroundTimeout } from "@/lib/background-timer";
import { holdReloadForWork } from "@/lib/reload-holds";

const observationPath = (id: string) => `/observations/${encodeURIComponent(id)}`;

type Outcome = { state: "waiting" | "submitting" | "submitted" | "failed" | "uncertain"; message?: string;
  //steps aavso finished before it stopped
  steps?: string[] };

function detail(job: JobRecord) {
  const quality = job.quality, snr = fitSnr(quality);
  return [job.observedAt?.slice(0, 10), job.telescope,
    typeof quality?.transitDepthPercent === "number" ? `Depth ${quality.transitDepthPercent}${typeof quality.transitDepthUncertaintyPercent === "number" ? ` ± ${quality.transitDepthUncertaintyPercent}` : ""} %` : null,
    snr !== null ? `SNR ${snr.toFixed(1)}` : null,
    quality?.transitOutsideFrames ? "Transit not placed in the frames" : null].filter(Boolean).join(" · ");
}

const pause = (milliseconds: number) => new Promise(resolve => setTimeout(resolve, milliseconds));
//how long trash stays red
export const DELETE_ARMED_MS = 3000;
//waits before sending again while aavso is down
export const AAVSO_RETRY_MS = [60_000, 120_000, 300_000, 600_000];
const clock = (at: number) => new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const later = (delay: number) => Date.now() + delay;

//single submission pipeline shared with submit all
export type SubmissionPipeline = {
  submit: (job: JobRecord) => Promise<void>;
  //submission or connection check under way
  busy: boolean;
  progress: SubmissionServiceProgress | null;
  error: string;
  //sign in window open
  connectOpen: boolean;
};

export function SubmitAll({ jobs, observerCode, onUpdated, pipeline, onDelete, slot }: {
  jobs: readonly JobRecord[]; observerCode: string; onUpdated: (job: JobRecord) => void; pipeline: SubmissionPipeline;
  //delete unticked run, mark archive data bad
  onDelete?: (job: JobRecord) => void;
  //where the button goes in dashboard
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
  //next try while aavso is down
  const [retryAt, setRetryAt] = useState<number | null>(null);
  const wake = useRef<(() => void) | null>(null);
  //unticked run awaiting second press to delete
  const [deleting, setDeleting] = useState<string | null>(null);
  //leaving observations hides list, sending continues
  const [shownIn, setShownIn] = useState(slot);
  if (shownIn !== slot) { setShownIn(slot); if (slot === null) setOpen(false); }
  const stopping = useRef(false);
  //queue reads current jobs, never stale copy
  const live = useRef({ jobs, pipeline });
  const receiptChanged = useRef<(() => void) | null>(null);
  useEffect(() => {
    live.current = { jobs, pipeline };
    receiptChanged.current?.();
  }, [jobs, pipeline]);
  useEffect(() => () => { stopping.current = true; receiptChanged.current = null; wake.current?.(); }, []);
  //a reload mid-queue stops sending
  useEffect(() => { holdReloadForWork("submit-all", running); return () => holdReloadForWork("submit-all", false); }, [running]);
  //trash goes grey without second press
  useEffect(() => {
    if (!deleting) return;
    const timer = setTimeout(() => setDeleting(null), DELETE_ARMED_MS);
    return () => clearTimeout(timer);
  }, [deleting]);
  //runs still saving to account get ticked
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
    //focus moves into list and returns
    const opener = document.activeElement as HTMLElement | null;
    dialog.current?.focus();
    //keep keys with dialog after focus loss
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
  //ticked, saved and both plots shown
  const selectable = (job: JobRecord) => !resultsUnsaved(job) && plotsShown(job, plots) === "ready";
  //rows show runs as page has them
  const rows = queue.map(job => jobs.find(item => item.id === job.id) ?? job);
  const selected = rows.filter(job => chosen.has(job.id) && selectable(job));
  //tickable unless it cannot be sent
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
    //receipts and outages both settle queue item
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
  //cancel stops queue and unsent run
  const cancellable = Boolean(progress?.cancellable && attemptId && progress.attempt_id === attemptId);
  const cancel = async () => {
    stopping.current = true; setStopped(true);
    if (wake.current) { wake.current(); setNotice("Cancelled. The rest were not sent."); return; }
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
  const wait = (delay: number) => new Promise<void>(resolve => {
    const clear = backgroundTimeout(() => { wake.current = null; resolve(); }, delay);
    wake.current = () => { clear(); wake.current = null; resolve(); };
  });
  const run = async () => {
    if (!selected.length) return;
    stopping.current = false; setStopped(false); setRunning(true); setNotice("");
    setOutcomes(Object.fromEntries(selected.map(job => [job.id, { state: "waiting" } as Outcome])));
    for (let index = 0, outages = 0; index < selected.length; index++) {
      const job = selected[index];
      if (stopping.current) break;
      setOutcomes(current => ({ ...current, [job.id]: { state: "submitting" } }));
      setSending(job.id);
      const outcome = await submitOne(job);
      setSending(null);
      //aavso down, resend same run later
      if (outcome.searchUnavailable && !stopping.current) {
        const delay = AAVSO_RETRY_MS[Math.min(outages++, AAVSO_RETRY_MS.length - 1)], at = later(delay);
        setOutcomes(current => ({ ...current, [job.id]: { state: "waiting" } }));
        setRetryAt(at); setNotice(`AAVSO is down. Trying again at ${clock(at)}.`);
        await wait(delay);
        setRetryAt(null);
        if (stopping.current) break;
        setNotice(""); index--;
        continue;
      }
      outages = 0;
      setOutcomes(current => ({ ...current, [job.id]: outcome }));
      if (outcome.review) { setNotice("An observation changed. The remaining observations were not sent."); break; }
      if (outcome.reconnect) { setNotice("AAVSO needs you to sign in again. The remaining observations were not sent."); break; }
      //check unconfirmed upload before sending more
      if (outcome.state === "uncertain") { setNotice("Stopped: one outcome is unconfirmed. Check it on AAVSO before sending the rest."); break; }
      //ordinary failures passed two idle checks
    }
    setSending(null); setRunning(false);
  };
  //closing hides window, queue keeps sending
  const close = () => setOpen(false);
  const keys = (event: React.KeyboardEvent<HTMLElement>) => {
    if (event.key === "Escape") { event.stopPropagation(); close(); return; }
    if (event.key !== "Tab") return;
    //tab stays inside dialog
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

  const button = running ? <button className="secondary-button" onClick={() => setOpen(true)}><LoaderCircle className="spin" aria-hidden="true" />{retryAt ? "Waiting for AAVSO" : <>Submitting {Math.min(Object.values(outcomes).filter(outcome => outcome.state !== "waiting").length, Object.keys(outcomes).length)} of {Object.keys(outcomes).length}</>}</button>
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
          //plots are for choosing before sending
          const review = !started && !resultsUnsaved(job);
          const archive = isArchiveSource(job.sourceName);
          //unticked runs deletable with second press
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
