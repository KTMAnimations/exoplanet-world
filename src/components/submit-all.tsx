"use client";

import { useEffect, useRef, useState } from "react";
import { Check, LoaderCircle, X } from "lucide-react";
import type { JobRecord } from "@/lib/jobs";
import { fitSnr } from "@/lib/fit-snr";
import { resultsUnsaved, submittable, submitByDefault } from "@/lib/submit-all";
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

/** The page's single-submission pipeline: the same connection check, upload, progress and outcome handling
 * as pressing Submit on one observation. Submit all only chains it. */
export type SubmissionPipeline = {
  submit: (job: JobRecord) => Promise<void>;
  /** A submission or its connection check is under way. */
  busy: boolean;
  progress: SubmissionServiceProgress | null;
  error: string;
  /** The sign-in window is open: the saved login could not reconnect by itself. */
  connectOpen: boolean;
};

export function SubmitAll({ jobs, observerCode, onUpdated, pipeline }: {
  jobs: readonly JobRecord[]; observerCode: string; onUpdated: (job: JobRecord) => void; pipeline: SubmissionPipeline;
}) {
  const candidates = submittable(jobs);
  const [open, setOpen] = useState(false);
  const [queue, setQueue] = useState<JobRecord[]>([]);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [outcomes, setOutcomes] = useState<Record<string, Outcome>>({});
  const [running, setRunning] = useState(false);
  const [notice, setNotice] = useState("");
  const [sending, setSending] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [stopped, setStopped] = useState(false);
  const stopping = useRef(false);
  // The queue outlives many renders. It reads the page's current jobs and pipeline, never a stale copy.
  const live = useRef({ jobs, pipeline });
  const receiptChanged = useRef<(() => void) | null>(null);
  useEffect(() => {
    live.current = { jobs, pipeline };
    receiptChanged.current?.();
  }, [jobs, pipeline]);
  useEffect(() => () => { stopping.current = true; receiptChanged.current = null; }, []);
  if (!candidates.length && !open && !running) return null;

  const begin = () => {
    setQueue(candidates); setChosen(new Set(candidates.filter(job => submitByDefault(job) && !resultsUnsaved(job)).map(job => job.id)));
    setOutcomes({}); setNotice(""); setOpen(true);
  };
  const idle = async (limit: number) => {
    for (let waited = 0, quiet = 0; waited < limit; waited += 500) {
      if (stopping.current) return false;
      quiet = live.current.pipeline.busy ? 0 : quiet + 1;
      if (quiet >= 2) return true;
      await pause(500);
    }
    return false;
  };
  const submitOne = async (job: JobRecord, previousConfirmed: boolean): Promise<Outcome & { reconnect?: boolean; review?: boolean; searchUnavailable?: boolean }> => {
    const latest = () => live.current.jobs.find(item => item.id === job.id);
    const before = latest()?.submission?.attemptedAt ?? "";
    let steps: string[] = [];
    const ready = (previousConfirmed && !live.current.pipeline.busy) || await idle(120_000);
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
    const selected = queue.filter(job => chosen.has(job.id));
    if (!selected.length) return;
    stopping.current = false; setStopped(false); setRunning(true); setNotice("");
    setOutcomes(Object.fromEntries(selected.map(job => [job.id, { state: "waiting" } as Outcome])));
    let previousConfirmed = false;
    for (const job of selected) {
      if (stopping.current) break;
      setOutcomes(current => ({ ...current, [job.id]: { state: "submitting" } }));
      setSending(job.id);
      const outcome = await submitOne(job, previousConfirmed);
      previousConfirmed = outcome.state === "submitted";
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
      // Confirmed receipts already pass through the next job's idle check.
      if (outcome.state === "failed" && !stopping.current && job !== selected.at(-1)) await pause(1000);
    }
    setSending(null); setRunning(false);
  };
  // Closing only hides the window; the queue keeps sending and the button reopens it.
  const close = () => setOpen(false);
  const sent = Object.values(outcomes).filter(outcome => outcome.state === "submitted").length;
  const started = Object.keys(outcomes).length > 0;

  return <>
    {running ? <button className="secondary-button" onClick={() => setOpen(true)}><LoaderCircle className="spin" aria-hidden="true" />Submitting {Math.min(Object.values(outcomes).filter(outcome => outcome.state !== "waiting").length, Object.keys(outcomes).length)} of {Object.keys(outcomes).length}</button>
      : <button className="secondary-button" onClick={begin}>Submit all ({candidates.length})</button>}
    {open && <div className="modal-layer" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) close(); }}>
      <section className="modal submit-all" role="dialog" aria-modal="true" aria-label="Submit observations to AAVSO">
        <button className="modal-close" onClick={close} aria-label="Close"><X /></button>
        <h2>Submit to AAVSO</h2>
        <p>Observer {observerCode}{started ? ` · ${sent} submitted` : ""}</p>
        <ul className="submit-all-list">{queue.map(job => {
          const outcome = outcomes[job.id];
          const problem = outcome?.state === "failed" || outcome?.state === "uncertain";
          const step = outcome?.state === "submitting" && sending === job.id ? progress : null;
          return <li key={job.id}>
            <label><input type="checkbox" checked={chosen.has(job.id)} disabled={running || started || resultsUnsaved(job)}
              onChange={() => setChosen(current => { const next = new Set(current); if (!next.delete(job.id)) next.add(job.id); return next; })} />
              <span><strong>{job.target ?? job.sourceName}</strong><small>{detail(job)}</small>
                {!outcome && resultsUnsaved(job) && <small className="star-error">Its results are not saved to your account yet. <a href={observationPath(job.id)}>Open the observation</a> to save them, then submit.</small>}
                {(step?.completed ?? outcome?.steps)?.map(done => <small key={done}><Check aria-hidden="true" /> {done}</small>)}
                {outcome?.message && <small className={problem ? "star-error" : undefined}>{outcome.message}</small>}
                {problem && <small className="submit-all-links"><a href={observationPath(job.id)}>Open observation</a>
                  {/site|equipment|observing setup|account settings/i.test(outcome?.message ?? "") && <a href="https://apps.aavso.org/v2/accounts/settings/sites/" target="_blank" rel="noreferrer">Review AAVSO setup</a>}
                  <a href={supportUrl(job.id, "submission")}>Contact support</a></small>}</span></label>
            {outcome && <span className="submit-all-state" role="status">{outcome.state === "submitting" ? <><LoaderCircle className="spin" aria-hidden="true" />{step?.message ?? "Submitting"}</>
              : outcome.state === "submitted" ? <><Check aria-hidden="true" />Submitted</> : outcome.state === "waiting" ? (running ? "Waiting" : "Not sent") : outcome.state === "uncertain" ? "Unconfirmed" : "Not submitted"}</span>}
          </li>;
        })}</ul>
        {notice && <p className="field-note field-note--error" role="alert">{notice}</p>}
        <div className="modal-actions">
          {running ? <button className="secondary-button" disabled={cancelling || stopped && !cancellable} onClick={() => void cancel()}>{cancelling ? "Cancelling…" : "Cancel"}</button>
            : <button className="secondary-button" onClick={close}>{started ? "Close" : "Cancel"}</button>}
          {!started && <button className="primary-button" disabled={!chosen.size} onClick={() => void run()}>Submit {chosen.size} to AAVSO</button>}
        </div>
      </section>
    </div>}
  </>;
}
