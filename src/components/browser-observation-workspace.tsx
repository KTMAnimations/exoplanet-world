"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { reloadForUpdateOnce, reportClientProblem } from "@/lib/client-log";
import { LoaderCircle } from "lucide-react";
import { BrowserWorkspace, BrowserControlUnavailable, requestBrowserStop, savedBrowserJobs, type BrowserJob, type BrowserUser } from "../../services/browser_runner/client";
import { ExecutionContext, ObservationFetchContext, ObservationArtifactContext, ObservationLoadingContext } from "@/lib/execution-context";
import { ApiResponseError, apiErrorMessage, readApiResponse, scienceRuntimeNeedsReload } from "@/lib/api-response";
import { browserSourceNeedsReconnect } from "@/lib/browser-source-recovery";
import type { JobRecord } from "@/lib/jobs";
import type { ReductionSelection, RefitSelection } from "@/lib/reduction-selection";
import { KeepRunningAction, useKeepRunningTasks } from "./keep-running";
import { reductionProgress } from "@/lib/reduction-progress";
import { LatestFrame, latestFrameIndex } from "@/components/latest-frame";
import { isArchiveSource } from "@/lib/archive-providers";

//lives in layout so tabs keep computing
export function useBrowserWorkspace(user: BrowserUser | null) {
  const [jobs, setJobs] = useState<(BrowserJob & { controlledHere?: true })[]>([]);
  const [owner, setOwner] = useState<string | null>(null);
  const [workspace, setWorkspace] = useState<BrowserWorkspace | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!error) return;
    reportClientProblem({ kind: "open-failed", message: error, jobId: owner ?? undefined });
    if (scienceRuntimeNeedsReload(error)) reloadForUpdateOnce();
  }, [error, owner]);
  const [requiresServer, setRequiresServer] = useState(false);
  const [openingMessage, setOpeningMessage] = useState("Opening browser storage…");
  const [waitingForLock, setWaitingForLock] = useState(false);
  const [preparation, setPreparation] = useState<Record<string, "preparing" | "ready">>({});
  //account whose saved copies were read
  const [inventory, setInventory] = useState<string | null>(null);
  //opening progress updated once per percent
  const [openingProgress, setOpeningProgress] = useState<Record<string, string>>({});
  const controllers = useRef(new Map<string, { client: BrowserWorkspace; ready: Promise<BrowserWorkspace> }>());
  const opening = useRef(new Map<string, Promise<void>>());
  const cancelledOpenings = useRef(new WeakMap<Promise<void>, { cancelled: boolean }>());
  const selected = useRef<string | null>(null);
  const userId = user?.id, observerCode = user?.observerCode;

  useEffect(() => {
    let disposed = false;
    const clients = controllers.current, pending = opening.current;
    //load inventory once and serialize reads
    const changes = new Set<string>();
    let reading = false;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const refreshSaved = async (initial = false) => {
      if (reading) return;
      reading = true;
      try {
        while (!disposed && (initial || changes.size)) {
          const id = initial ? undefined : changes.values().next().value;
          initial = false;
          if (id) {
            changes.delete(id);
            const controller = clients.get(id)?.client;
            if (controller && !controller.waitingForLock) continue;
          }
          const records = userId ? await savedBrowserJobs(userId, id).catch(() => null) : [];
          if (disposed) return;
          if (records || !id) {
            const owned = new Set([...clients].filter(([, { client }]) => !client.waitingForLock).map(([key]) => key));
            setJobs(current => [
              ...(records ?? []).filter(job => !job.preparedOnly && !owned.has(job.id)),
              ...current.filter(job => owned.has(job.id) || (id && job.id !== id)),
            ]);
          }
          setOwner(userId ?? null);
          if (!id) {
            if (records) setInventory(userId ?? null);
            else retry = setTimeout(() => void refreshSaved(true), 5000);
          }
        }
      } finally { reading = false; }
    };
    void refreshSaved(true);
    const channel = userId && globalThis.BroadcastChannel ? new BroadcastChannel(`exoplanet-browser-control:${userId}`) : null;
    if (channel) channel.onmessage = ({ data }) => {
      if (data?.type !== "changed" || typeof data.id !== "string" || !data.id) return;
      changes.add(data.id);
      void refreshSaved();
    };
    return () => {
      disposed = true;
      clearTimeout(retry);
      channel?.close();
      const current = [...clients.values()];
      clients.clear(); pending.clear(); selected.current = null;
      for (const { client } of current) client.dispose();
    };
  }, [userId]);

  const ensureClient = useCallback(async (id: string, waitForLock = true, forceControl = false) => {
    if (!userId) throw new Error("Sign in to open this observation.");
    if (!controllers.current.has(id)) {
      const client = new BrowserWorkspace({ id: userId, observerCode: observerCode ?? null }, id);
      client.onChange = () => {
        if (controllers.current.get(id)?.client === client) {
          if (client.controlTransferred) {
            const pending = opening.current.get(id);
            const cancellation = pending && cancelledOpenings.current.get(pending);
            if (cancellation) cancellation.cancelled = true;
            controllers.current.delete(id); opening.current.delete(id);
            setJobs(current => current.filter(job => job.id !== id));
            if (selected.current === id) {
              setWorkspace(null); setWaitingForLock(true); setOpeningMessage(client.message); setError("");
            }
            return;
          }
          if (selected.current === id) setWaitingForLock(client.waitingForLock);
          if (!client.waitingForLock) {
            setJobs(current => {
              const mine = [...client.jobs.values()].filter(job => !job.preparedOnly);
              //keep list unchanged while frames arrive
              if (!mine.length && !current.some(job => job.id === id)) return current;
              return [...current.filter(job => job.id !== id), ...mine.map(job => ({ ...job, controlledHere: true as const }))];
            });
            const status = client.preparationStatus(id);
            setPreparation(current => {
              if (status) return current[id] === status ? current : {...current,[id]:status};
              if (!(id in current)) return current;
              const next = {...current}; delete next[id]; return next;
            });
          }
          if (selected.current === id) setOpeningMessage(client.message);
          const measured = reductionProgress(client.message);
          setOpeningProgress(current => {
            const previous = current[id] === undefined ? null : reductionProgress(current[id]);
            if (!measured) {
              if (!(id in current)) return current;
              const next = { ...current }; delete next[id]; return next;
            }
            if (previous && previous.label === measured.label && Math.floor(previous.percent) === Math.floor(measured.percent)) return current;
            return { ...current, [id]: client.message };
          });
          setOwner(userId);
        }
      };
      const ready = client.initialize({ waitForLock, forceControl }).then(() => client).catch(reason => {
        client.dispose();
        if (controllers.current.get(id)?.client === client) controllers.current.delete(id);
        throw reason;
      });
      controllers.current.set(id, { client, ready });
    }
    const current = controllers.current.get(id)!;
    const client = await current.ready;
    if (controllers.current.get(id) !== current) throw new Error("Observation workspace closed.");
    return client;
  }, [userId, observerCode]);

  const stop = useCallback(async (id: string) => {
    if (!userId) throw new Error("Sign in to stop this observation.");
    //ask owning tab before acquiring lock
    const current = controllers.current.get(id)?.client;
    if ((!current || current.waitingForLock) && await requestBrowserStop(userId, id)) return null;
    if (current?.waitingForLock) throw new Error("Open the tab where this observation is running to stop it.");
    const client = await ensureClient(id, false);
    if (!client.jobs.has(id) && !client.isBusy(id)) throw new Error("Open the tab where this observation is running to stop it.");
    await client.cancel(id);
    return client;
  }, [userId, ensureClient]);

  //remove browser copy without stopping it
  const discard = useCallback(async (id: string) => {
    if (!userId) throw new Error("Sign in to remove this observation.");
    const current = controllers.current.get(id)?.client;
    let client: BrowserWorkspace;
    if (current && !current.waitingForLock) client = current;
    else {
      try { client = await ensureClient(id, false); }
      catch { return false; }
    }
    try {
      if (client.jobs.has(id)) await readApiResponse(await client.fetch(`/api/jobs/${id}`, { method: "DELETE" }), "Could not remove the saved observation");
    } finally {
      //release workspace opened only for removal
      if (client !== current && controllers.current.get(id)?.client === client) { controllers.current.delete(id); client.dispose(); }
    }
    return true;
  }, [userId, ensureClient]);

  //bring observation into browser and inspect
  const begin = useCallback(async (id: string, forceControl: boolean, show: boolean) => {
    if (!userId) return;
    if (show) {
      selected.current = id;
      setError("");
      setRequiresServer(false);
      setWaitingForLock(controllers.current.get(id)?.client.waitingForLock ?? false);
      setOpeningMessage(controllers.current.get(id)?.client.message ?? "Opening browser storage…");
      setWorkspace(current => current?.observationId === id ? current : null);
    }
    const pending = opening.current.get(id);
    if (pending) {
      const current = controllers.current.get(id);
      if (current) {
        const client = await current.ready;
        if (selected.current === id && controllers.current.get(id) === current) setWorkspace(client);
      }
      return pending;
    }
    const cancellation = { cancelled: false };
    const promise = (async () => {
      const client = await ensureClient(id, true, forceControl);
      if (cancellation.cancelled) return;
      const current = controllers.current.get(id);
      if (selected.current === id) setWorkspace(client);
      const job = await client.importObservation(id, false, show ? true : "checks-only");
      if (controllers.current.get(id) !== current || cancellation.cancelled) return;
      client.startStaged(job);
      client.onChange();
    })().catch(reason => {
      if (selected.current === id && !cancellation.cancelled) {
        setError(apiErrorMessage(reason, "Could not open this observation in the browser"));
        setRequiresServer(reason instanceof ApiResponseError && reason.status === 413);
      }
      throw reason;
    })
      .finally(() => { if (opening.current.get(id) === promise) opening.current.delete(id); });
    cancelledOpenings.current.set(promise, cancellation);
    opening.current.set(id, promise);
    return promise;
  }, [userId, ensureClient]);
  const open = useCallback((id: string, forceControl = false) => begin(id, forceControl, true), [begin]);
  //free finished worker and memory
  const release = useCallback((id: string) => {
    const current = controllers.current.get(id);
    if (!current) return true;
    if (selected.current === id || opening.current.has(id) || !current.client.canRelease(id)) return false;
    controllers.current.delete(id);
    current.client.dispose();
    setJobs(list => list.map(job => job.id === id && job.controlledHere ? { ...job, controlledHere: undefined } : job));
    return true;
  }, []);
  const offload = useCallback(async (id: string) => {
    const client = await ensureClient(id, false);
    try {
      const job = client.jobs.get(id);
      if (!job || client.waitingForLock || opening.current.has(id)) throw new Error("Observation is in use.");
      return await client.returnToServer(job, true);
    } finally { release(id); }
  }, [ensureClient, release]);
  //open observation hidden for auto queue
  const acquire = useCallback(async (id: string) => {
    await begin(id, false, false);
    const current = controllers.current.get(id);
    if (!current) throw new Error("Observation workspace closed.");
    const client = await current.ready;
    if (client.waitingForLock) throw new Error("This observation is open in another tab.");
    return client;
  }, [begin]);

  const takeControl = useCallback(async (id: string) => {
    const pending = open(id);
    //opening stays queued while owner yields
    void pending.catch(() => {});
    const current = controllers.current.get(id);
    if (!current) throw new Error("Reopen this observation to take control.");
    try {
      await current.client.takeControl();
      await pending;
    } catch (reason) {
      if (!(reason instanceof BrowserControlUnavailable)) throw reason;
      const cancellation = cancelledOpenings.current.get(opening.current.get(id)!);
      if (cancellation) cancellation.cancelled = true;
      current.client.dispose();
      if (controllers.current.get(id) === current) controllers.current.delete(id);
      opening.current.delete(id);
      await open(id, true);
    }
  }, [open]);

  const prefetch = useCallback(async (id: string) => {
    try { await (await ensureClient(id, false)).prefetchObservation(id); }
    catch { /*other tab keeps normal import path*/ }
  }, [ensureClient]);
  const prepare = useCallback(async (id: string, sourceReady: boolean, downloadOnly: boolean | "checks-only" | "recent" = false) => {
    try {
      if (!downloadOnly) setPreparation(current => ({...current,[id]:current[id] ?? "preparing"}));
      await (await ensureClient(id, false)).prepareObservation(id, sourceReady, downloadOnly);
    } catch { /*keep explicit local or server choice*/ }
  }, [ensureClient]);
  const cancelPrefetch = useCallback(async (id: string) => {
    const client = controllers.current.get(id)?.client;
    if (client && (!client.jobs.has(id) || client.jobs.get(id)?.preparedOnly)) await client.cancel(id, {preserveReview:true});
    else await client?.cancelPrefetch();
  }, []);

  //stop opening transfer before switching
  const cancelOpening = useCallback(async (id: string) => {
    const pending = opening.current.get(id);
    const current = controllers.current.get(id);
    if (!pending && current && (!current.client.jobs.has(id) || current.client.jobs.get(id)?.preparedOnly)) {
      await current.client.cancel(id, {preserveReview:true});
      if (!current.client.jobs.has(id)) { controllers.current.delete(id); current.client.dispose(); return null; }
    }
    if (!pending || !current) return current?.client ?? null;
    const cancellation = cancelledOpenings.current.get(pending);
    if (cancellation) cancellation.cancelled = true;
    if (selected.current === id) selected.current = null;
    const client = current.client;
    if (!client.isBusy(id) && !client.jobs.has(id)) {
      //initialization may await storage or lock
      controllers.current.delete(id);
      client.dispose();
      if (opening.current.get(id) === pending) opening.current.delete(id);
      setWorkspace(value => value === client ? null : value);
      return null;
    }
    await client.cancel(id);
    await pending.catch(() => {});
    //keep committed original but cancel inspection
    if (client.jobs.has(id)) await client.cancel(id);
    setError(""); setRequiresServer(false);
    return client;
  }, []);

  useEffect(() => {
    const leaving = (event: BeforeUnloadEvent) => {
      if ([...controllers.current.values()].some(({ client }) => [...client.jobs.values()].some(job => !job.preparedOnly && !job.serverMode && ["queued", "running"].includes(job.state)))) event.preventDefault();
    };
    window.addEventListener("beforeunload", leaving);
    return () => window.removeEventListener("beforeunload", leaving);
  }, []);
  //only lock controller publishes progress
  useKeepRunningTasks((owner === userId ? jobs : []).filter(job => job.controlledHere && !job.serverMode && ["queued", "running"].includes(job.state)).map(job => ({
    id: `observation:${job.id}`, title: job.target || job.sourceName, message: job.message, percent: reductionProgress(job.message)?.percent ?? null,
  })));
  return { workspace: workspace?.user.id === userId ? workspace : null, jobs: owner === userId ? jobs : [], savedLoaded: Boolean(userId) && owner === userId && inventory === userId, error, requiresServer, openingMessage, openingProgress, waitingForLock, preparation, takeControl, open, acquire, release, offload, prepare, prefetch, cancelPrefetch, cancelOpening, stop, discard };
}

//account refuses download while browser assigned
const HELD_ELSEWHERE = "Only an observation waiting for review can move to this browser.";

export function BrowserObservationWorkspace({ workspace, jobId: routeJobId, job, error, requiresServer = false, openingMessage, waitingForLock = false, onTakeControl, awaitingChoice = false, preparation, onOpenLocal, onRetry, onServer, onSynced, renderStage }: {
  workspace: BrowserWorkspace | null; jobId?: string; job: BrowserJob | undefined; error: string; openingMessage?: string; onRetry: () => void; onSynced: () => void;
  requiresServer?: boolean; onServer?: () => void;
  waitingForLock?: boolean; onTakeControl?: () => Promise<void>;
  awaitingChoice?: boolean; onOpenLocal?: () => void;
  preparation?: "preparing" | "ready";
  renderStage: (job: JobRecord, controls: { busy: boolean; start: (selection: ReductionSelection | RefitSelection) => Promise<void>; retry: () => void }) => React.ReactNode;
}) {
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const [, refresh] = useState(0);
  //release assignment then download here
  const downloadHere = async () => {
    if (!routeJobId) return;
    setBusy(true); setActionError("");
    try {
      const { job: account } = await readApiResponse<{ job: JobRecord }>(await fetch(`/api/jobs/${routeJobId}`, { cache: "no-store" }), "Could not check this observation");
      if (account.execution?.runtime === "browser") {
        await readApiResponse(await fetch(`/api/jobs/${routeJobId}/execution`, { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ execution: "server", attempt: account.execution.attempt }) }), "Could not move this observation to this browser");
      }
      onRetry();
    } catch (reason) { setActionError(apiErrorMessage(reason, "Could not move this observation to this browser")); }
    finally { setBusy(false); }
  };
  const active = Boolean(job && ["running", "queued"].includes(job.state));
  const openingProgress = reductionProgress(openingMessage ?? "");
  //newest arrived frame shows download progress
  const openingFrame = isArchiveSource(job?.sourceName) ? latestFrameIndex(openingMessage) : null;
  const jobId = job?.id, jobState = job?.state;
  useEffect(() => {
    if (!workspace || !jobId || jobState !== "succeeded") return;
    const current = workspace.jobs.get(jobId);
    if (!current) return;
    void workspace.loadArtifacts(current).then(() => refresh(value => value + 1)).catch(reason => setActionError(apiErrorMessage(reason, "Could not restore results")));
  }, [workspace, jobId, jobState]);
  useEffect(() => {
    if (!active || !navigator.wakeLock) return;
    let sentinel: WakeLockSentinel | null = null, disposed = false;
    const acquire = async () => {
      if (disposed || document.visibilityState !== "visible") return;
      try { sentinel = await navigator.wakeLock.request("screen"); if (disposed) await sentinel.release(); } catch { /*browser power policy*/ }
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
  const takeControl = async () => {
    setBusy(true); setActionError("");
    try { await onTakeControl?.(); }
    catch (reason) { setActionError(apiErrorMessage(reason, "Could not transfer control")); }
    finally { setBusy(false); }
  };
  const start = async (selection: ReductionSelection | RefitSelection) => {
    if (!job) return;
    const report = job.sourceName.toLowerCase().endsWith(".txt");
    await action(`/api/jobs/${job.id}/${report ? "refit" : "run"}`, report ? { settings: selection } : { selection });
  };
  if (awaitingChoice) return <section className="single-task single-task--execution">
    <h2>Open this observation</h2>
    <p>Local runs in this browser. Keep this tab open while it runs.</p>
    {preparation && <p role="status">{preparation === "ready" ? "Local is ready." : "Preparing Local…"}</p>}
    <div className="execution-actions">
      <button className="primary-button" onClick={onOpenLocal}>Open locally</button>
      <button className="secondary-button" onClick={onServer}>Use Server</button>
    </div>
    <p className="execution-note">Use Server for large datasets or overnight runs.</p>
  </section>;
  if (!workspace || !job || !workspace.jobs.has(job.id)) return <section className="single-task" aria-live="polite"><h2>{error ? "Could not open observation" : waitingForLock ? "Open this observation" : "Opening observation"}</h2>{error ? <><p role="alert">{requiresServer ? "Dataset too large for Local. Use Server." : error === HELD_ELSEWHERE ? "Its files are in another browser, or were removed from this one." : error}</p>{actionError && <p className="star-error" role="alert">{actionError}</p>}{requiresServer && onServer
    ? <button className="secondary-button" onClick={onServer}>Use Server</button>
    : error === HELD_ELSEWHERE && routeJobId ? <><button className="primary-button" disabled={busy} onClick={() => void downloadHere()}>{busy ? "Downloading…" : "Download it to this browser"}</button><p className="execution-note">Review choices saved only in the other copy are not carried over.</p></>
    : scienceRuntimeNeedsReload(error) ? <button className="secondary-button" onClick={() => window.location.reload()}>Reload page</button>
    : <button className="secondary-button" onClick={onRetry}>Try again</button>}</> : <>{(!waitingForLock || busy) && <LoaderCircle className="spin" />}{openingProgress?.label !== "Original input copy" && <p>{openingMessage ?? "Opening browser storage…"}</p>}{!waitingForLock && openingProgress && <div className="run-progress"><div className="run-progress__label"><span>{openingProgress.label}</span><span>{openingProgress.percent}%</span></div><div className="run-meter" role="progressbar" aria-label={openingProgress.label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={openingProgress.percent}><i style={{width:`${openingProgress.percent}%`}} /></div></div>}{!waitingForLock && routeJobId && openingFrame !== null && <LatestFrame jobId={routeJobId} frame={openingFrame} />}{waitingForLock && onTakeControl && <>
      <button className="primary-button" disabled={busy} onClick={() => void takeControl()}>{busy ? "Taking control…" : "Use this tab"}</button>
      <p className="field-note">Moves this observation here. If the other tab cannot respond, restores the last saved checkpoint. Saved inputs and results are kept.</p>
      {actionError && <p role="alert">{actionError}</p>}
    </>}<KeepRunningAction activity={waitingForLock ? null : { id: routeJobId ? `observation:${routeJobId}` : undefined, title: "Opening observation", message: openingMessage ?? "Opening browser storage…", percent: openingProgress?.percent ?? null }} /></>}</section>;
  //use controller record for actions
  const record = workspace.jobs.get(job.id)!;
  return <ExecutionContext value="browser"><ObservationFetchContext value={workspace.fetch}><ObservationArtifactContext value={(id, path) => workspace.urls.get(`${id}/${path}`)}>
    {(actionError || error) && <p className="star-error" role="alert">{actionError || error}</p>}
    <ObservationLoadingContext value={workspace.message}>{renderStage(job, { busy, start, retry: () => { void action(`/api/jobs/${job.id}/retry`).catch(() => {}); } })}</ObservationLoadingContext>
    {["failed", "cancelled"].includes(job.state) && browserSourceNeedsReconnect(job) && <label className="task-drop"><input type="file" accept={job.sourceName.toLowerCase().endsWith(".txt") ? ".txt" : ".zip"} disabled={busy} aria-label="Reconnect original file" onChange={event => {
      const file = event.target.files?.[0]; event.target.value = ""; if (!file) return;
      setBusy(true); setActionError(""); void workspace.reconnectSource(record, file).catch(reason => setActionError(apiErrorMessage(reason, "Could not reconnect the original file"))).finally(() => setBusy(false));
    }} /><strong>{busy ? "Verifying original file…" : "Reconnect original file"}</strong></label>}
    {job.state === "succeeded" && !job.synced && <button className="secondary-button" disabled={busy} onClick={() => { setBusy(true); void workspace.syncResults(record).then(onSynced).finally(() => setBusy(false)); }}>Save results to account</button>}
    {job.syncError && <p className="star-error" role="alert">Account sync: {job.syncError}</p>}
  </ObservationArtifactContext></ObservationFetchContext></ExecutionContext>;
}
