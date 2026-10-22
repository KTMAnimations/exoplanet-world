"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { BrowserWorkspace, requestBrowserStop, savedBrowserJobs, type BrowserJob, type BrowserUser } from "../../services/browser_runner/client";
import { ExecutionContext, ObservationFetchContext, ObservationArtifactContext } from "@/lib/execution-context";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { browserSourceNeedsReconnect } from "@/lib/browser-source-recovery";
import type { JobRecord } from "@/lib/jobs";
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

  const ensureClient = useCallback(async () => {
    if (!userId) throw new Error("Sign in to open this observation.");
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
    if (controller.current !== current) throw new Error("Observation workspace closed.");
    setWorkspace(client);
    return client;
  }, [userId, observerCode]);

  const stop = useCallback(async (id: string) => {
    if (!userId) throw new Error("Sign in to stop this observation.");
    // Ask an existing tab before acquiring the exclusive workspace lock. Never
    // import the source or start inspection just to cancel an observation.
    if (!controller.current && await requestBrowserStop(userId, id)) return null;
    const client = await ensureClient();
    if (!client.jobs.has(id) && !client.isBusy(id)) throw new Error("Open the tab where this observation is running to stop it.");
    await client.cancel(id);
    return client;
  }, [userId, ensureClient]);

  const open = useCallback(async (id: string) => {
    if (!userId) return;
    if (opening.current?.id === id) return opening.current.promise;
    const promise = (async () => {
      setError("");
      const client = await ensureClient();
      const current = controller.current;
      const job = await client.importObservation(id);
      if (controller.current !== current) return;
      client.startStaged(job);
      client.onChange();
    })().catch(reason => { setError(apiErrorMessage(reason, "Could not open this observation in the browser")); throw reason; })
      .finally(() => { if (opening.current?.promise === promise) opening.current = null; });
    opening.current = { id, promise };
    return promise;
  }, [userId, ensureClient]);

  useEffect(() => {
    const leaving = (event: BeforeUnloadEvent) => {
      if (controller.current && [...controller.current.client.jobs.values()].some(job => !job.serverMode && ["queued", "running"].includes(job.state))) event.preventDefault();
    };
    window.addEventListener("beforeunload", leaving);
    return () => window.removeEventListener("beforeunload", leaving);
  }, []);
  return { workspace: workspace?.user.id === userId ? workspace : null, jobs: owner === userId ? jobs : [], error, open, stop };
}

export function BrowserObservationWorkspace({ workspace, job, error, onRetry, onSynced, renderStage }: {
  workspace: BrowserWorkspace | null; jobId?: string; job: BrowserJob | undefined; error: string; onRetry: () => void; onSynced: () => void;
  renderStage: (job: JobRecord, controls: { busy: boolean; start: (selection: ReductionSelection | RefitSelection) => Promise<void>; retry: () => void }) => React.ReactNode;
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
    await action(`/api/jobs/${job.id}/${report ? "refit" : "run"}`, report ? { settings: selection } : { selection });
  };
  if (!workspace || !job) return <section className="single-task" aria-live="polite"><h2>{error ? "Could not open observation" : "Opening observation"}</h2>{error ? <><p role="alert">{error}</p><button className="secondary-button" onClick={onRetry}>Try again</button></> : <><LoaderCircle className="spin" /></>}</section>;
  // Use the controller's mutable record for actions; render snapshots come from its onChange event.
  const record = workspace.jobs.get(job.id)!;
  return <ExecutionContext value="browser"><ObservationFetchContext value={workspace.fetch}><ObservationArtifactContext value={(id, path) => workspace.urls.get(`${id}/${path}`)}>
    {(actionError || error) && <p className="star-error" role="alert">{actionError || error}</p>}
    {renderStage(job, { busy, start, retry: () => { void action(`/api/jobs/${job.id}/retry`).catch(() => {}); } })}
    {["failed", "cancelled"].includes(job.state) && browserSourceNeedsReconnect(job) && <label className="task-drop"><input type="file" accept={job.sourceName.toLowerCase().endsWith(".txt") ? ".txt" : ".zip"} disabled={busy} aria-label="Reconnect original file" onChange={event => {
      const file = event.target.files?.[0]; event.target.value = ""; if (!file) return;
      setBusy(true); setActionError(""); void workspace.reconnectSource(record, file).catch(reason => setActionError(apiErrorMessage(reason, "Could not reconnect the original file"))).finally(() => setBusy(false));
    }} /><strong>{busy ? "Verifying original file…" : "Reconnect original file"}</strong></label>}
    {job.state === "succeeded" && !job.synced && <button className="secondary-button" disabled={busy} onClick={() => { setBusy(true); void workspace.syncResults(record).then(onSynced).finally(() => setBusy(false)); }}>Save results to account</button>}
    {job.syncError && <p className="star-error" role="alert">Account sync: {job.syncError}</p>}
  </ObservationArtifactContext></ObservationFetchContext></ExecutionContext>;
}
