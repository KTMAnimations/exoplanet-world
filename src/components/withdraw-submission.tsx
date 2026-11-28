"use client";

import { useEffect, useId, useRef, useState } from "react";
import { LoaderCircle, Trash2 } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import type { JobRecord } from "@/lib/jobs";

/** Sent on the window with the updated observation after its AAVSO record is withdrawn. */
export const JOB_UPDATED = "exoplanet-world:job-updated";

function Confirmation({ target, busy, error, onCancel, onWithdraw }: { target: string; busy: boolean; error: string; onCancel: () => void; onWithdraw: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null), cancel = useRef<HTMLButtonElement>(null);
  const id = useId();
  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    element.showModal(); cancel.current?.focus();
    return () => { element.close(); if (previous?.isConnected) previous.focus({ preventScroll: true }); };
  }, []);
  return <dialog ref={dialog} className="modal frame-review-confirmation" aria-labelledby={`${id}-title`} aria-describedby={`${id}-description`}
    onCancel={event => { event.preventDefault(); if (!busy) onCancel(); }}>
    <h2 id={`${id}-title`}>Withdraw {target} from AAVSO?</h2>
    <p id={`${id}-description`}>This deletes the record from AAVSO’s Exoplanet Database. Your reduction and downloads stay here, and you can submit it again.</p>
    {error && <p className="star-error" role="alert">{error}</p>}
    <div className="modal-actions"><button ref={cancel} className="secondary-button" disabled={busy} onClick={onCancel}>Cancel</button><button className="primary-button danger-button" disabled={busy} onClick={onWithdraw}>{busy ? <LoaderCircle size={15} className="spin" /> : <Trash2 size={15} />}{busy ? "Withdrawing…" : "Withdraw"}</button></div>
  </dialog>;
}

export function WithdrawSubmission({ job }: { job: JobRecord }) {
  const [open, setOpen] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const withdraw = async () => {
    setBusy(true); setError("");
    try {
      const response = await fetch(`/api/jobs/${encodeURIComponent(job.id)}/withdraw`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirm: true }), signal: AbortSignal.timeout(185_000) });
      const payload = await readApiResponse<{ job?: JobRecord }>(response, "Could not withdraw this submission");
      if (!payload.job) throw new Error("Could not withdraw this submission.");
      setOpen(false);
      window.dispatchEvent(new CustomEvent(JOB_UPDATED, { detail: payload.job }));
    } catch (cause) { setError(apiErrorMessage(cause, "Could not withdraw this submission")); }
    finally { setBusy(false); }
  };
  return <>
    <button className="text-button submission-record" onClick={() => { setError(""); setOpen(true); }}>Withdraw from AAVSO</button>
    {open && <Confirmation target={job.target ?? "this observation"} busy={busy} error={error} onCancel={() => setOpen(false)} onWithdraw={() => void withdraw()} />}
  </>;
}
