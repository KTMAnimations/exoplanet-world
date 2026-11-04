/* eslint-disable @next/next/no-html-link-for-pages, @next/next/no-img-element -- Bundled as a standalone local React app. */
import { useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { NumberInputScrollGuard } from "@/components/number-input-scroll-guard";
import { ObservationSelection } from "@/components/observation-selection";
import { InvestigationSiteContext } from "@/components/candidate-investigation-link";
import { ReportRefit } from "@/components/report-refit";
import { PublicArchiveBrowser } from "@/components/public-archive-browser";
import { QuickLookCurve } from "@/components/quick-look-curve";
import { LcoFilterRefit } from "@/components/lco-filter-refit";
import { KeepRunningTasks, type KeepRunningActivity } from "@/components/keep-running";
import { reductionProgress } from "@/lib/reduction-progress";
import { AstrometryAccountSettings } from "@/components/astrometry-account-settings";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { moonActivityText, moonTimingText, moonWorkText, type MoonProgress } from "@/lib/moons-progress";
import { useProgressClock } from "@/components/use-progress-clock";
import type { JobRecord } from "@/lib/jobs";
import type { ReductionSelection, RefitSelection } from "@/lib/reduction-selection";
import "@/app/globals.css";
import "./workspace.css";

type LocalJob = JobRecord & { synced: boolean; syncError: string; websiteUrl: string };
type Account = { server: string; user: { id: string; observerCode: string } | null; code: string | null;
  verificationUrl: string | null; revoked: boolean; error: string;
  moons?: { enabled: boolean; automatic: boolean; workers: number; max_workers: number; memory_mib: number; max_memory_mib: number;
    running_count: number; message: string; error: string; submitted: number;
    cache: { stored_bytes: number; limit_bytes: number }; tasks: (MoonProgress & { id: string; target: string; name: string; progress: number | null; message: string })[]; recent: { id: string; target: string; name: string; stage: string }[] };
  asteroids?: { enabled: boolean; workers: number; max_workers: number; running_count: number; error: string; mean_seconds: number | null;
    totals: { fields: number; failed: number; unmatched: number; catalog_match: number };
    slots: { index: number; state: string; message: string; field: { date: string; ra: number; dec: number } | null }[];
    recent: { search: { date: string; ra: number; dec: number }; state: string; tracks: Record<string, number>; reason?: string; seconds: number }[] };
  discovery?: { enabled: boolean; running: boolean; message: string; error: string;
    worker_count?: number; running_count?: number; synced_count?: number } };
const requestedJob = () => new URLSearchParams(location.hash.slice(1)).get("job");
async function post(path: string, body?: unknown) {
  return readApiResponse<{ job?: LocalJob }>(await fetch(path, { method: "POST", ...(body ? {
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  } : {}) }), "Could not complete this action");
}

function Workspace() {
  const [account, setAccount] = useState<Account | null>(null);
  const progressNow = useProgressClock(!!account?.moons?.enabled);
  const [jobs, setJobs] = useState<LocalJob[]>([]);
  const [selected, setSelected] = useState<string | null>(requestedJob);
  const [source, setSource] = useState<"upload" | "archive">("upload");
  const [error, setError] = useState("");
  const [connectionError, setConnectionError] = useState(false);
  const [busy, setBusy] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [logOpen, setLogOpen] = useState(false);
  const job = jobs.find(item => item.id === selected);
  const select = (id: string | null) => { setSelected(id); location.hash = id ? `job=${id}` : ""; setError(""); };
  const reload = useCallback(async () => {
    const [a, j] = await Promise.all([
      readApiResponse<Account>(await fetch("/api/local/account"), "Could not load the local connection"),
      readApiResponse<{ jobs: LocalJob[] }>(await fetch("/api/jobs"), "Could not load local observations"),
    ]);
    setAccount(a); setJobs(j.jobs); setConnectionError(false);
  }, []);
  useEffect(() => {
    let active = true, pending = false;
    const refresh = async () => { if (pending) return; pending = true;
      try { if (active) await reload(); } catch (reason) { if (active) { setConnectionError(true); setError(apiErrorMessage(reason, "The local helper stopped. Restart it to continue.")); } }
      finally { pending = false; } };
    void refresh(); const timer = setInterval(refresh, 3000);
    const hash = () => setSelected(requestedJob()); window.addEventListener("hashchange", hash);
    return () => { active = false; clearInterval(timer); window.removeEventListener("hashchange", hash); };
  }, [reload]);
  const action = async (path: string, body?: unknown) => {
    setBusy(true); setError("");
    try { const result = await post(path, body); await reload(); return result; }
    catch (reason) { setError(apiErrorMessage(reason, "Could not complete this action")); throw reason; }
    finally { setBusy(false); }
  };
  const upload = (file: File) => {
    setError(""); setUploadProgress(0);
    const xhr = new XMLHttpRequest(); xhr.open("POST", "/api/jobs");
    xhr.setRequestHeader("x-file-name", encodeURIComponent(file.name));
    xhr.upload.onprogress = event => { if (event.lengthComputable) setUploadProgress(Math.round(event.loaded / event.total * 100)); };
    xhr.onerror = () => { setUploadProgress(null); setError("The local helper stopped while reading this observation. Restart it and retry."); };
    xhr.onload = () => { setUploadProgress(null);
      try { const result = JSON.parse(xhr.responseText); if (xhr.status >= 400) throw new Error(result.error || result.detail || "Could not read this observation");
        setJobs(current => [result.job, ...current]); select(result.job.id); }
      catch (reason) { setError(apiErrorMessage(reason, "Could not read this observation")); } };
    xhr.send(file);
  };
  const start = async (selection: ReductionSelection | RefitSelection) => {
    if (!job) return;
    const refit = job.sourceName.toLowerCase().endsWith(".txt");
    await action(`/api/jobs/${job.id}/${refit ? "refit" : "run"}`, refit ? { settings: selection } : { selection });
  };
  const active = job && ["queued", "running"].includes(job.state);
  const progressTasks: (KeepRunningActivity & { id: string })[] = [
    ...jobs.filter(item => ["queued", "running"].includes(item.state)).map(item => ({
      id: `observation:${item.id}`, title: item.target || item.sourceName, message: item.message, percent: reductionProgress(item.message)?.percent ?? null,
    })),
    ...(uploadProgress !== null ? [{ id: "upload", title: "Opening observation", message: "Reading file", percent: uploadProgress }] : []),
    ...(account?.moons?.tasks ?? []).map(task => ({ id: `moon:${task.id}`, title: `Exomoons · ${task.name}`, message: moonActivityText(task, progressNow), percent: task.progress, showPercent: false })),
    ...(account?.moons?.enabled && !account.moons.tasks.length ? [{ id: "moons", title: "Exomoons", message: account.moons.message, percent: null }] : []),
    ...(account?.asteroids?.slots ?? []).filter(slot => slot.field).map(slot => ({ id: `asteroids:${slot.index}`, title: `Asteroids · ${slot.field!.date}`, message: slot.message, percent: null })),
    ...(account?.discovery?.enabled || account?.discovery?.running ? [{ id: "discovery", title: "TESS Discovery", message: account.discovery.message, percent: null }] : []),
  ].map(task => ({ ...task, runtime: "helper", ...(connectionError ? { message: "Helper disconnected. Reconnecting…", percent: null } : {}) }));
  return <InvestigationSiteContext value={account?.server || "https://exoplanet.world"}><div className="local-workspace">
    <header className="local-header"><a href="/" onClick={event => { event.preventDefault(); select(null); }}><strong>Exoplanet World</strong><span>On this computer</span></a>
      {account?.user && <span>Observer {account.user.observerCode}</span>}
      <KeepRunningTasks activities={progressTasks} />
      <a className="text-button" href={account?.server || "https://exoplanet.world"} target="_blank" rel="noreferrer">Open website ↗</a></header>
    <main className="product-page">
      <header className="page-head"><div><span className="micro-label">LOCAL WORKSPACE</span><h1>{job ? job.target || job.sourceName : "Reduce an observation"}</h1></div>
        {selected && <button className="secondary-button" disabled={busy || uploadProgress !== null} onClick={() => select(null)}>All local observations</button>}</header>
      {!account && <p role="status">Opening the local workspace…</p>}
      {account && (!account.user || account.revoked) && <section className="local-card"><h2>Connect this computer</h2>
        <p>Connect your Exoplanet World account to save your results.</p>
        {account.code && account.verificationUrl ? <><p className="local-code">{account.code.slice(0, 5)}–{account.code.slice(5)}</p>
          <a className="primary-button" href={account.verificationUrl} target="_blank" rel="noreferrer">Approve this computer on the website ↗</a>
          <p>Sign in with the AAVSO account that should own these observations. This code expires after ten minutes.</p>
          <button className="text-button" disabled={busy} onClick={() => void action("/api/local/connect").catch(() => {})}>Request a new code</button></>
          : <button className="primary-button" disabled={busy} onClick={() => void action("/api/local/connect").catch(() => {})}>Connect account</button>}
        {account.revoked && <p>This computer’s connection expired or was revoked. Reconnect to sync results.</p>}</section>}
      {error && <p className="star-error local-alert" role="alert">{error}</p>}
      {account?.error && <p className="local-alert" role="status">{account.error}</p>}
      {account?.user && !account.revoked && account.moons && <section className="local-card" id="moons"><h2>Exomoons</h2>
        <p role="status">{account.moons.message}</p>
        <div className="local-actions">
          <button className="primary-button" disabled={busy} onClick={() => void action('/api/local/moons', { enabled: !account.moons!.enabled }).catch(() => {})}>{account.moons.enabled ? 'Pause Exomoons' : 'Start Exomoons'}</button>
          <a className="secondary-button" href={`${account.server}/moons`} target="_blank" rel="noreferrer">View the survey ↗</a>
        </div>
        <p>{account.moons.running_count} of {account.moons.workers} workers active · {account.moons.submitted} contributions accepted</p>
        {account.moons.tasks.map(task => <div className="local-moons-task" key={task.id}>
          <a href={`${account.server}/moons/${task.target}`} target="_blank" rel="noreferrer">{task.name} ↗</a>
          <span>{task.message}</span><progress max={100} value={task.progress ?? undefined} aria-label={`${task.name}: ${task.message}`} />
          {moonWorkText(task) && <small>{moonWorkText(task)}</small>}
          {moonTimingText(task, progressNow) && <small>{moonTimingText(task, progressNow)}</small>}
        </div>)}
        {account.moons.error && <p className="star-error" role="alert">{account.moons.error}</p>}
        <details><summary>Resource settings</summary>
          <label><input type="checkbox" checked={account.moons.automatic} disabled={busy || account.moons.enabled}
            onChange={event => void action('/api/local/moons', { enabled: false, automatic: event.target.checked }).catch(() => {})} />Automatic CPU and memory</label>
          {account.moons.automatic ? <p>Up to {account.moons.workers} parallel tasks. Memory adapts to available RAM, with room for other apps. Orbital fits and recovery tests included.</p> : <div className="local-moons-settings">
            <label>CPU workers<select aria-label="Exomoons CPU workers" disabled={busy || account.moons.enabled}
              value={account.moons.workers} onChange={event => void action('/api/local/moons', { enabled: false, workers: Number(event.target.value) }).catch(() => {})}>
              {Array.from({ length: account.moons.max_workers }, (_, i) => i + 1).map(n => <option key={n} value={n} disabled={n * account.moons!.memory_mib > account.moons!.max_memory_mib}>{n}</option>)}
            </select></label>
            <label>RAM per worker<select aria-label="Exomoons RAM per worker" disabled={busy || account.moons.enabled}
              value={account.moons.memory_mib} onChange={event => void action('/api/local/moons', { enabled: false, memory_mib: Number(event.target.value) }).catch(() => {})}>
              {[256,512,1024,2048,4096,8192,16384,32768].filter(n => n <= account.moons!.max_memory_mib).map(n => <option key={n} value={n} disabled={n * account.moons!.workers > account.moons!.max_memory_mib}>{n < 1024 ? `${n} MiB` : `${n/1024} GiB`}</option>)}
            </select></label>
          </div>}
          <p>Pause to change settings. Observations take priority.</p>
        </details>
        {!!account.moons.recent?.length && <details><summary>Completed tasks</summary>{account.moons.recent.map(run => <p key={run.id}><a href={run.stage.includes('control') ? `${account.server}/moons/${run.target}#sensitivity` : `${account.server}/moons/${run.target}/runs/${run.id}#light-curves`} target="_blank" rel="noreferrer">{run.name} · View results ↗</a></p>)}</details>}
      </section>}
      {account?.user && !account.revoked && account.asteroids && <section className="local-card" id="asteroids"><h2>Asteroids</h2>
        <p role="status">{account.asteroids.enabled ? `${account.asteroids.running_count} of ${account.asteroids.workers} workers searching public DECam fields` : "Paused"}</p>
        <div className="local-actions">
          <button className="primary-button" disabled={busy} onClick={() => void action('/api/local/asteroids', { enabled: !account.asteroids!.enabled }).catch(() => {})}>{account.asteroids.enabled ? 'Pause asteroid search' : 'Start asteroid search'}</button>
          <a className="secondary-button" href={`${account.server}/asteroids`} target="_blank" rel="noreferrer">Review candidates ↗</a>
        </div>
        {account.asteroids.totals.fields + account.asteroids.totals.failed > 0 && <p>{account.asteroids.totals.fields} fields searched this session · {account.asteroids.totals.unmatched} unmatched · {account.asteroids.totals.catalog_match} known{account.asteroids.totals.failed ? ` · ${account.asteroids.totals.failed} unusable` : ""}{account.asteroids.mean_seconds ? ` · ${(account.asteroids.mean_seconds / 60).toFixed(1)} min per field` : ""}</p>}
        {account.asteroids.slots.filter(slot => slot.field).map(slot => <p key={slot.index}>{slot.field!.date} · RA {slot.field!.ra.toFixed(2)}° · Dec {slot.field!.dec.toFixed(2)}° · {slot.message}</p>)}
        {account.asteroids.error && <p className="star-error" role="alert">{account.asteroids.error}</p>}
        <label>Workers <select aria-label="Asteroid workers" disabled={busy || account.asteroids.enabled} value={account.asteroids.workers}
          onChange={event => void action('/api/local/asteroids', { enabled: false, workers: Number(event.target.value) }).catch(() => {})}>
          {Array.from({ length: account.asteroids.max_workers }, (_, i) => i + 1).map(n => <option key={n} value={n}>{n}</option>)}</select></label>
        {!!account.asteroids.recent.length && <details><summary>Recent fields</summary>{account.asteroids.recent.map((entry, i) => <p key={i}>{entry.search.date} · RA {entry.search.ra.toFixed(2)}° · {entry.state === 'failed' ? entry.reason : `${entry.tracks.unmatched ?? 0} unmatched, ${entry.tracks.catalog_match ?? 0} known`} · {Math.round(entry.seconds)} s</p>)}</details>}
      </section>}
      {account?.user && !account.revoked && <section className="local-card"><h2>Shared discovery survey</h2>
        <p role="status">{account.discovery?.message || "Connecting to discovery…"}</p>
        {account.discovery?.worker_count !== undefined && <p>{account.discovery.running_count ?? (account.discovery.running ? 1 : 0)} of {account.discovery.worker_count} {account.discovery.worker_count === 1 ? "worker" : "workers"} searching{account.discovery.synced_count !== undefined ? ` · ${account.discovery.synced_count} ${account.discovery.synced_count === 1 ? "search" : "searches"} synced this session` : ""}</p>}
        {account.discovery?.error && <p className="star-error">{account.discovery.error}</p>}
        <p>Discovery runs parallel searches within this computer’s CPU and memory capacity on macOS or Linux, and yields to local observations. Keep the helper running and this computer awake.</p>
        <a className="secondary-button" href={`${account.server}/discover`} target="_blank" rel="noreferrer">Manage discovery on the website ↗</a>
      </section>}
      {account?.user && !job && !selected && <>
        <section className="local-card"><h2>Choose data</h2><p>Keep the helper running and your computer awake until the reduction finishes.</p>
          <div className="record-tabs" role="group" aria-label="Observation source"><button className={source === "upload" ? "active" : ""} onClick={() => setSource("upload")}>ZIP or report</button><button className={source === "archive" ? "active" : ""} onClick={() => setSource("archive")}>Public archive</button></div>
          {source === "upload" ? <label className="task-drop"><input type="file" accept=".zip,.txt" disabled={uploadProgress !== null} onChange={event => { const file = event.target.files?.[0]; if (file) upload(file); event.target.value = ""; }} />
            <strong>{uploadProgress === null ? "Choose a ZIP or EXOTIC report" : `Reading observation · ${uploadProgress}%`}</strong></label>
            : <PublicArchiveBrowser key={account?.user?.id ?? "signed-out"} onImported={record => { setJobs(current => [record as LocalJob, ...current]); select(record.id); }} />}</section>
        {jobs.length > 0 && <section className="local-card"><h2>Local observations</h2><div className="local-jobs">{jobs.map(record => <button className="local-job" key={record.id} onClick={() => select(record.id)}><strong>{record.target || record.sourceName}</strong><span>{record.state} · {record.progress}%{record.synced ? " · Synced" : ""}</span><small>{record.sourceName}</small></button>)}</div></section>}
      </>}
      {selected && !job && account?.user && <p>This observation is unavailable in this local workspace. Select it from the local observations list.</p>}
      {job && <>
        <p className="local-location">{job.sourceName}</p>
        {job.syncError && job.state !== "succeeded" && <p className="star-error" role="alert">Sync: {job.syncError}</p>}
        {job.state === "ready" && (job.sourceName.toLowerCase().endsWith(".txt") ? <ReportRefit job={job} observerCode={account?.user?.observerCode ?? null} disabled={busy} onStart={start} />
          : <ObservationSelection key={`${job.id}:${job.state}`} localHelper job={job} connected={Boolean(account?.user)} disabled={busy} onConnect={() => {}} onStart={start} />)}
        {active && <section className="local-card" aria-live="polite"><h2>{job.message}</h2><progress max={100} value={job.progress} /><p>{job.progress}% · Running on this computer</p>
          {job.progress >= 19 && <QuickLookCurve jobId={job.id} />}
          <button className="secondary-button" disabled={busy} onClick={() => void action(`/api/jobs/${job.id}/${job.progress >= 19 ? "stop-and-edit" : "cancel"}`).catch(() => {})}>{job.progress >= 19 ? "Stop and edit" : "Cancel inspection"}</button></section>}
        {["failed", "cancelled"].includes(job.state) && <section className="local-card"><h2>{job.message}</h2>{job.error && <p role="alert">{job.error}</p>}
          {job.state === "failed" ? <button className="primary-button" disabled={busy} onClick={() => void action(`/api/jobs/${job.id}/retry`).catch(() => {})}>Retry inspection</button>
            : <button className="primary-button" disabled={busy} onClick={() => void action(`/api/jobs/${job.id}/stop-and-edit`).catch(() => {})}>Edit observation</button>}</section>}
        {job.state === "succeeded" && <section className="local-card"><h2>Review your results</h2>
          <p>{job.synced ? "Review your results before submitting to AAVSO." : "The reduction finished. Results will sync when the website is reachable."}</p>
          {job.syncError && <p className="star-error" role="alert">{job.syncError}</p>}
          {job.artifacts.filter(item => item.kind === "plot" || item.kind === "image").map(item => <figure key={item.path}><img alt={item.name} src={`/api/jobs/${job.id}/artifacts/${item.path.split("/").map(encodeURIComponent).join("/")}`} /></figure>)}
          <div className="local-actions">{job.artifacts.filter(item => ["report", "package", "log"].includes(item.kind)).map(item => <a key={item.path} className="secondary-button" href={`/api/jobs/${job.id}/artifacts/${item.path.split("/").map(encodeURIComponent).join("/")}`} download>{item.name}</a>)}</div>
          {job.sourceName.startsWith("LCO-") && <LcoFilterRefit jobId={job.id} previousError={job.error} />}
          {job.synced ? <a className="primary-button" href={job.websiteUrl} target="_blank" rel="noreferrer">Review and submit on the website ↗</a>
            : <button className="primary-button" disabled={busy} onClick={() => void action("/api/local/sync").catch(() => {})}>Retry result sync</button>}</section>}
        <details className="local-card" open={logOpen} onToggle={event => setLogOpen(event.currentTarget.open)}><summary>EXOTIC log</summary><pre className="local-log">{job.logTail || "No EXOTIC log yet."}</pre></details>
        {!active && <button className="text-button" disabled={busy} onClick={async () => {
          if (!window.confirm("Delete this observation’s original files and results from this computer? Synced website results will remain.")) return;
          setBusy(true);
          try { await readApiResponse(await fetch(`/api/jobs/${job.id}`, { method: "DELETE" }), "Could not delete local files"); select(null); await reload(); }
          catch (reason) { setError(apiErrorMessage(reason, "Could not delete local files")); }
          finally { setBusy(false); }
        }}>Delete local files</button>}
      </>}
      {account?.user && <section className="local-card" id="astrometry-settings"><h2>Optional image aids</h2><p>An Astrometry.net key entered here is stored only on this computer. Installed ASTAP or Astrometry.net engines can also be configured in the helper’s launch options.</p><AstrometryAccountSettings accountId={account.user.id} /></section>}
    </main>
  </div></InvestigationSiteContext>;
}

createRoot(document.getElementById("root")!).render(<><NumberInputScrollGuard /><Workspace /></>);
