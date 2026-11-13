/* eslint-disable @next/next/no-html-link-for-pages, @next/next/no-img-element, @next/next/no-location-assign-relative-destination -- Standalone browser workspace. */
import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { NumberInputScrollGuard } from "@/components/number-input-scroll-guard";
import { ObservationSelection } from "@/components/observation-selection";
import { ReportRefit } from "@/components/report-refit";
import { ReductionRun } from "@/components/reduction-run";
import { ExecutionContext } from "@/lib/execution-context";
import { ExecutionChoice } from "@/components/execution-choice";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { browserSourceNeedsReconnect } from "@/lib/browser-source-recovery";
import type { ReductionSelection, RefitSelection } from "@/lib/reduction-selection";
import { BrowserWorkspace, type BrowserJob, type BrowserUser } from "./client";
import "@/app/globals.css";
import "../local_runner/workspace.css";
import "./workspace.css";

function Workspace() {
  const [workspace, setWorkspace] = useState<BrowserWorkspace | null>(null);
  const [jobs, setJobs] = useState<BrowserJob[]>([]);
  const [selected, setSelected] = useState<string | null>(() => new URLSearchParams(location.hash.slice(1)).get("job"));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("Opening browser workspace…");
  const [, refresh] = useState(0);
  const job = jobs.find(item => item.id === selected);
  const active = job && ["running", "queued"].includes(job.state);

  useEffect(() => {
    let disposed = false, client: BrowserWorkspace | null = null;
    void (async () => {
      const { user } = await readApiResponse<{ user: BrowserUser | null }>(await fetch("/api/auth/session", { cache: "no-store" }), "Could not check your account");
      if (!user) throw new Error("Sign in on the website, then reload this browser workspace.");
      client = new BrowserWorkspace(user);
      client.onChange = () => {
        if (disposed) return;
        setJobs([...client!.jobs.values()].filter(item => !item.preparedOnly).sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt)));
        setMessage(client!.message); refresh(value => value + 1);
      };
      await client.initialize();
      if (disposed) { client.dispose(); return; }
      const chosen = client.jobs.get(new URLSearchParams(location.hash.slice(1)).get("job") ?? "");
      if (chosen?.preparedOnly) client.startStaged(chosen);
      // This standalone document routes shared review API calls into its worker.
      // BrowserWorkspace rejects every unknown observation action; no FITS data
      // or science request can accidentally reach the server's job endpoints.
      globalThis.fetch = client.fetch;
      setWorkspace(client); client.onChange();
      const imported = new URLSearchParams(location.hash.slice(1)).get("import");
      if (imported) {
        setBusy(true);
        try {
          const record = await client.importObservation(imported);
          client.startStaged(record); client.onChange();
          location.hash = `job=${record.id}`; setSelected(record.id);
        } finally { setBusy(false); }
      }
    })().catch(reason => { if (!disposed) setError(apiErrorMessage(reason, "Could not open the browser workspace")); });
    const hash = () => {
      const parameters = new URLSearchParams(location.hash.slice(1));
      const id = parameters.get("job");
      if (parameters.has("import") || id && client && !client.jobs.has(id)) { location.reload(); return; }
      const chosen = id ? client?.jobs.get(id) : undefined;
      if (chosen?.preparedOnly && client) { client.startStaged(chosen); client.onChange(); }
      setSelected(id);
    };
    const leaving = (event: BeforeUnloadEvent) => {
      if (client && [...client.jobs.values()].some(item => !item.preparedOnly && ["queued", "running"].includes(item.state))) event.preventDefault();
    };
    window.addEventListener("hashchange", hash); window.addEventListener("beforeunload", leaving);
    return () => { disposed = true; if (client && globalThis.fetch === client.fetch) globalThis.fetch = client.network; client?.dispose(); window.removeEventListener("hashchange", hash); window.removeEventListener("beforeunload", leaving); };
  }, []);

  useEffect(() => {
    if (workspace && job?.state === "succeeded") void workspace.loadArtifacts(job).catch(reason => setError(apiErrorMessage(reason, "Could not restore result downloads")));
  }, [workspace, job?.id, job?.state]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (workspace && job?.pendingInspection) workspace.startStaged(job);
  }, [workspace, job?.id, job?.pendingInspection]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!active || !navigator.wakeLock) return;
    let sentinel: WakeLockSentinel | null = null, disposed = false;
    const acquire = async () => {
      if (disposed || document.visibilityState !== "visible") return;
      try { sentinel = await navigator.wakeLock.request("screen"); if (disposed) await sentinel.release(); } catch { /* User/browser power policy. */ }
    };
    void acquire(); document.addEventListener("visibilitychange", acquire);
    return () => { disposed = true; document.removeEventListener("visibilitychange", acquire); void sentinel?.release(); };
  }, [active]);

  const select = (id: string | null) => { location.hash = id ? `job=${id}` : ""; setSelected(id); setError(""); };
  const action = async (path: string, body?: unknown, method = "POST") => {
    setBusy(true); setError("");
    try { await readApiResponse(await fetch(path, { method, ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}) }), "Could not complete this action"); }
    catch (reason) { setError(apiErrorMessage(reason, "Could not complete this action")); throw reason; }
    finally { setBusy(false); }
  };
  const start = async (selection: ReductionSelection | RefitSelection) => {
    if (!job) return;
    const report = job.sourceName.toLowerCase().endsWith(".txt");
    await action(`/api/jobs/${job.id}/${report ? "refit" : "run"}`, report ? { settings: selection } : { selection });
  };

  return <ExecutionContext value="browser"><div className="local-workspace">
    <header className="local-header"><a href="/observations/new" target="_blank" rel="noreferrer"><strong>Exoplanet World</strong></a>
      {workspace && <span>Observer {workspace.user.observerCode}</span>}<a className="text-button" href="/observations/new?execution=server" target="_blank" rel="noreferrer">Run on the server ↗</a><a className="text-button" href="/observations" target="_blank" rel="noreferrer">Open website ↗</a></header>
    <main className="product-page"><header className="page-head"><div><span className="micro-label">BROWSER WORKSPACE</span><h1>{job ? job.target || job.sourceName : "Reduce an observation"}</h1></div>
      {selected && <button className="secondary-button" disabled={busy || Boolean(active)} onClick={() => select(null)}>All browser observations</button>}</header>
      <p className="local-location" role="status">{message}</p>
      {!selected && <ExecutionChoice value="browser" disabled={busy} onChange={value => { if (value === "server") location.assign("/observations/new?execution=server"); }} />}
      {error && <p className="star-error local-alert" role="alert">{error} {!workspace && <><a href="/observations/new">Open sign in</a> · <button className="text-button" onClick={() => location.reload()}>Reload workspace</button></>}</p>}
      {workspace && !selected && <>
        <section className="local-card"><h2>Choose a ZIP or EXOTIC report</h2>
          <p>Keep this tab visible and your computer awake.</p>
          <label className="task-drop"><input type="file" accept=".zip,.txt" disabled={busy} onChange={event => {
            const file = event.target.files?.[0]; event.target.value = ""; if (!file) return;
            setBusy(true); setError("");
            void workspace.upload(file).then(record => select(record.id)).catch(reason => setError(apiErrorMessage(reason, "Could not save this observation"))).finally(() => setBusy(false));
          }} /><strong>{busy ? "Opening observation…" : "Choose observation"}</strong></label>
        </section>
        {jobs.length > 0 && <section className="local-card"><h2>Saved browser observations</h2><div className="local-jobs">{jobs.map(record => <button className="local-job" key={record.id} onClick={() => select(record.id)}><strong>{record.target || record.sourceName}</strong><span>{record.state} · {record.progress}%{record.synced ? " · Synced" : ""}</span><small>{record.sourceName}</small></button>)}</div></section>}
      </>}
      {workspace && selected && !job && <p>This observation is not saved in this browser profile. Open the browser where you started it, or choose the original data as a new observation.</p>}
      {workspace && job && <>
        <p>{job.sourceName}</p>
        {job.state === "ready" && !job.sourceName.toLowerCase().endsWith(".txt") && <label className="local-card browser-scale">Image scale (arcseconds per pixel)<input type="number" min="0.000001" max="999.999" step="any" value={job.pixelScale ?? ""} onChange={event => void workspace.setPixelScale(job, event.target.value === "" ? null : Number(event.target.value)).catch(reason => setError(apiErrorMessage(reason, "Could not save image scale")))} /><small>Read from the FITS header when available. Confirm it from the camera or telescope records.</small></label>}
        {job.state === "ready" && (job.sourceName.toLowerCase().endsWith(".txt") ? <ReportRefit job={job} observerCode={workspace.user.observerCode} disabled={busy} onStart={start} />
          : <ObservationSelection key={`${job.id}:${job.state}`} job={job} connected disabled={busy} onConnect={() => {}} onStart={start} />)}
        {active && <ReductionRun job={job} execution="browser" />}
        {(active || workspace.isBusy(job.id)) && <div className="task-controls"><button className="text-button" disabled={busy} onClick={() => void action(`/api/jobs/${job.id}/cancel`).catch(() => {})}>Stop</button></div>}

        {["failed", "cancelled"].includes(job.state) && <section className="local-card"><h2>{job.message}</h2><p role="alert">{job.error || "Original data and your saved review choices are preserved."}</p><button className="primary-button" disabled={busy} onClick={() => void action(`/api/jobs/${job.id}/retry`).catch(() => {})}>Restore observation and edit</button>
          {browserSourceNeedsReconnect(job) && <><p>The browser cannot read the saved file. Reconnect the original {job.sourceName.toLowerCase().endsWith(".txt") ? "report" : "ZIP"} to restore your saved review choices.</p>
          <label className="task-drop"><input type="file" accept={job.sourceName.toLowerCase().endsWith(".txt") ? ".txt" : ".zip"} disabled={busy} aria-label="Reconnect original file" onChange={event => {
            const file = event.target.files?.[0]; event.target.value = ""; if (!file) return;
            setBusy(true); setError("");
            void workspace.reconnectSource(job, file).catch(reason => setError(apiErrorMessage(reason, "Could not reconnect the original file"))).finally(() => setBusy(false));
          }} /><strong>{busy ? "Verifying original file…" : "Reconnect original file"}</strong></label></>}
        </section>}
        {job.state === "succeeded" && <section className="local-card"><h2>Review browser results</h2><p>{job.synced ? "Review your results before submitting to AAVSO." : "Download your results or retry saving them to your account."}</p>
          {job.artifacts.filter(item => item.kind === "plot" || item.kind === "image").map(item => {
            const url = workspace.urls.get(`${job.id}/${item.path}`);
            return url ? <figure key={item.path}><img src={url} alt={item.name} /></figure> : null;
          })}
          <div className="local-actions">{job.artifacts.filter(item => ["report", "package", "log"].includes(item.kind)).map(item => {
            const url = workspace.urls.get(`${job.id}/${item.path}`);
            return url ? <a key={item.path} className="secondary-button" href={url} download={item.name}>{item.name}</a> : null;
          })}</div>
          {job.synced ? <a className="primary-button" href={`/observations/${job.id}`} target="_blank" rel="noreferrer">Review and submit on the website ↗</a>
            : <button className="primary-button" disabled={busy} onClick={() => { setBusy(true); void workspace.syncResults(job).finally(() => setBusy(false)); }}>Retry result sync</button>}</section>}
        {job.syncError && <p className="star-error" role="alert">Account sync: {job.syncError}</p>}
        <details className="local-card"><summary>Browser EXOTIC log</summary><pre className="local-log">{job.logTail || "No EXOTIC log yet."}</pre></details>
        {!active && <button className="text-button" disabled={busy} onClick={() => {
          if (!window.confirm("Delete this observation’s files and results from this browser? Synced website results will remain.")) return;
          void action(`/api/jobs/${job.id}`, undefined, "DELETE").then(() => select(null)).catch(() => {});
        }}>Delete browser files</button>}
      </>}
    </main></div></ExecutionContext>;
}
createRoot(document.getElementById("root")!).render(<><NumberInputScrollGuard /><Workspace /></>);
