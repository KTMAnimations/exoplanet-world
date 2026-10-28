"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Image from "next/image";
import { ArrowLeft, ArrowRight, Check, Download, LoaderCircle, Pause, Play, RefreshCw, X, HelpCircle } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { asteroidPlot, type AsteroidBenchmark, type AsteroidCatalog, type AsteroidDecision, type AsteroidJob, type AsteroidTrack } from "@/lib/asteroids";
import styles from "./asteroids.module.css";

async function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  return readApiResponse<T>(await fetch(`/api/asteroids/${path}`, { method, cache: "no-store", signal: AbortSignal.timeout(35_000),
    ...(method !== "GET" ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) } : {}) }), "Could not load asteroid evidence");
}
const percent = (value: number) => `${(value * 100).toFixed(1)}%`;
const timestamp = (value: string) => `${value.slice(0, 10)} · ${value.slice(11, 19)} UTC`;

export function AsteroidsWorkspace() {
  const [catalog, setCatalog] = useState<AsteroidCatalog | null>(null);
  const [jobs, setJobs] = useState<AsteroidJob[]>([]);
  const [selected, setSelected] = useState("");
  const [job, setJob] = useState<AsteroidJob | null>(null);
  const [dataset, setDataset] = useState("");
  const [search, setSearch] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const mounted = useRef(true);
  const updating = !job || job.id !== selected || ["queued", "running"].includes(job.state)
    || !!job.result?.tracks.some(track => ["queued", "loading"].includes(track.images.state));
  const load = useCallback(async () => {
    try {
      const [data, saved] = await Promise.all([api<AsteroidCatalog>("catalog"), api<{ items: AsteroidJob[] }>("jobs")]);
      if (!mounted.current) return;
      setCatalog(data); setJobs(saved.items); setDataset(value => value || data.default);
      setSelected(value => value || saved.items[0]?.id || ""); setError("");
    } catch (error) { if (mounted.current) setError(apiErrorMessage(error, "Could not load the archive list")); }
  }, []);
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
    try { const next = await api<AsteroidJob>("jobs", "POST", { dataset }); setJob(next); setSelected(next.id); await load(); }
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
  return <div className={styles.workspace}>
    <header className={styles.heading}><p>Blink through a night of DECam images. Keep the tracks that deserve a closer look.</p>
      {jobs.length > 0 && <label className={styles.saved}>Saved sequence<select aria-label="Saved sequence" value={selected} onChange={event => { setSelected(event.target.value); setJob(null); }}>{jobs.map(item => <option key={item.id} value={item.id}>{catalog?.items.find(c => c.id === item.dataset)?.date ?? item.dataset} · {item.dataset.split("-").at(-1)}</option>)}</select></label>}
    </header>
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button></p>}
    {!catalog && !error && <p role="status"><LoaderCircle size={16} className="spin" /> Loading archive…</p>}
    {catalog && <details className={styles.sequence} open={!selected || undefined}><summary>{selected ? "Load another sequence" : "Choose a sequence"}</summary>
      <div className={styles.choose}><label>Find a date or field<input type="search" value={search} onChange={event => setSearch(event.target.value)} placeholder="e.g. 2016-05-04" /></label>
        <label>Archive sequence<select value={dataset} onChange={event => setDataset(event.target.value)}>
          {current && !choices.some(item => item.id === dataset) && <option value={dataset}>{current.date} · {current.id.split("-").at(-1)} · {current.exposures} exposures</option>}
          {choices.map(item => <option key={item.id} value={item.id}>{item.date} · {item.id.split("-").at(-1)} · {item.exposures} exposures</option>)}
        </select></label><button className="primary-button" disabled={busy || !dataset} onClick={() => void create()}>{busy ? <LoaderCircle size={16} className="spin" /> : <ArrowRight size={16} />} Load sequence</button></div>
      {search && !choices.length && <p>No matching sequences. Try another date.</p>}
      <p className={styles.muted}>Public archival detections from NOIRLab. Each sequence is checked again here; an unidentified track is not a new discovery.</p>
    </details>}
    {selected && !readyJob && <p className={styles.wait} role="status"><LoaderCircle className="spin" size={18} /> Loading saved evidence…</p>}
    {readyJob && readyJob.state !== "ready" && <div className={styles.wait} role="status">
      {["queued", "running"].includes(readyJob.state) && <LoaderCircle className="spin" size={22} />}<p>{readyJob.message}</p>
      {["failed", "cancelled"].includes(readyJob.state) ? <button className="secondary-button" disabled={busy} onClick={() => void action("retry")}><RefreshCw size={15} /> Retry sequence</button> : <button className="text-button" disabled={busy} onClick={() => void action("cancel")}>Stop</button>}
    </div>}
    {readyJob?.state === "ready" && readyJob.result && <Review key={readyJob.id} job={readyJob} onRefresh={refresh} />}
    {readyJob && <details className={styles.details}><summary>Sequence and evidence</summary><p className={styles.identifier}>{readyJob.dataset}</p>
      <p>These are associations of detections already selected by the DECam archive. Catalog labels are attached after matching. A short track does not determine an orbit.</p>
      <div className={styles.links}><a href={`/api/asteroids/jobs/${readyJob.id}/export`} download><Download size={14} /> Export evidence and reviews</a><a href="https://datalab.noirlab.edu/data/decam-asteroid-database" target="_blank" rel="noreferrer">DECam data and methods ↗</a><button className="text-button" disabled={busy || ["queued", "running"].includes(readyJob.state)} onClick={() => void remove()}>Remove saved sequence</button></div>
      <p className={styles.muted}>Export includes measured positions, UTC times, source checksums, matching settings, image provenance and your decisions. Nothing is submitted to the Minor Planet Center.</p>
    </details>}
    {catalog && <Accuracy benchmark={catalog.benchmark} />}
  </div>;
}

function Review({ job, onRefresh }: { job: AsteroidJob; onRefresh: () => Promise<void> }) {
  const [index, setIndex] = useState(0);
  const [group, setGroup] = useState("all");
  const tracks = job.result!.tracks.filter(t => group === "all" || (group === "known" ? t.catalog_status === "catalog_match" : t.catalog_status !== "catalog_match"));
  const current = tracks[Math.min(index, Math.max(0, tracks.length - 1))];
  const reviewed = tracks.filter(t => t.review && t.review.decision !== "unreviewed").length;
  return <section aria-label="Asteroid review">
    <div className={styles.reviewHeading}><label>Tracks<select aria-label="Track group" value={group} onChange={e => { setGroup(e.target.value); setIndex(0); }}><option value="all">All tracks ({job.result!.tracks.length})</option><option value="unidentified">Unidentified in archive</option><option value="known">Catalog matches</option></select></label>
      <span className={styles.muted}>{reviewed} of {tracks.length} reviewed</span><div className={styles.navigation}><button className="secondary-button" aria-label="Previous track" disabled={!index} onClick={() => setIndex(i => i - 1)}><ArrowLeft size={16} /></button><span>{tracks.length ? Math.min(index + 1, tracks.length) : 0} / {tracks.length}</span><button className="secondary-button" aria-label="Next track" disabled={index >= tracks.length - 1} onClick={() => setIndex(i => i + 1)}><ArrowRight size={16} /></button></div>
    </div>
    {current ? <Track key={current.id} track={current} jobId={job.id} onRefresh={onRefresh} /> : <p className={styles.wait}>No tracks in this group passed the current checks. This does not rule out faint or ambiguous objects in the images.</p>}
    {job.result!.ambiguous_tracks > 0 && <p className={styles.muted}>{job.result!.ambiguous_tracks} competing associations were withheld. They are included in the accuracy accounting.</p>}
  </section>;
}

function Track({ track, jobId, onRefresh }: { track: AsteroidTrack; jobId: string; onRefresh: () => Promise<void> }) {
  const [frame, setFrame] = useState(0), [playing, setPlaying] = useState(false), [inverted, setInverted] = useState(false), [marker, setMarker] = useState(true);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [requested, setRequested] = useState(false);
  const [imageError, setImageError] = useState(false);
  const [loaded, setLoaded] = useState<Set<number>>(() => new Set());
  const count = track.observations.length;
  const prefix = `jobs/${jobId}/tracks/${track.id}`;
  const loadImages = useCallback(async () => {
    setRequested(true); setError(""); setImageError(false);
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
    setBusy(true); setError("");
    try { await api(`${prefix}/review`, "POST", { decision }); await onRefresh(); }
    catch (error) { setError(apiErrorMessage(error, "Your decision was not saved. Retry.")); }
    finally { setBusy(false); }
  };
  const points = useMemo(() => asteroidPlot(track.observations), [track.observations]);
  const imagesReady = track.images.state === "ready" && !!track.images.frames?.length;
  const shown = track.images.frames?.[frame];
  const step = (change: number) => { setPlaying(false); setFrame(f => (f + count + change) % count); };
  return <div className={styles.review}>
    <div className={styles.viewer}>
      <div className={styles.image} tabIndex={0} role="group" aria-label="Exposure viewer. Space to play or pause; left and right arrows change frames." onKeyDown={event => { if (event.target !== event.currentTarget) return; if (event.key === " ") { event.preventDefault(); setPlaying(p => !p); } if (event.key === "ArrowLeft") { event.preventDefault(); step(-1); } if (event.key === "ArrowRight") { event.preventDefault(); step(1); } }}>
        {imagesReady && !imageError ? <>
          {/* All frames mount together so a first blink cannot flash unloaded images. */}
          {track.images.frames!.map((item, i) => <Image unoptimized loading="eager" key={i} src={`/api/asteroids/${prefix}/frames/${i}`} alt={`DECam exposure ${i + 1}, ${timestamp(track.observations[i].date_utc)}`} width={320} height={320} className={`${styles.frame} ${inverted ? styles.inverted : ""}`} style={{ visibility: frame === i ? "visible" : "hidden" }} onLoad={() => setLoaded(previous => new Set([...previous, i]))} onError={() => { setImageError(true); setPlaying(false); }} />)}
          {marker && shown && <span className={styles.marker} aria-hidden="true" style={{ left: `${shown.marker[0] / shown.width * 100}%`, top: `${shown.marker[1] / shown.width * 100}%` }} />}
          <span className={styles.orientation}>N ↑ &nbsp; E ←</span>
        </> : <div className={styles.plot}>
          <span>Measured sky positions</span><svg viewBox="0 0 320 320" role="img" aria-label="Measured positions across the sequence. This plot is not a telescope image."><polyline points={points.map(p => `${p.x},${p.y}`).join(" ")} fill="none" stroke="currentColor" strokeWidth="1" opacity=".4" />{points.map((p, i) => <g key={i}><circle cx={p.x} cy={p.y} r={i === frame ? 6 : 3} fill="currentColor" opacity={i === frame ? 1 : .4} /><text x={p.x + 10} y={p.y - 9}>{i + 1}</text></g>)}</svg><span>{imageError ? "An image could not be displayed." : track.images.state === "unavailable" ? "Images unavailable" : "Retrieving original exposures…"}</span>
        </div>}
      </div>
      <div className={styles.playback}><button className="secondary-button" disabled={imagesReady && loaded.size < count} aria-label={playing ? "Pause frames" : "Play frames"} onClick={() => setPlaying(p => !p)}>{playing ? <Pause size={17} /> : <Play size={17} />}</button><button className="text-button" aria-label="Previous frame" onClick={() => step(-1)}><ArrowLeft size={16} /></button><label className={styles.scrub}><span>Frame {frame + 1} of {count}</span><input type="range" aria-label="Exposure frame" min={0} max={count - 1} value={frame} onChange={e => { setPlaying(false); setFrame(Number(e.target.value)); }} /></label><button className="text-button" aria-label="Next frame" onClick={() => step(1)}><ArrowRight size={16} /></button></div>
      <p className={styles.frameTime}>{timestamp(track.observations[frame].date_utc)} · midpoint</p>
      {imagesReady && <div className={styles.displayOptions}><label><input type="checkbox" checked={inverted} onChange={e => setInverted(e.target.checked)} /> Invert</label><label><input type="checkbox" checked={marker} onChange={e => setMarker(e.target.checked)} /> Show position</label><span>{shown ? (shown.scale_arcsec_pixel * shown.width).toFixed(0) : "—"}″ across</span></div>}
      {(track.images.state === "unavailable" || imageError || (!requested && error)) && <p className={styles.imageMessage}>{track.images.message ?? "Image retrieval did not finish."} <button className="text-button" onClick={() => void loadImages()}>Retry images</button></p>}
    </div>
    <aside className={styles.assessment}>
      <span className={styles.eyebrow}>{track.catalog_status === "catalog_match" ? "Catalog match" : track.catalog_status === "conflicting_labels" ? "Conflicting catalog labels" : "Unidentified in archive"}</span>
      <h3>Does the object move consistently?</h3>
      <p>Look for the same source moving smoothly between exposures. Watch for a star crossing its path or a bright streak.</p>
      <div className={styles.decisions}>{([
        ["keep", "Keep for follow-up", Check], ["artifact", "Looks like an artifact", X], ["unsure", "Unsure", HelpCircle],
      ] as const).map(([decision, label, Icon]) => <button key={decision} disabled={busy} aria-pressed={track.review?.decision === decision} onClick={() => void decide(decision)}><Icon size={17} />{label}</button>)}</div>
      <p className={styles.savedDecision} role="status">{busy ? "Saving…" : track.review && track.review.decision !== "unreviewed" ? <>Decision saved. <button className="text-button" onClick={() => void decide("unreviewed")}>Undo</button></> : "Your review is private."}</p>
      {error && <p className={styles.error} role="alert">{error}</p>}
      <dl className={styles.facts}><div><dt>Observations</dt><dd>{count} over {track.span_minutes.toFixed(1)} min</dd></div><div><dt>Motion</dt><dd>{track.rate_arcsec_hour.toFixed(1)}″ / hour</dd></div><div><dt>Last-position error</dt><dd>{track.prediction_error_arcsec.toFixed(2)}″</dd></div>{track.catalog_id && <div><dt>MPC catalog ID</dt><dd>{track.catalog_id}</dd></div>}</dl>
      <p className={styles.muted}>The last position is predicted from earlier sightings. This checks short-term motion; it is not an orbit fit or a probability that the object is real.</p>
      <details className={styles.details}><summary>Measured positions</summary><div className={styles.tableScroll}><table><thead><tr><th>Frame</th><th>RA (°)</th><th>Dec (°)</th></tr></thead><tbody>{track.observations.map((o, i) => <tr key={o.id}><td>{i + 1}</td><td>{o.ra.toFixed(6)}</td><td>{o.dec.toFixed(6)}</td></tr>)}</tbody></table></div></details>
    </aside>
  </div>;
}

function Accuracy({ benchmark: b }: { benchmark: AsteroidBenchmark }) {
  return <details className={styles.accuracy}><summary>How accurate is this?</summary>
    <p>The first benchmark tests whether we connect existing DECam detections correctly. Known catalog identities are hidden until after matching. Whole nights are held out.</p>
    {b.totals && b.precision_resolved && b.recall ? <>
      <dl className={styles.metrics}><div><dt>Precision on labeled tracks</dt><dd>{percent(b.precision_resolved.value)}</dd><small>95% interval {percent(b.precision_resolved.lower)}–{percent(b.precision_resolved.upper)}</small></div><div><dt>Known tracks recovered</dt><dd>{b.totals.recovered_objects} / {b.totals.known_objects}</dd><small>{percent(b.recall.value)} recall · {b.totals.missed_objects} missed</small></div><div><dt>Wrong labeled associations</dt><dd>{b.totals.false_associations}</dd><small>{b.fields?.length ?? 0} held-out fields</small></div></dl>
      {b.unique_eligible_catalog_identities && <p className={styles.muted}>These known tracks represent {b.unique_eligible_catalog_identities} distinct asteroids. Repeated appearances are counted separately by field; they are not independent objects.</p>}
      <p><strong>{b.totals.unresolved_associations} associations lack sufficient catalog labels.</strong> They are not included in the labeled precision score. Counting all of them as failures gives {b.precision_conservative ? percent(b.precision_conservative.value) : "an unmeasured"} conservative precision.</p>
      <p className={styles.muted}>{b.control_false_tracks ?? 0} accepted tracks in scrambled-position controls across {b.control_fields_completed ?? 0} fields. {b.prediction_error_arcsec && <>The 95th-percentile last-position error was {b.prediction_error_arcsec.p95.toFixed(2)}″. </>}These sample intervals can be optimistic because objects share fields.</p>
      {!!b.fields?.some(field => field.failure) && <p className={styles.muted}>{b.fields.filter(field => field.failure).length} field could not be analyzed within the declared limits. It remains in the benchmark accounting.</p>}
    </> : <p>The real-data benchmark has not been completed. Accuracy is not yet established.</p>}
    <p><strong>Still unvalidated:</strong> finding objects directly in pixels, multi-night orbits and novel discoveries. Faint objects absent from the source catalog cannot count toward this recovery rate.</p>
    <p className={styles.muted}>The initial targets are 99% precision and 90% recovery on the declared labeled sample. {b.totals ? b.targets_met_on_resolved_sample ? "This sample meets those point-estimate targets; it does not establish survey-wide accuracy." : "This sample does not meet both targets." : "Results must be measured before claiming these targets."} Keep, artifact and unsure decisions are review notes, not scientific confirmations.</p>
    <a href="https://github.com/KTMAnimations/exoplanet-world/blob/main/docs/asteroids-benchmark.md" target="_blank" rel="noreferrer">Benchmark protocol and reproducible commands ↗</a>
  </details>;
}
