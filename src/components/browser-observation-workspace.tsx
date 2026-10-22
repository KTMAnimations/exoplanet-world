"use client";

/* eslint-disable @next/next/no-img-element */
import { useCallback, useEffect, useRef, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { BrowserWorkspace, savedBrowserJobs, type BrowserJob, type BrowserUser } from "../../services/browser_runner/client";
import { ObservationSelection } from "./observation-selection";
import { ReportRefit } from "./report-refit";
import { QuickLookCurve } from "./quick-look-curve";
import { ExecutionContext, ObservationFetchContext } from "@/lib/execution-context";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import type { ReductionSelection, RefitSelection } from "@/lib/reduction-selection";

/** Lives in the dashboard layout so changing tabs does not stop computation. */
export function useBrowserWorkspace(user: BrowserUser | null) {
  const [jobs, setJobs] = useState<BrowserJob[]>([]);
  const [owner, setOwner] = useState<string | null>(null);
  const [workspace, setWorkspace] = useState<BrowserWorkspace | null>(null);
  const [error, setError] = useState("");
  const controller = useRef<{ client: BrowserWorkspace; ready: Promise<BrowserWorkspace> } | null>(null);
  const opening = useRef<{ id: string; promise: Promise<void> } | null>(null);
  const userId = user?.id, observerCode = user?.observerCode;

  useEffect(() => {
    let disposed = false;
    void (userId ? savedBrowserJobs(userId).catch(() => []) : Promise.resolve([])).then(records => {
      if (!disposed && !controller.current) { setJobs(records); setOwner(userId ?? null); }
    });
    return () => {
      disposed = true;
      const current = controller.current;
      controller.current = null; opening.current = null;
      current?.client.dispose();
    };
  }, [userId]);

  const open = useCallback(async (id: string) => {
    if (!userId) return;
    if (opening.current?.id === id) return opening.current.promise;
    const promise = (async () => {
      setError("");
      if (!controller.current) {
        const client = new BrowserWorkspace({ id: userId, observerCode: observerCode ?? null });
        client.onChange = () => {
          if (controller.current?.client === client) { setJobs([...client.jobs.values()].map(job => ({ ...job }))); setOwner(userId); }
        };
        const ready = client.initialize().then(() => client).catch(reason => {
          client.dispose();
          if (controller.current?.client === client) controller.current = null;
          throw reason;
        });
        controller.current = { client, ready };
      }
      const current = controller.current;
      const client = await current.ready;
      if (controller.current !== current) return;
      setWorkspace(client);
      const job = await client.importObservation(id);
      if (controller.current !== current) return;
      if (["failed", "cancelled"].includes(job.state)) await readApiResponse(await client.fetch(`/api/jobs/${id}/retry`, { method: "POST" }), "Could not restore this computer’s review");
      else client.startStaged(job);
      client.onChange();
    })().catch(reason => { setError(apiErrorMessage(reason, "Could not open this observation in the browser")); throw reason; })
      .finally(() => { if (opening.current?.promise === promise) opening.current = null; });
    opening.current = { id, promise };
    return promise;
  }, [userId, observerCode]);

  useEffect(() => {
    const leaving = (event: BeforeUnloadEvent) => {
      if (controller.current && [...controller.current.client.jobs.values()].some(job => !job.serverMode && ["queued", "running"].includes(job.state))) event.preventDefault();
    };
    window.addEventListener("beforeunload", leaving);
    return () => window.removeEventListener("beforeunload", leaving);
  }, []);
  return { workspace: workspace?.user.id === userId ? workspace : null, jobs: owner === userId ? jobs : [], error, open };
}

export function BrowserObservationWorkspace({ workspace, job, error, onRetry, onSynced }: {
  workspace: BrowserWorkspace | null; job: BrowserJob | undefined; error: string; onRetry: () => void; onSynced: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const [, refresh] = useState(0);
  const active = Boolean(job && ["running", "queued"].includes(job.state));
  const jobId = job?.id, jobState = job?.state;
  useEffect(() => {
    if (!workspace || !jobId || jobState !== "succeeded") return;
    const current = workspace.jobs.get(jobId)!;
    void workspace.loadArtifacts(current).then(() => refresh(value => value + 1)).catch(reason => setActionError(apiErrorMessage(reason, "Could not restore results")));
  }, [workspace, jobId, jobState]);
  useEffect(() => {
    if (!active || !navigator.wakeLock) return;
    let sentinel: WakeLockSentinel | null = null, disposed = false;
    const acquire = async () => {
      if (disposed || document.visibilityState !== "visible") return;
      try { sentinel = await navigator.wakeLock.request("screen"); if (disposed) await sentinel.release(); } catch { /* Browser power policy. */ }
    };
    void acquire(); document.addEventListener("visibilitychange", acquire);
    return () => { disposed = true; document.removeEventListener("visibilitychange", acquire); void sentinel?.release(); };
  }, [active]);

  const action = async (path: string, body?: unknown) => {
    if (!workspace) return;
    setBusy(true); setActionError("");
    try { await readApiResponse(await workspace.fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) }), "Could not complete this action"); }
    catch (reason) { setActionError(apiErrorMessage(reason, "Could not complete this action")); throw reason; }
    finally { setBusy(false); }
  };
  const start = async (selection: ReductionSelection | RefitSelection) => {
    if (!job) return;
    const report = job.sourceName.toLowerCase().endsWith(".txt");
    if (!report && (!job.pixelScale || !Number.isFinite(job.pixelScale) || job.pixelScale <= 0 || job.pixelScale >= 1000)) throw new Error("Enter the image scale above the observation review.");
    await action(`/api/jobs/${job.id}/${report ? "refit" : "run"}`, report ? { settings: selection } : { selection });
  };
  if (!workspace || !job) return <section className="single-task" aria-live="polite"><h2>{error ? "Could not open observation" : "Opening observation in this browser"}</h2>{error ? <><p role="alert">{error}</p><button className="secondary-button" onClick={onRetry}>Try again</button></> : <LoaderCircle className="spin" />}</section>;
  // Use the controller's mutable record for actions; render snapshots come from its onChange event.
  const record = workspace.jobs.get(job.id)!;
  return <ExecutionContext value="browser"><ObservationFetchContext value={workspace.fetch}>
    {(actionError || error) && <p className="star-error" role="alert">{actionError || error}</p>}
    {job.state === "ready" && <>
      {!job.sourceName.toLowerCase().endsWith(".txt") && <label className="browser-image-scale">Image scale (arcseconds per pixel)<input type="number" min="0.000001" max="999.999" step="any" value={job.pixelScale ?? ""} onChange={event => void workspace.setPixelScale(record, event.target.value === "" ? null : Number(event.target.value)).catch(reason => setActionError(apiErrorMessage(reason, "Could not save image scale")))} /></label>}
      {job.sourceName.toLowerCase().endsWith(".txt") ? <ReportRefit job={job} observerCode={workspace.user.observerCode} disabled={busy} onStart={start} /> : <ObservationSelection job={job} connected disabled={busy} onConnect={() => {}} onStart={start} />}
    </>}
    {active && <section className="single-task single-task--run" aria-live="polite"><span className="single-task__icon"><LoaderCircle className="spin" /></span><h2>{job.message}</h2><p>{job.sourceName}</p><progress value={job.progress} max={100} /><p>Keep this tab open until the calculation finishes.</p>{job.progress >= 50 && <QuickLookCurve jobId={job.id} />}<button className="secondary-button" disabled={busy} onClick={() => void action(`/api/jobs/${job.id}/stop-and-edit`).catch(() => {})}>Stop and edit</button></section>}
    {["failed", "cancelled"].includes(job.state) && <section className="single-task"><h2>{job.message}</h2><p role="alert">{job.error}</p><button className="primary-button" disabled={busy} onClick={() => void action(`/api/jobs/${job.id}/retry`).catch(() => {})}>Restore observation and edit</button><label className="task-drop"><input type="file" accept={job.sourceName.toLowerCase().endsWith(".txt") ? ".txt" : ".zip"} disabled={busy} aria-label="Reconnect original file" onChange={event => {
      const file = event.target.files?.[0]; event.target.value = ""; if (!file) return;
      setBusy(true); setActionError(""); void workspace.reconnectSource(record, file).catch(reason => setActionError(apiErrorMessage(reason, "Could not reconnect the original file"))).finally(() => setBusy(false));
    }} /><strong>{busy ? "Verifying original file…" : "Reconnect original file"}</strong></label></section>}
    {job.state === "succeeded" && <section className="result-workspace"><div className="result-plot">{job.artifacts.filter(item => item.kind === "plot").map(item => {
      const url = workspace.urls.get(`${job.id}/${item.path}`); return url ? <img key={item.path} src={url} alt={item.name} /> : null;
    })}</div><div className="result-summary"><h2>Reduction complete</h2><div className="artifact-strip">{job.artifacts.filter(item => ["report", "package"].includes(item.kind)).map(item => {
      const url = workspace.urls.get(`${job.id}/${item.path}`); return url ? <a key={item.path} href={url} download={item.name}>{item.name}</a> : null;
    })}</div>{job.synced ? <button className="primary-button" onClick={onSynced}>Review and submit</button> : <button className="primary-button" disabled={busy} onClick={() => { setBusy(true); void workspace.syncResults(record).finally(() => setBusy(false)); }}>Save results to account</button>}</div></section>}
    {job.syncError && <p className="star-error" role="alert">Account sync: {job.syncError}</p>}
    {(active || job.state === "failed") && <details className="browser-run-log"><summary>EXOTIC log</summary><pre>{job.logTail || "Waiting for EXOTIC output…"}</pre></details>}
  </ObservationFetchContext></ExecutionContext>;
}
