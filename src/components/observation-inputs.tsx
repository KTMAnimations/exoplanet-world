"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Download, LoaderCircle, Upload } from "lucide-react";
import type { JobRecord } from "@/lib/jobs";
import type { ObservationInputs } from "@/lib/observation-inputs";
import { ApiResponseError, apiErrorMessage, readApiResponse } from "@/lib/api-response";

const RETRY_WAITS = [2_000, 5_000, 10_000, 20_000];
const temporary = (error: unknown) => error instanceof ApiResponseError ? error.status >= 500 : error instanceof TypeError;

export function useObservationInputs(job: JobRecord | undefined, browserOwns: boolean) {
  const enabled = Boolean(job && !browserOwns && ["ready", "failed", "cancelled"].includes(job.state)
    && !(job.execution?.kind === "local" && job.execution.runtime !== "browser"));
  const id = enabled ? job!.id : null;
  const key = useMemo(() => ({ id }), [id]);
  const [checked, setChecked] = useState<{ key: typeof key; inputs?: ObservationInputs; error?: string } | null>(null);
  const current = useRef(key);
  useEffect(() => { current.current = key; }, [key]);
  const refresh = useCallback(async (touch = false) => {
    if (!id) return;
    // A restart during a site update answers 502/503 for a few seconds. Wait it out, and never replace
    // data already checked with an error from a background refresh.
    for (let attempt = 0; ; attempt++) {
      try {
        let inputs = await readApiResponse<ObservationInputs>(await fetch(`/api/jobs/${id}/inputs`, { cache: "no-store" }), "Could not check observation data");
        if (touch && !inputs.expired) {
          try {
            inputs = await readApiResponse<ObservationInputs>(await fetch(`/api/jobs/${id}/inputs`, {
              method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "touch" }),
            }), "Could not update observation activity");
          } catch (error) { if (!temporary(error)) throw error; }
        }
        if (current.current === key) setChecked({ key, inputs });
        return;
      } catch (error) {
        if (current.current !== key) return;
        if (temporary(error) && attempt < RETRY_WAITS.length) { await new Promise(resolve => setTimeout(resolve, RETRY_WAITS[attempt])); continue; }
        setChecked(previous => previous?.key === key && previous.inputs && temporary(error) ? previous
          : { key, error: apiErrorMessage(error, "Could not check observation data.") });
        return;
      }
    }
  }, [id, key]);
  useEffect(() => {
    if (!id) return;
    const opening = window.setTimeout(() => void refresh(true), 0);
    let lastActivity = Date.now();
    const activity = () => {
      if (document.visibilityState !== "visible" || Date.now() - lastActivity < 300_000) return;
      lastActivity = Date.now();
      void refresh(true);
    };
    const focus = () => { lastActivity = 0; activity(); };
    window.addEventListener("pointerdown", activity, { passive: true });
    window.addEventListener("keydown", activity);
    window.addEventListener("wheel", activity, { passive: true });
    window.addEventListener("focus", focus);
    return () => {
      window.clearTimeout(opening);
      window.removeEventListener("pointerdown", activity);
      window.removeEventListener("keydown", activity);
      window.removeEventListener("wheel", activity);
      window.removeEventListener("focus", focus);
    };
  }, [id, refresh]);
  return {
    checking: Boolean(id && checked?.key !== key),
    inputs: id && checked?.key === key ? checked.inputs : undefined,
    error: id && checked?.key === key ? checked.error : undefined,
    refresh,
  };
}

export function ObservationInputRecovery({ job, inputs, checking, error, onRetry, onRestored }: {
  job: JobRecord; inputs?: ObservationInputs; checking: boolean; error?: string;
  onRetry: () => void; onRestored: (job: JobRecord) => void;
}) {
  const [busy, setBusy] = useState(false), [failure, setFailure] = useState("");
  async function restore(file?: File) {
    if (busy) return;
    setBusy(true); setFailure("");
    try {
      const response = await fetch(`/api/jobs/${job.id}/inputs`, file
        ? { method: "PUT", body: file }
        : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "restore" }) });
      const result = await readApiResponse<{ job: JobRecord }>(response, "Could not restore observation data");
      onRestored(result.job);
    } catch (error) { setFailure(apiErrorMessage(error, "Could not restore observation data.")); }
    finally { setBusy(false); }
  }
  const archive = inputs?.restore === "archive", report = job.sourceName.toLowerCase().endsWith(".txt");
  return <section className="single-task" aria-busy={busy || checking}>
    <span className="single-task__icon">{checking || busy ? <LoaderCircle className="spin" /> : archive ? <Download /> : <Upload />}</span>
    <h2>{checking ? "Checking observation data…" : error ? "Could not check observation data" : "Get your observation data again"}</h2>
    <p>{job.target ?? job.sourceName}</p>
    {!checking && !error && <>
      <p>Source files are removed when they go unused. Your observation and saved selections are still here.</p>
      {archive
        ? <button className="primary-button single-task__action" disabled={busy} onClick={() => void restore()}>{busy ? "Getting data…" : "Get data again"}</button>
        : <label className="task-drop" onDragOver={event => event.preventDefault()} onDrop={event => {
          event.preventDefault(); const file = event.dataTransfer.files[0]; if (file && !busy) void restore(file);
        }}>
          <input type="file" accept={report ? ".txt" : ".zip"} disabled={busy} aria-label={`Upload original ${report ? "report" : "ZIP"}`} onChange={event => {
            const file = event.target.files?.[0]; event.target.value = ""; if (file) void restore(file);
          }} />
          <span><Upload /></span><strong>{busy ? "Verifying and restoring…" : `Drop the original ${report ? "report" : "ZIP"} here, or choose a file`}</strong>
          <small>{job.sourceName}</small>
        </label>}
    </>}
    {error && <><p role="alert">{error}</p><button className="primary-button" onClick={onRetry}>Try again</button></>}
    {(failure || job.error) && <p className="form-error" role="alert">{failure || apiErrorMessage(new Error(job.error!), "Could not restore observation data")}</p>}
  </section>;
}
