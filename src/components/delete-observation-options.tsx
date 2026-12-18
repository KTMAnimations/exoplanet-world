"use client";

import { useState } from "react";
import { LoaderCircle, Trash2 } from "lucide-react";
import type { JobRecord } from "@/lib/jobs";
import { isArchiveSource } from "@/lib/archive-providers";

export function DeleteObservationOptions({ job, busy, error, onCancel, onDelete }: {
  job: JobRecord; busy: boolean; error?: string; onCancel: () => void; onDelete: (markBadData: boolean) => void;
}) {
  const [markBadData, setMarkBadData] = useState(false);
  return <>
    <h2>{job.progress < 19 ? "Remove this upload?" : "Delete this run?"}</h2>
    <p>{job.target ?? job.sourceName} · {new Date(job.createdAt).toLocaleString()}</p>
    {job.quality?.residualScatterPercent != null && <p>Residual scatter: {job.quality.residualScatterPercent.toFixed(2)}%</p>}
    <p>{job.progress < 19 ? "The uploaded data will be permanently deleted." : "The uploaded data and results will be permanently deleted."}</p>
    {isArchiveSource(job.sourceName) && <label className="submission-consent archive-bad-option">
      <input type="checkbox" checked={markBadData} disabled={busy} onChange={event => setMarkBadData(event.target.checked)} />
      <span>Mark this as bad data (you can undo this in the recent-data list)</span>
    </label>}
    {error && <p className="field-note field-note--error" role="alert">{error}</p>}
    <div className="modal-actions"><button className="secondary-button" disabled={busy} onClick={onCancel}>Cancel</button><button className="primary-button danger-button" disabled={busy} onClick={() => onDelete(markBadData)}>{busy ? <LoaderCircle className="spin" /> : <Trash2 />}{busy ? "Deleting…" : job.progress < 19 ? "Remove upload" : "Delete run"}</button></div>
  </>;
}
