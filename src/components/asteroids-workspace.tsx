"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import Image from "next/image";
import { ArrowLeft, ArrowRight, Check, Download, LoaderCircle, Pause, Play, RefreshCw, X, HelpCircle, LockKeyhole } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { type AsteroidCatalog, type AsteroidDecision, type AsteroidJob, type AsteroidTrack } from "@/lib/asteroids";
import { PrivateWorkspacePrompt, usePrivateWorkspaceAccess } from "./private-workspace-access";
import styles from "./asteroids.module.css";

async function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  return readApiResponse<T>(await fetch(`/api/asteroids/${path}`, { method, cache: "no-store", signal: AbortSignal.timeout(35_000),
    ...(method !== "GET" ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) } : {}) }), "Could not load asteroid evidence");
}
const timestamp = (value: string) => `${value.slice(0, 10)} · ${value.slice(11, 19)} UTC`;

export function AsteroidsPage(props: { userId?: string; accountLoading: boolean; onSignIn: () => void }) {
  return <PrivateAsteroids key={props.userId ?? "signed-out"} {...props} />;
}

function PrivateAsteroids({ userId, accountLoading, onSignIn }: { userId?: string; accountLoading: boolean; onSignIn: () => void }) {
  const access = usePrivateWorkspaceAccess();
  return <div className={`product-page ${styles.page}`}>
    <header className={`page-head ${styles.pageHead}`}><div><h1>Asteroids</h1><p className={styles.source}><a href="https://datalab.noirlab.edu/docs/manual/UsingAstroDataLab/DataAccessInterfaces/SimpleImageAccessSIA/SimpleImageAccessSIA.html" target="_blank" rel="noreferrer">DECam / NOIRLab ↗</a><span>Public archive</span></p></div>
      {userId && access.unlocked && <button className="secondary-button" disabled={access.busy} onClick={() => void access.lock()}><LockKeyhole size={14} /> Lock</button>}
    </header>
    {access.unlocked && access.error && <p className={styles.error} role="alert">{access.error}</p>}
    {accountLoading ? <p role="status">Loading…</p> : access.checking || !userId || !access.unlocked ? <PrivateWorkspacePrompt access={access} title="asteroids" onSignIn={onSignIn} /> : <AsteroidsWorkspace userId={userId} />}
  </div>;
}

function AsteroidsWorkspace({ userId }: { userId: string }) {
  const [catalog, setCatalog] = useState<AsteroidCatalog | null>(null);
  const [jobs, setJobs] = useState<AsteroidJob[]>([]);
  const [selected, setSelected] = useState("");
  const [job, setJob] = useState<AsteroidJob | null>(null);
  const [dataset, setDataset] = useState("");
  const [search, setSearch] = useState("");
  const [source, setSource] = useState("images");
  const [field, setField] = useState({ date: "", ra: "", dec: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const chooser = useRef<HTMLDetailsElement>(null);
  const mounted = useRef(true);
  const selectionKey = `asteroids-selected-${userId}`;
  const updating = !job || job.id !== selected || ["queued", "running"].includes(job.state)
    || !!job.result?.tracks.some(track => ["queued", "loading"].includes(track.images.state));
  const load = useCallback(async () => {
    try {
      const [data, saved] = await Promise.all([api<AsteroidCatalog>("catalog"), api<{ items: AsteroidJob[] }>("jobs")]);
      if (!mounted.current) return;
      setCatalog(data); setJobs(saved.items); setDataset(value => value || data.default);
      let previous = "";
      try { previous = sessionStorage.getItem(selectionKey) ?? ""; } catch { /* Storage may be disabled. */ }
      setSelected(value => value || saved.items.find(item => item.id === previous)?.id || saved.items[0]?.id || ""); setError("");
    } catch (error) { if (mounted.current) setError(apiErrorMessage(error, "Could not load the archive list")); }
  }, [selectionKey]);
  useEffect(() => {
    if (selected) { try { sessionStorage.setItem(selectionKey, selected); } catch { /* Review remains usable without storage. */ } }
  }, [selected, selectionKey]);
  useEffect(() => { mounted.current = true; const timer = window.setTimeout(() => void load(), 0); return () => { mounted.current = false; window.clearTimeout(timer); }; }, [load]);
  useEffect(() => {
    if (!selected) return;
    let stopped = false, pending = false;
    const poll = async () => {
      if (pending || stopped) return;
      pending = true;
      try { const next = await api<AsteroidJob>(`jobs/${selected}`); if (!stopped) { setJob(next); setError(""); } }
      catch (error) { if (!stopped) setError(apiErrorMessage(error, "Could not refresh this sequence")); }
      finally { pending = false; }
    };
    void poll();
    const focus = () => void poll();
    window.addEventListener("focus", focus);
    const timer = updating ? window.setInterval(() => { if (!document.hidden) void poll(); }, 3000) : undefined;
    return () => { stopped = true; window.clearInterval(timer); window.removeEventListener("focus", focus); };
  }, [selected, updating]);
  const refresh = async () => {
    const next = await api<AsteroidJob>(`jobs/${selected}`);
    if (mounted.current) setJob(next);
  };
  const create = async () => {
    setBusy(true); setError("");
    try { const next = await api<AsteroidJob>("jobs", "POST", source === "images" ? { search: { date: field.date, ra: Number(field.ra), dec: Number(field.dec) } } : { dataset }); setJob(next); setSelected(next.id); if (chooser.current) chooser.current.open = false; await load(); }
    catch (error) { setError(apiErrorMessage(error, "Could not load this sequence")); }
    finally { setBusy(false); }
  };
  const action = async (action: "retry" | "cancel") => {
    setBusy(true);
    try { setJob(await api<AsteroidJob>(`jobs/${selected}`, "POST", { action })); setError(""); }
    catch (error) { setError(apiErrorMessage(error, "Could not update this sequence")); }
    finally { setBusy(false); }
  };
  const remove = async () => {
    setBusy(true);
    try { await api(`jobs/${selected}`, "DELETE"); setSelected(""); setJob(null); await load(); }
    catch (error) { setError(apiErrorMessage(error, "Could not remove this sequence")); }
    finally { setBusy(false); }
  };
  const choices = catalog?.items.filter(item => `${item.date} ${item.id}`.toLowerCase().includes(search.toLowerCase())).slice(0, 100) ?? [];
  const current = catalog?.items.find(item => item.id === dataset);
  const readyJob = job?.id === selected ? job : null;
  const label = (item: AsteroidJob) => item.search ? `${item.search.date} · ${item.search.ra}°, ${item.search.dec}°` : `${catalog?.items.find(c => c.id === item.dataset)?.date ?? item.dataset} · ${item.dataset.split("-").at(-1)}`;
  return <div className={styles.workspace}>

    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button></p>}
    {!catalog && !error && <p role="status"><LoaderCircle size={16} className="spin" /> Loading…</p>}
    {catalog && <details ref={chooser} className={styles.sequence} open={!selected || undefined}><summary>{readyJob ? label(readyJob) : "Search images"}</summary>
    {jobs.length > 0 && <label className={styles.saved}>Saved search<select aria-label="Saved sequence" value={selected} onChange={event => { setSelected(event.target.value); setJob(null); }}>{jobs.map(item => <option key={item.id} value={item.id}>{label(item)}</option>)}</select></label>}
      <label className={styles.saved}>Source<select aria-label="Asteroid source" value={source} onChange={event => setSource(event.target.value)}><option value="images">Search images · 6′ field</option><option value="catalog">Previously detected objects</option></select></label>
      {source === "images" ? <form className={`${styles.choose} ${styles.fieldSearch}`} onSubmit={event => { event.preventDefault(); void create(); }}>
        <label>UTC date<input required type="date" min="2012-01-01" value={field.date} onChange={event => setField({ ...field, date: event.target.value })} /></label>
        <label>RA (°)<input required type="number" min="0" max="359.9999999" step="any" value={field.ra} onChange={event => setField({ ...field, ra: event.target.value })} /></label>
        <label>Dec (°)<input required type="number" min="-75" max="75" step="any" value={field.dec} onChange={event => setField({ ...field, dec: event.target.value })} /></label>
        <button className="primary-button" disabled={busy} type="submit">{busy ? <LoaderCircle size={16} className="spin" /> : <ArrowRight size={16} />} Search</button>
      </form> : <div className={styles.choose}><label>Find date or field<input type="search" value={search} onChange={event => setSearch(event.target.value)} placeholder="2016-05-04" /></label>
        <label>Sequence<select value={dataset} onChange={event => setDataset(event.target.value)}>
          {current && !choices.some(item => item.id === dataset) && <option value={dataset}>{current.date} · {current.id.split("-").at(-1)} · {current.exposures} exposures</option>}
          {choices.map(item => <option key={item.id} value={item.id}>{item.date} · {item.id.split("-").at(-1)} · {item.exposures} exposures</option>)}
        </select></label><button className="primary-button" disabled={busy || !dataset} onClick={() => void create()}>{busy ? <LoaderCircle size={16} className="spin" /> : <ArrowRight size={16} />} Load sequence</button></div>}
      {source === "catalog" && search && !choices.length && <p>No matching sequences.</p>}
      {readyJob && <button className={`text-button ${styles.remove}`} disabled={busy || ["queued", "running"].includes(readyJob.state)} onClick={() => void remove()}>Remove saved sequence</button>}
    </details>}
    {selected && !readyJob && <p className={styles.wait} role="status"><LoaderCircle className="spin" size={18} /> Loading…</p>}
    {readyJob && readyJob.state !== "ready" && <div className={styles.wait} role="status">
      {["queued", "running"].includes(readyJob.state) && <LoaderCircle className="spin" size={22} />}<p>{readyJob.message}</p>
      {["failed", "cancelled"].includes(readyJob.state) ? <button className="secondary-button" disabled={busy} onClick={() => void action("retry")}><RefreshCw size={15} /> Retry</button> : <button className="text-button" disabled={busy} onClick={() => void action("cancel")}>Stop</button>}
    </div>}
    {readyJob?.state === "ready" && readyJob.result && <><p className={styles.source}>{readyJob.mode === "images" ? "Measured from images · candidates require confirmation" : "Previously detected objects"}</p><Review key={readyJob.id} job={readyJob} onRefresh={refresh} /></>}
    <footer className={styles.links}>
      {readyJob && <a href={`/api/asteroids/jobs/${readyJob.id}/export`} download><Download size={14} /> Export</a>}
      {readyJob?.state === "ready" && !!readyJob.result?.known_object_failures?.length && <button className="text-button" disabled={busy} onClick={() => void action("retry")}>Retry known-object checks</button>}
      <a href="https://github.com/KTMAnimations/exoplanet-world/blob/main/docs/asteroids-benchmark.md" target="_blank" rel="noreferrer">Accuracy benchmark ↗</a>
    </footer>
  </div>;
}

function Review({ job, onRefresh }: { job: AsteroidJob; onRefresh: () => Promise<void> }) {
  const [index, setIndex] = useState(0);
  const [group, setGroup] = useState("all");
  const tracks = job.result!.tracks.filter(t => group === "all" || (group === "known" ? t.catalog_status === "catalog_match" : t.catalog_status !== "catalog_match"));
  const current = tracks[Math.min(index, Math.max(0, tracks.length - 1))];
  const next = tracks[Math.min(index, Math.max(0, tracks.length - 1)) + 1];
  const prefetched = useRef(new Set<string>());
  useEffect(() => {
    if (current?.images.state !== "ready" || !next || next.images.state !== "not_loaded" || prefetched.current.has(next.id)) return;
    prefetched.current.add(next.id);
    void api(`jobs/${job.id}/tracks/${next.id}/images`, "POST").then(onRefresh).catch(() => {
      // A failed warm-up must not prevent the selected object's normal retry.
      prefetched.current.delete(next.id);
    });
  }, [current?.images.state, next, job.id, onRefresh]);
  return <section aria-label="Asteroid review">
    <div className={styles.reviewHeading}><select aria-label="Track group" value={group} onChange={e => { setGroup(e.target.value); setIndex(0); }}><option value="all">All objects</option><option value="unidentified">{job.mode === "images" ? "Unconfirmed" : "No consistent catalog ID"}</option><option value="known">Catalog matches</option></select>
      <div className={styles.navigation}><button className="secondary-button" aria-label="Previous object" disabled={!index} onClick={() => setIndex(i => i - 1)}><ArrowLeft size={16} /></button><span>{tracks.length ? Math.min(index + 1, tracks.length) : 0} / {tracks.length}</span><button className="secondary-button" aria-label="Next object" disabled={index >= tracks.length - 1} onClick={() => setIndex(i => i + 1)}><ArrowRight size={16} /></button></div>
    </div>
    {current ? <Track key={current.id} track={current} jobId={job.id} onRefresh={onRefresh} /> : <p className={styles.wait}>{job.mode === "images" && !job.result!.tracks.length ? "No candidates passed the checks. Faint or fast objects may be missed." : "No objects in this group."}</p>}
  </section>;
}

const motionQuery = "(prefers-reduced-motion: reduce)";
const subscribeMotion = (update: () => void) => {
  const media = window.matchMedia(motionQuery);
  media.addEventListener("change", update);
  return () => media.removeEventListener("change", update);
};
const reducedMotion = () => window.matchMedia(motionQuery).matches;

function Track({ track, jobId, onRefresh }: { track: AsteroidTrack; jobId: string; onRefresh: () => Promise<void> }) {
  const [frame, setFrame] = useState(0), [playback, setPlayback] = useState<"auto" | "play" | "pause">("auto");
  const [inverted, setInverted] = useState(false), [marker, setMarker] = useState(true);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [requested, setRequested] = useState(false);
  const [imageError, setImageError] = useState(false), [attempt, setAttempt] = useState(0);
  const [loaded, setLoaded] = useState<Set<number>>(() => new Set());
  const reduceMotion = useSyncExternalStore(subscribeMotion, reducedMotion, () => true);
  const count = track.observations.length;
  const prefix = `jobs/${jobId}/tracks/${track.id}`;
  const imagesReady = track.images.state === "ready" && count > 1 && track.images.frames?.length === count;
  const canPlay = imagesReady && !imageError && loaded.size === count;
  const playing = canPlay && (playback === "play" || (playback === "auto" && !reduceMotion));
  const loadImages = useCallback(async () => {
    setRequested(true); setError(""); setImageError(false); setLoaded(new Set()); setAttempt(a => a + 1);
    try { await api(`${prefix}/images`, "POST"); await onRefresh(); }
    catch (error) { setError(apiErrorMessage(error, "Could not retrieve the images")); setRequested(false); }
  }, [prefix, onRefresh]);
  const once = useRef(false);
  useEffect(() => { if (!once.current && track.images.state === "not_loaded") { once.current = true; void loadImages(); } }, [track.images.state, loadImages]);
  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => { if (!document.hidden) setFrame(f => (f + 1) % count); }, 650);
    return () => window.clearInterval(timer);
  }, [playing, count]);
  const decide = async (decision: AsteroidDecision) => {
    if (!canPlay) return;
    setBusy(true); setError("");
    try { await api(`${prefix}/review`, "POST", { decision }); await onRefresh(); }
    catch (error) { setError(apiErrorMessage(error, "Your decision was not saved. Retry.")); }
    finally { setBusy(false); }
  };
  const shown = track.images.frames?.[frame];
  const step = (change: number) => { setPlayback("pause"); setFrame(f => (f + count + change) % count); };
  const toggle = () => setPlayback(playing ? "pause" : "play");
  const unavailable = imageError || track.images.state === "unavailable" || (track.images.state === "ready" && !imagesReady);
  return <>
    {imagesReady && !imageError ? <div className={styles.review}>
      <div className={styles.viewer}>
        <div className={styles.image} tabIndex={0} role="group" aria-label="Exposure viewer. Space to play or pause; left and right arrows change frames." onKeyDown={event => { if (!canPlay || event.target !== event.currentTarget) return; if (event.key === " ") { event.preventDefault(); toggle(); } if (event.key === "ArrowLeft") { event.preventDefault(); step(-1); } if (event.key === "ArrowRight") { event.preventDefault(); step(1); } }}>
          {/* Preload the complete sequence before blinking or allowing a review. */}
          {track.images.frames!.map((item, i) => <Image unoptimized loading="eager" key={`${attempt}-${i}`} src={`/api/asteroids/${prefix}/frames/${i}`} alt={`DECam exposure ${i + 1}, ${timestamp(track.observations[i].date_utc)}`} width={item.width} height={item.width} className={`${styles.frame} ${inverted ? styles.inverted : ""}`} style={{ visibility: canPlay && frame === i ? "visible" : "hidden" }} onLoad={() => setLoaded(previous => new Set([...previous, i]))} onError={() => setImageError(true)} />)}
          {!canPlay && <span className={styles.imageLoading} role="status"><LoaderCircle className="spin" size={18} /> Loading images…</span>}
          {canPlay && marker && shown && <span className={styles.marker} aria-hidden="true" style={{ left: `${shown.marker[0] / shown.width * 100}%`, top: `${shown.marker[1] / shown.width * 100}%` }} />}
          {canPlay && <span className={styles.orientation}>N ↑ &nbsp; E ←</span>}
        </div>
        <div className={styles.playback}><button className="secondary-button" disabled={!canPlay} aria-label={playing ? "Pause frames" : "Play frames"} onClick={toggle}>{playing ? <Pause size={17} /> : <Play size={17} />}</button><button className="text-button" disabled={!canPlay} aria-label="Previous frame" onClick={() => step(-1)}><ArrowLeft size={16} /></button><label className={styles.scrub}><span>{frame + 1} / {count}</span><input type="range" disabled={!canPlay} aria-label="Exposure frame" min={0} max={count - 1} value={frame} onChange={e => { setPlayback("pause"); setFrame(Number(e.target.value)); }} /></label><button className="text-button" disabled={!canPlay} aria-label="Next frame" onClick={() => step(1)}><ArrowRight size={16} /></button></div>
        <p className={styles.frameTime}>{timestamp(track.observations[frame].date_utc)}</p>
        <div className={styles.displayOptions}><label><input type="checkbox" checked={inverted} onChange={e => setInverted(e.target.checked)} /> Invert</label><label><input type="checkbox" checked={marker} onChange={e => setMarker(e.target.checked)} /> Position</label><span>{shown ? (shown.scale_arcsec_pixel * shown.width).toFixed(0) : "—"}″ across</span></div>
      </div>
      {canPlay && <aside className={styles.assessment}>
        <span className={styles.catalog}>{track.catalog_status === "catalog_match" ? `Catalog match${track.catalog_id ? ` · ${track.catalog_id}` : ""}` : track.catalog_status === "unmatched" ? "No known match · unconfirmed" : track.catalog_status === "unchecked" ? "Known-object check incomplete" : track.catalog_status === "ambiguous" ? "Possible known object" : track.catalog_status === "conflicting_labels" ? "Conflicting catalog IDs" : "No catalog ID"}</span>
        <h2>Moving object?</h2>
        <div className={styles.decisions}>{([
          ["keep", "Keep", Check], ["artifact", "Artifact", X], ["unsure", "Unsure", HelpCircle],
        ] as const).map(([decision, label, Icon]) => <button key={decision} disabled={busy} aria-pressed={track.review?.decision === decision} onClick={() => void decide(decision)}><Icon size={17} />{label}</button>)}</div>
        <p className={styles.savedDecision} role="status">{busy ? "Saving…" : track.review && track.review.decision !== "unreviewed" ? <>Saved privately. <button className="text-button" onClick={() => void decide("unreviewed")}>Undo</button></> : null}</p>
      </aside>}
    </div> : <div className={styles.wait} role="status">
      {unavailable ? <><p>Images unavailable.</p><button className="secondary-button" onClick={() => void loadImages()}><RefreshCw size={15} /> Retry images</button></> : <><LoaderCircle className="spin" size={20} /><p>Loading images…</p></>}
    </div>}
    {error && <p className={styles.error} role="alert">{error} {!requested && !unavailable && <button className="text-button" onClick={() => void loadImages()}>Retry images</button>}</p>}
  </>;
}
