"use client";

import { useRef, useState } from "react";
import { Check, LoaderCircle, X } from "lucide-react";
import type { JobRecord } from "@/lib/jobs";
import { fitSnr } from "@/lib/fit-snr";
import { submittable, submitByDefault } from "@/lib/submit-all";

type Outcome = { state: "waiting" | "submitting" | "submitted" | "failed" | "uncertain"; message?: string };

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
  const stopping = useRef(false);
  if (!candidates.length && !open) return null;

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
    if (state === "submitted") return { state: "submitted" };
    if (state === "uncertain" || !updated || state === "submitting") return { state: "uncertain", message: updated?.submission?.message ?? "Outcome unconfirmed. Check AAVSO before retrying." };
    return { state: "failed", message: updated.submission?.message ?? error ?? "Not submitted.", reconnect };
  };
  const run = async () => {
    const selected = queue.filter(job => chosen.has(job.id));
    if (!selected.length) return;
    stopping.current = false; setRunning(true); setNotice("");
    setOutcomes(Object.fromEntries(selected.map(job => [job.id, { state: "waiting" } as Outcome])));
    for (const job of selected) {
      if (stopping.current) break;
      setOutcomes(current => ({ ...current, [job.id]: { state: "submitting" } }));
      const outcome = await submitOne(job);
      setOutcomes(current => ({ ...current, [job.id]: outcome }));
      if (outcome.reconnect) { setNotice("AAVSO needs you to sign in again. The remaining observations were not sent."); onReconnect(); break; }
      // An unconfirmed upload must be checked before anything else is sent under the same account.
      if (outcome.state === "uncertain") { setNotice("Stopped: one outcome is unconfirmed. Check it on AAVSO before sending the rest."); break; }
      await pause(2000);
    }
    setRunning(false);
  };
  const close = () => { if (!running) setOpen(false); };
  const sent = Object.values(outcomes).filter(outcome => outcome.state === "submitted").length;
  const started = Object.keys(outcomes).length > 0;

  return <>
    <button className="secondary-button" onClick={begin}>Submit all ({candidates.length})</button>
    {open && <div className="modal-layer" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) close(); }}>
      <section className="modal submit-all" role="dialog" aria-modal="true" aria-label="Submit observations to AAVSO">
        <button className="modal-close" onClick={close} disabled={running} aria-label="Close"><X /></button>
        <h2>Submit to AAVSO</h2>
        <p>Observer {observerCode} · sent one at a time{started ? ` · ${sent} submitted` : ""}</p>
        <ul className="submit-all-list">{queue.map(job => {
          const outcome = outcomes[job.id];
          return <li key={job.id}>
            <label><input type="checkbox" checked={chosen.has(job.id)} disabled={running || started}
              onChange={() => setChosen(current => { const next = new Set(current); if (!next.delete(job.id)) next.add(job.id); return next; })} />
              <span><strong>{job.target ?? job.sourceName}</strong><small>{detail(job)}</small>
                {outcome?.message && <small className={outcome.state === "failed" || outcome.state === "uncertain" ? "star-error" : undefined}>{outcome.message}</small>}</span></label>
            {outcome && <span className="submit-all-state" role="status">{outcome.state === "submitting" ? <><LoaderCircle className="spin" aria-hidden="true" />Submitting</>
              : outcome.state === "submitted" ? <><Check aria-hidden="true" />Submitted</> : outcome.state === "waiting" ? "Waiting" : outcome.state === "uncertain" ? "Unconfirmed" : "Not submitted"}</span>}
          </li>;
        })}</ul>
        {notice && <p className="field-note field-note--error" role="alert">{notice}</p>}
        <div className="modal-actions">
          {running ? <button className="secondary-button" onClick={() => { stopping.current = true; setNotice("Stopping after the current observation."); }}>Stop after this one</button>
            : <button className="secondary-button" onClick={close}>{started ? "Close" : "Cancel"}</button>}
          {!started && <button className="primary-button" disabled={!chosen.size} onClick={() => void run()}>Submit {chosen.size} to AAVSO</button>}
        </div>
      </section>
    </div>}
  </>;
}
