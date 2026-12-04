"use client";

import { useRef, useState } from "react";
import { Check, LoaderCircle, X } from "lucide-react";
import type { JobRecord } from "@/lib/jobs";
import { fitSnr } from "@/lib/fit-snr";
import { submittable, submitByDefault } from "@/lib/submit-all";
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

export function SubmitAll({ jobs, observerCode, onUpdated, onReconnect }: {
  jobs: readonly JobRecord[]; observerCode: string; onUpdated: (job: JobRecord) => void; onReconnect: () => void;
}) {
  const candidates = submittable(jobs);
  const [open, setOpen] = useState(false);
  const [queue, setQueue] = useState<JobRecord[]>([]);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [outcomes, setOutcomes] = useState<Record<string, Outcome>>({});
  const [running, setRunning] = useState(false);
  const [notice, setNotice] = useState("");
  // The step AAVSO's upload is on for the run being sent, as the single-run window shows it.
  const [progress, setProgress] = useState<{ id: string; attemptId?: string; detail: SubmissionServiceProgress } | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [stopped, setStopped] = useState(false);
  const stopping = useRef(false);
  if (!candidates.length && !open && !running) return null;

  const begin = () => {
    setQueue(candidates); setChosen(new Set(candidates.filter(submitByDefault).map(job => job.id)));
    setOutcomes({}); setNotice(""); setOpen(true);
  };
  const read = async (id: string) => {
    const response = await fetch(`/api/jobs/${id}`, { cache: "no-store", signal: AbortSignal.timeout(15_000) });
    return response.ok ? (await response.json() as { job: JobRecord }).job : null;
  };
  // A submission the request did not see finish keeps running on the server; wait for its recorded outcome.
  const settle = async (id: string) => {
    for (let checks = 0; checks < 72; checks++) {
      const job = await read(id).catch(() => null);
      if (job) { onUpdated(job); if (job.submission?.state !== "submitting") return job; }
      await pause(5000);
    }
    return null;
  };
  const submitOne = async (job: JobRecord): Promise<Outcome & { reconnect?: boolean }> => {
    let updated: JobRecord | null = null, error: string | undefined, reconnect = false;
    let watching = true, steps: string[] = [];
    const watch = async () => {
      while (watching) {
        await pause(1500);
        if (!watching) break;
        try {
          const response = await fetch(`/api/jobs/${job.id}/submit`, { cache: "no-store", signal: AbortSignal.timeout(15_000) });
          const payload = response.ok ? await response.json() as { job?: JobRecord; progress?: SubmissionServiceProgress } : null;
          if (payload?.progress?.completed?.length) steps = payload.progress.completed;
          if (watching && payload?.progress) setProgress({ id: job.id, attemptId: payload.job?.submission?.attemptId, detail: payload.progress });
        } catch { /* The next check reads it again. */ }
      }
    };
    void watch();
    try {
      const outcome = await send();
      return outcome.state === "submitted" || !steps.length ? outcome : { ...outcome, steps };
    } finally { watching = false; setProgress(null); }
    async function send(): Promise<Outcome & { reconnect?: boolean }> {
    try {
      const response = await fetch(`/api/jobs/${job.id}/submit`, {
        method: "POST", headers: { "Content-Type": "application/json" }, signal: AbortSignal.timeout(200_000),
        body: JSON.stringify({ consent: true, check: false, reportSha256: job.artifacts.find(artifact => artifact.kind === "report")?.sha256 }),
      });
      const payload = await response.json().catch(() => ({})) as { job?: JobRecord; error?: string; reconnect?: boolean };
      error = payload.error; reconnect = payload.reconnect === true;
      if (payload.job) { updated = payload.job; onUpdated(payload.job); }
      if (!payload.job && !response.ok) return { state: "failed", message: error ?? "AAVSO did not accept the request.", reconnect };
    } catch { /* The request timed out or the connection dropped; the server records the outcome. */ }
    if (!updated || updated.submission?.state === "submitting") updated = await settle(job.id);
    const state = updated?.submission?.state;
    if (state === "submitted") return { state: "submitted", message: updated?.submission?.message };
    if (state === "uncertain" || !updated || state === "submitting") return { state: "uncertain", message: updated?.submission?.message ?? "Outcome unconfirmed. Check AAVSO before retrying." };
    return { state: "failed", message: updated.submission?.message ?? error ?? "Not submitted.", reconnect };
    }
  };
  // Cancel stops the queue. The run being sent is cancelled too while AAVSO has not received it; after that it finishes.
  const cancellable = Boolean(progress?.detail.cancellable && progress.attemptId && progress.detail.attempt_id === progress.attemptId);
  const cancel = async () => {
    stopping.current = true; setStopped(true);
    if (!progress || !cancellable) { setNotice("The upload in progress can no longer be cancelled. The rest will not be sent."); return; }
    setCancelling(true); setNotice("");
    try {
      const response = await fetch(`/api/jobs/${progress.id}/submit`, { method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ attemptId: progress.attemptId }), signal: AbortSignal.timeout(20_000) });
      const payload = await response.json().catch(() => ({})) as { job?: JobRecord; error?: string };
      if (payload.job) onUpdated(payload.job);
      setNotice(response.ok ? "Cancelled. The rest were not sent." : payload.error ?? "Cancellation could not be confirmed. The rest will not be sent.");
    } catch { setNotice("Cancellation could not be confirmed. The rest will not be sent."); }
    finally { setCancelling(false); }
  };
  // The saved AAVSO login reconnects by itself, as it does before a single submission. Only a login
  // that needs the person (a password change, a verification step) stops the queue.
  const connect = async (jobId: string): Promise<boolean> => {
    for (let attempt = 0; attempt < 70 && !stopping.current; attempt++) {
      try {
        const response = await fetch("/api/aavso/connection", { cache: "no-store", signal: AbortSignal.timeout(15_000) });
        const connection = await response.json().catch(() => ({})) as { connected?: boolean; state?: string; percent?: number; message?: string };
        if (response.ok && connection.connected) return true;
        if (!response.ok || connection.state !== "connecting") return false;
        setProgress({ id: jobId, detail: { percent: connection.percent ?? 5, message: connection.message ?? "Reconnecting your saved AAVSO login…", active: true } });
      } catch { /* A dropped check is asked again. */ }
      await pause(3000);
    }
    return false;
  };
  const run = async () => {
    const selected = queue.filter(job => chosen.has(job.id));
    if (!selected.length) return;
    stopping.current = false; setStopped(false); setRunning(true); setNotice("");
    setOutcomes(Object.fromEntries(selected.map(job => [job.id, { state: "waiting" } as Outcome])));
    for (const job of selected) {
      if (stopping.current) break;
      setOutcomes(current => ({ ...current, [job.id]: { state: "submitting" } }));
      let outcome = await submitOne(job);
      // Nothing was sent when AAVSO asks for a sign-in. Reconnect the saved login and send this one again, once.
      if (outcome.reconnect && outcome.state === "failed" && await connect(job.id)) { setProgress(null); outcome = await submitOne(job); }
      setProgress(null);
      setOutcomes(current => ({ ...current, [job.id]: outcome }));
      if (outcome.reconnect) { setNotice("AAVSO needs you to sign in again. The remaining observations were not sent."); onReconnect(); break; }
      // An unconfirmed upload must be checked before anything else is sent under the same account.
      if (outcome.state === "uncertain") { setNotice("Stopped: one outcome is unconfirmed. Check it on AAVSO before sending the rest."); break; }
      await pause(2000);
    }
    setRunning(false);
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
          const step = outcome?.state === "submitting" && progress?.id === job.id ? progress.detail : null;
          return <li key={job.id}>
            <label><input type="checkbox" checked={chosen.has(job.id)} disabled={running || started}
              onChange={() => setChosen(current => { const next = new Set(current); if (!next.delete(job.id)) next.add(job.id); return next; })} />
              <span><strong>{job.target ?? job.sourceName}</strong><small>{detail(job)}</small>
                {(step?.completed ?? outcome?.steps)?.map(done => <small key={done}><Check aria-hidden="true" /> {done}</small>)}
                {outcome?.message && <small className={problem ? "star-error" : undefined}>{outcome.message}</small>}
                {problem && <small className="submit-all-links"><a href={observationPath(job.id)}>Open observation</a>
                  {/site|equipment|observing setup|account settings/i.test(outcome?.message ?? "") && <a href="https://apps.aavso.org/v2/accounts/settings/sites/" target="_blank" rel="noreferrer">Review AAVSO setup</a>}
                  <a href={supportUrl(job.id, "submission")}>Contact support</a></small>}</span></label>
            {outcome && <span className="submit-all-state" role="status">{outcome.state === "submitting" ? <><LoaderCircle className="spin" aria-hidden="true" />{step?.message ?? "Submitting"}</>
              : outcome.state === "submitted" ? <><Check aria-hidden="true" />Submitted</> : outcome.state === "waiting" ? "Waiting" : outcome.state === "uncertain" ? "Unconfirmed" : "Not submitted"}</span>}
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
