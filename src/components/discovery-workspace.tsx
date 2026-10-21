"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, ArrowRight, ArrowUpRight, Download, LockKeyhole, Search, Square, LoaderCircle, Bookmark, RefreshCw, Trash2 } from "lucide-react";
import { DiscoveryChart } from "./discovery-chart";
import { chartPoints, discoveryActive, parseDiscoveryIds, type DiscoveryCandidate, type DiscoveryCatalog, type DiscoveryJob, type DiscoveryPixel, type DiscoveryResult, type DiscoveryReview } from "@/lib/discovery";
import styles from "./discovery.module.css";

async function api<T>(path: string, method = "GET", data?: unknown): Promise<T> {
  const response = await fetch(`/api/discovery/${path}`, { method, cache: "no-store", headers: data ? { "Content-Type": "application/json" } : undefined, body: data ? JSON.stringify(data) : undefined });
  if ([401, 403].includes(response.status)) window.dispatchEvent(new Event("discovery-locked"));
  const text = await response.text();
  let payload;
  try { payload = JSON.parse(text); } catch { if (!response.ok && text.length < 300 && !text.includes("<")) throw new Error(text); throw new Error("Discover could not load. Retry or contact support."); }
  if (!response.ok) { throw new Error(payload.error ?? "Discovery request failed."); }
  return payload as T;
}
function errorText(error: unknown) { return error instanceof Error ? error.message : "Something went wrong. Try again."; }
function Support({ id }: { id?: string }) { return <Link href={`/contact${id ? `?search=${encodeURIComponent(id)}` : ""}`}>Contact support <ArrowUpRight size={13} /></Link>; }

export function DiscoveryWorkspace({ userId, accountLoading, onSignIn }: { userId?: string; accountLoading: boolean; onSignIn: () => void }) {
  const [unlocked, setUnlocked] = useState(false);
  const [checking, setChecking] = useState(true);
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { discoveryId } = useParams<{ discoveryId?: string }>();
  const check = useCallback(async () => {
    await Promise.resolve();
    try { const result = await api<{ unlocked: boolean }>("access"); setUnlocked(result.unlocked); setError(""); }
    catch (error) { setError(errorText(error)); }
    finally { setChecking(false); }
  }, []);
  useEffect(() => { const timer = window.setTimeout(() => void check(), 0); const locked = () => setUnlocked(false); window.addEventListener("discovery-locked", locked); return () => { window.clearTimeout(timer); window.removeEventListener("discovery-locked", locked); }; }, [check, userId]);
  return <div className={`product-page ${styles.page}`}>
    <header className={styles.heading}><div><span className="micro-label">TESS research workspace</span><h1>Discover</h1><p>Look for repeating signals in the stars TESS has observed.</p></div>{unlocked && userId && <button className="secondary-button" onClick={async () => { try { await api("access", "DELETE"); setUnlocked(false); } catch (error) { setError(errorText(error)); } }}><LockKeyhole size={14} /> Lock</button>}</header>
    {accountLoading || checking ? <div className={styles.empty}><LoaderCircle className="spin" /> Loading Discover</div> : !userId || !unlocked ? <section className={styles.gate}>
      <LockKeyhole size={28} /><h2>A private place to investigate.</h2><p>Search public TESS light curves, inspect possible transits and keep a shortlist for follow-up.</p>
      {!userId ? <button className="primary-button" onClick={onSignIn}>Sign in with AAVSO <ArrowRight size={16} /></button> : <form onSubmit={async event => { event.preventDefault(); setBusy(true); setError(""); try { await api("access", "POST", { password }); setPassword(""); setUnlocked(true); } catch (error) { setError(errorText(error)); } finally { setBusy(false); } }}><label htmlFor="discovery-password">Discovery password</label><div className={styles.inline}><input id="discovery-password" type="password" autoComplete="current-password" value={password} maxLength={256} onChange={event => setPassword(event.target.value)} required /><button className="primary-button" disabled={busy}>{busy ? "Unlocking…" : "Unlock"}<ArrowRight size={15} /></button></div></form>}
      {error && <p className={styles.error} role="alert">{error} <Support /></p>}
    </section> : discoveryId ? <SearchDetail key={`${userId}:${discoveryId}`} id={discoveryId} /> : <Catalog key={userId} />}
  </div>;
}

function Catalog() {
  const router = useRouter();
  const [tic, setTic] = useState("");
  const [sector, setSector] = useState("98");
  const [source, setSource] = useState("QLP");
  const [listing, setListing] = useState<DiscoveryCatalog | null>(null);
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [targets, setTargets] = useState("");
  const [sectors, setSectors] = useState("98");
  const [pipeline, setPipeline] = useState("auto");
  const [periodMin, setPeriodMin] = useState(.5);
  const [periodMax, setPeriodMax] = useState(15);
  const [trendDays, setTrendDays] = useState(2);
  const [maskKnown, setMaskKnown] = useState(false);
  const [starting, setStarting] = useState(false);
  const [history, setHistory] = useState<DiscoveryJob[]>([]);
  const [tab, setTab] = useState<"catalog" | "history">("catalog");
  const [historyError, setHistoryError] = useState("");
  const [historyLoading, setHistoryLoading] = useState(true);
  const [deleteId, setDeleteId] = useState("");
  const [removing, setRemoving] = useState(false);
  const [followOnly, setFollowOnly] = useState(false);
  const [magnitude, setMagnitude] = useState("");
  const loadHistory = useCallback(async () => {
    await Promise.resolve();
    try { setHistory((await api<{ jobs: DiscoveryJob[] }>("jobs")).jobs); setHistoryError(""); }
    catch (error) { setHistoryError(errorText(error)); }
    finally { setHistoryLoading(false); }
  }, []);
  useEffect(() => { const timer = window.setTimeout(() => void loadHistory(), 0); const interval = window.setInterval(() => void loadHistory(), 10_000); return () => { window.clearTimeout(timer); window.clearInterval(interval); }; }, [loadHistory]);
  const browse = async (page = 1) => {
    setLoading(true); setError("");
    const params = page === 1 ? new URLSearchParams({ tic: tic.replace(/^TIC\s*/i, "").trim(), sector: sector || "0", source }) : new URLSearchParams(query);
    params.set("page", String(page));
    try {
      const result = await api<DiscoveryCatalog>(`catalog?${params}`);
      setListing(result); setQuery(params.toString());
      if (page === 1) { setSelected([]); setTargets(""); if (sector) setSectors(sector); }
    } catch (error) { setError(errorText(error)); }
    finally { setLoading(false); }
  };
  const start = async () => {
    setError(""); setStarting(true);
    try {
      const job = await api<DiscoveryJob>("jobs", "POST", { targets: parseDiscoveryIds(targets || selected.join(","), "tic"), sectors: parseDiscoveryIds(sectors, "sector").map(Number), source: pipeline, period_min: periodMin, period_max: periodMax, trend_days: trendDays, mask_known: maskKnown });
      router.push(`/discover/${job.id}`);
    } catch (error) { setError(errorText(error)); }
    finally { setStarting(false); }
  };
  const active = history.find(discoveryActive);
  const rows = listing?.targets.filter(row => !magnitude || (row.tmag != null && row.tmag <= Number(magnitude))) ?? [];
  return <>
    <div className={styles.tabs} role="tablist" aria-label="Discovery views"><button role="tab" aria-selected={tab === "catalog"} onClick={() => setTab("catalog")}>Target catalog</button><button role="tab" aria-selected={tab === "history"} onClick={() => setTab("history")}>My searches</button></div>
    {active && <Link className={styles.activity} href={`/discover/${active.id}`}><LoaderCircle className="spin" size={16} /><span>TIC {active.targets.join(", ")} · {active.message}</span><ArrowRight size={15} /></Link>}
    {tab === "catalog" ? <div className={styles.workspace}>
      <section className={styles.catalog} aria-label="TESS target catalog">
        <form className={styles.filters} onSubmit={e => { e.preventDefault(); void browse(); }}>
          <label className={styles.ticInput}>TIC ID <input placeholder="Browse a sector or enter a TIC ID" value={tic} onChange={e => setTic(e.target.value)} maxLength={24} /></label>
          <label>Sector <input type="number" min="1" max="999" placeholder="All" value={sector} onChange={e => setSector(e.target.value)} /></label>
          <label>Source <select value={source} onChange={e => setSource(e.target.value)}><option value="QLP">QLP</option><option value="SPOC">SPOC</option><option value="TESS-SPOC">TESS-SPOC</option><option value="auto">All three</option></select></label>
          <button className="primary-button" disabled={loading}>{loading ? <LoaderCircle className="spin" size={15} /> : <Search size={15} />} Search</button>
        </form>
        {listing && <div className={styles.listCaption}><span>Page {listing.page} · targets with light curves</span><label>T mag ≤ <input aria-label="Maximum TESS magnitude on this page" type="number" step=".5" placeholder="Any" value={magnitude} onChange={e => setMagnitude(e.target.value)} /></label></div>}
        {!listing ? <div className={styles.intro}><span className={styles.orbit} aria-hidden="true">✦</span><h2>Start with a star. Or a whole sector.</h2><p>Browse observed TIC targets, choose up to three, then search their light curves for periodic dips.</p><button className="secondary-button" disabled={loading} onClick={() => void browse()}>Browse sector {sector || "98"}<ArrowRight size={15} /></button><p className={styles.small}>Already have TIC IDs? Enter them in the search panel.</p></div> : <>
          {listing.warning && <p className={styles.note}>{listing.warning}</p>}
          <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th><span className="sr-only">Select target</span></th><th>Target</th><th>T mag</th><th>Temperature</th><th>Radius</th></tr></thead><tbody>{rows.map(row => <tr key={row.tic} data-selected={selected.includes(row.tic)}><td><input aria-label={`Select TIC ${row.tic}`} type="checkbox" checked={selected.includes(row.tic)} disabled={!selected.includes(row.tic) && selected.length >= 3} onChange={e => { const ids = e.target.checked ? [...selected, row.tic] : selected.filter(t => t !== row.tic); setSelected(ids); setTargets(ids.join(", ")); }} /></td><td><a href={`https://exofop.ipac.caltech.edu/tess/target.php?id=${row.tic}`} target="_blank" rel="noreferrer"><strong>TIC {row.tic}</strong><ArrowUpRight size={11} /></a><small>Sector {row.sectors.join(", ")} · {row.sources.join(" / ")}</small><small>{row.catalog_status}</small></td><td>{row.tmag?.toFixed(2) ?? "—"}</td><td>{row.teff ? `${Math.round(row.teff).toLocaleString()} K` : "—"}</td><td>{row.radius?.toFixed(2) ?? "—"} R☉</td></tr>)}</tbody></table></div>
          {!rows.length && <p className={styles.empty}>No targets match this page. Try another sector, pipeline or magnitude limit.</p>}
          <div className={styles.pagination}><button className="secondary-button" disabled={loading || listing.page <= 1} onClick={() => void browse(listing.page - 1)}>Previous</button><span>{loading ? "Loading catalog…" : magnitude ? "Magnitude filter applies to this page" : "MAST public light curves"}</span><button className="secondary-button" disabled={loading || !listing.has_more} onClick={() => void browse(listing.page + 1)}>Next <ArrowRight size={13} /></button></div>
        </>}
        {error && <p className={styles.error} role="alert">{error} <Support /></p>}
      </section>
      {selected.length > 0 && <div className={styles.mobileSelection}><span>{selected.length} target{selected.length === 1 ? "" : "s"} selected</span><button type="button" onClick={() => document.getElementById("discovery-search-panel")?.scrollIntoView({ block: "start" })}>Review search <ArrowRight size={14} /></button></div>}
      <aside id="discovery-search-panel" className={styles.searchPanel}><div className={styles.panelTitle}><Search size={17} /><h2>Search for transits</h2></div><p>One star at a time, with your results saved as they finish.</p>
        <form onSubmit={e => { e.preventDefault(); void start(); }}>
          <label>TIC IDs <textarea value={targets} onChange={e => setTargets(e.target.value)} placeholder="e.g. 4206066" rows={2} maxLength={60} required /></label>
          <label>Sectors <input value={sectors} onChange={e => setSectors(e.target.value)} placeholder="e.g. 97, 98" maxLength={20} required /><small>Up to four sectors spanning 120 days.</small></label>
          <label>Light curve <select value={pipeline} onChange={e => setPipeline(e.target.value)}><option value="auto">Automatic · one per sector</option><option>SPOC</option><option>TESS-SPOC</option><option>QLP</option></select></label>
          <div className={styles.pair}><label>Min period (days)<input type="number" min=".3" max="29" step=".1" value={periodMin} onChange={e => setPeriodMin(Number(e.target.value))} required /></label><label>Max period (days)<input type="number" min=".5" max="30" step=".1" value={periodMax} onChange={e => setPeriodMax(Number(e.target.value))} required /></label></div>
          <details><summary>Search settings</summary><label>Detrending window (days)<input type="number" min="1.5" max="5" step=".5" value={trendDays} onChange={e => setTrendDays(Number(e.target.value))} /></label><label className={styles.check}><input type="checkbox" checked={maskKnown} onChange={e => setMaskKnown(e.target.checked)} />Mask catalogued transit times</label><small>Masks ±4.8 hours around known epochs. Review the raw curve for signals this could hide.</small></details>
          <button className="primary-button" disabled={starting || !!active}>{starting ? <LoaderCircle className="spin" size={15} /> : <Search size={15} />}{starting ? "Starting…" : "Start search"}</button>
        </form><p className={styles.small}>Discovery pauses while observations are processing.</p>
      </aside>
    </div> : <section className={styles.history}>
      <div className={styles.listCaption}><label className={styles.check}><input type="checkbox" checked={followOnly} onChange={e => setFollowOnly(e.target.checked)} />Follow-up shortlist</label><button className="text-button" onClick={() => void loadHistory()}><RefreshCw size={13} /> Refresh</button></div>
      {historyError && <p className={styles.error} role="alert">{historyError} <Support /></p>}
      {history.filter(j => !followOnly || Object.values(j.saved).some(s => s.disposition === "follow-up")).map(job => <div key={job.id} className={styles.historyRow}><Link href={`/discover/${job.id}`}><strong>TIC {job.targets.join(", ")}</strong><small>Sectors {job.sectors.join(", ")} · {new Date(job.created_at * 1000).toLocaleDateString()} · {job.source}</small></Link><span className={styles.status}>{job.state}</span>{Object.values(job.saved).some(s => s.disposition === "follow-up") && <Bookmark size={15} aria-label="Saved for follow-up" />}<button className="icon-button" aria-label={`Delete search for TIC ${job.targets.join(", ")}`} disabled={discoveryActive(job)} onClick={() => setDeleteId(job.id)}><Trash2 size={15} /></button></div>)}
      {historyLoading ? <p className={styles.empty}>Loading searches…</p> : !history.some(j => !followOnly || Object.values(j.saved).some(s => s.disposition === "follow-up")) && <p className={styles.empty}>{followOnly ? "Mark a signal for follow-up to add it here." : "Your searches will appear here."}</p>}
      {deleteId && <div className={styles.confirm} role="alert"><p>Delete this search and its saved notes? Export any results you want to keep first.</p><button className="secondary-button" disabled={removing} onClick={() => setDeleteId("")}>Keep search</button><button className="secondary-button" disabled={removing} onClick={async () => { setRemoving(true); try { await api(`jobs/${deleteId}`, "DELETE"); setDeleteId(""); await loadHistory(); } catch (error) { setHistoryError(errorText(error)); } finally { setRemoving(false); } }}>Delete search</button></div>}
    </section>}
    <footer className={styles.sources}><span>Data sources</span><a href="https://archive.stsci.edu/missions-and-data/tess" target="_blank" rel="noreferrer">MAST / SPOC <ArrowUpRight size={12} /></a><a href="https://archive.stsci.edu/hlsp/qlp" target="_blank" rel="noreferrer">QLP <ArrowUpRight size={12} /></a><a href="https://archive.stsci.edu/hlsp/tess-spoc" target="_blank" rel="noreferrer">TESS-SPOC <ArrowUpRight size={12} /></a><a href="https://exofop.ipac.caltech.edu/tess/" target="_blank" rel="noreferrer">ExoFOP <ArrowUpRight size={12} /></a></footer>
  </>;
}

function SearchDetail({ id }: { id: string }) {
  const router = useRouter();
  const [job, setJob] = useState<DiscoveryJob | null>(null);
  const [error, setError] = useState("");
  const [acting, setActing] = useState(false);
  const [target, setTarget] = useState("");
  const load = useCallback(async () => { await Promise.resolve(); try { const loaded = await api<DiscoveryJob>(`jobs/${id}`); setJob(loaded); setError(""); } catch (error) { setError(errorText(error)); } }, [id]);
  useEffect(() => { const timer = window.setTimeout(() => void load(), 0); return () => window.clearTimeout(timer); }, [load]);
  const running = job ? discoveryActive(job) : false;
  useEffect(() => {
    if (!running) return;
    let disposed = false, pending = false;
    const interval = window.setInterval(async () => {
      if (pending || document.hidden) return;
      pending = true;
      try { const summary = await api<DiscoveryJob>(`jobs/${id}?summary=true`); if (!disposed) { if (!discoveryActive(summary)) await load(); else setJob(current => current ? { ...current, ...summary } : summary); setError(""); } }
      catch (error) { if (!disposed) setError(errorText(error)); }
      finally { pending = false; }
    }, 3000);
    return () => { disposed = true; window.clearInterval(interval); };
  }, [id, running, load]);
  const action = async (body: unknown) => { setActing(true); setError(""); try { setJob(await api<DiscoveryJob>(`jobs/${id}`, "POST", body)); return true; } catch (error) { setError(errorText(error)); return false; } finally { setActing(false); } };
  const result = job?.results?.find(r => r.tic === target) ?? job?.results?.[0];
  return <>
    <div className={styles.detailNav}><Link href="/discover"><ArrowLeft size={15} /> All targets and searches</Link>{!!job?.results?.length && <a className="secondary-button" href={`/api/discovery/jobs/${id}/export`}><Download size={14} /> Export evidence</a>}</div>
    {error && <div className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button> <Support id={id} /></div>}
    {!job ? <p className={styles.empty}>{error ? "Search unavailable" : "Loading search…"}</p> : <>
      <section className={styles.progress} aria-live="polite"><div><strong>TIC {job.targets.join(", ")}</strong><span>{job.message}</span></div>{running ? <><progress aria-label={job.message} max="100" value={job.progress} /><button className="secondary-button" disabled={acting} onClick={() => void action({ action: "cancel" })}><Square size={12} /> Stop</button></> : <><span className={styles.status}>{job.state}</span><button className="secondary-button" disabled={acting} onClick={async () => { setActing(true); try { const newJob = await api<DiscoveryJob>("jobs", "POST", { targets: job.targets, sectors: job.sectors, source: job.source, period_min: job.period_min, period_max: job.period_max, trend_days: job.trend_days, mask_known: job.mask_known }); router.push(`/discover/${newJob.id}`); } catch (error) { setError(errorText(error)); } finally { setActing(false); } }}><RefreshCw size={13} /> Run again</button></>}</section>
      {(job.state === "failed" || job.pixel_error || Object.keys(job.errors ?? {}).length > 0) && <div className={styles.note}>{job.pixel_error && <p>{job.pixel_error}</p>}{Object.entries(job.errors ?? {}).map(([tic, message]) => <p key={tic}>TIC {tic}: {message}</p>)}<Support id={id} /></div>}
      {running && !result && <div className={styles.waiting}><LoaderCircle className="spin" size={24} /><h2>{job.state === "queued" ? "Your search is in the queue." : job.state === "paused" ? "Giving observations priority." : "Looking for repeating dips."}</h2><p>{job.state === "queued" ? "It will start when the worker is available." : "You can leave this page. Your search and results are saved."}</p></div>}
      {job.results && job.results.length > 1 && <div className={styles.tabs} role="tablist" aria-label="Screened targets">{job.results.map(r => <button role="tab" key={r.tic} aria-selected={result?.tic === r.tic} onClick={() => setTarget(r.tic)}>TIC {r.tic}</button>)}</div>}
      {result && <TargetResult key={result.tic} result={result} job={job} busy={acting || running} onAction={action} />}
      <p className={styles.small}>Search ID: {id}</p>
    </>}
  </>;
}

function TargetResult({ result, job, busy, onAction }: { result: DiscoveryResult; job: DiscoveryJob; busy: boolean; onAction: (data: unknown) => Promise<boolean> }) {
  const [rank, setRank] = useState(1);
  const [curveMode, setCurveMode] = useState("detrended");
  const [sector, setSector] = useState("all");
  const candidate = result.candidates.find(c => c.rank === rank) ?? result.candidates[0];
  const curve = result.curve.filter(p => sector === "all" || p[3] === Number(sector));
  return <article className={styles.result}>
    <header className={styles.resultHead}><div><h2>TIC {result.tic}</h2><p>{result.star.tmag != null && `T mag ${result.star.tmag.toFixed(2)} · `}{result.star.teff != null && `${Math.round(result.star.teff).toLocaleString()} K · `}{result.cadences.toLocaleString()} good cadences</p></div><a href={result.known.exofop_url} target="_blank" rel="noreferrer">Open in ExoFOP <ArrowUpRight size={14} /></a></header>
    <section className={styles.plotPanel}><header><h3>Light curve</h3><div className={styles.inline}><div className={styles.tabs} role="tablist" aria-label="Flux view"><button role="tab" aria-selected={curveMode === "raw"} onClick={() => setCurveMode("raw")}>Raw</button><button role="tab" aria-selected={curveMode === "detrended"} onClick={() => setCurveMode("detrended")}>Detrended</button></div><label><span className="sr-only">Displayed sector</span><select value={sector} onChange={e => setSector(e.target.value)}><option value="all">All sectors</option>{result.products.map(p => <option key={p.sector} value={p.sector}>Sector {p.sector}</option>)}</select></label></div></header><DiscoveryChart points={chartPoints(curve, 0, curveMode === "raw" ? 1 : 2)} xLabel="Time · BTJD" yLabel="Relative flux" label={`${curveMode === "raw" ? "Raw" : "Detrended"} light curve`} /><p className={styles.small}>Display sampled to 6,000 points. The export contains all retained cadences. {result.quality_rejected.toLocaleString()} unusable or quality-flagged cadences removed.</p></section>
    <section className={styles.plotPanel}><header><h3>Period search</h3><span>{result.trial_periods.toLocaleString()} trial periods</span></header><DiscoveryChart points={result.periodogram} xLabel="Period · days" yLabel="BLS depth SNR" label="First-pass BLS periodogram" line /></section>
    <div className={styles.signalLayout}><aside className={styles.signals}><h3>Signals to inspect</h3>{result.candidates.map(c => <button key={c.rank} aria-pressed={rank === c.rank} onClick={() => setRank(c.rank)}><span>Signal {c.rank}{job.saved[`${result.tic}:${c.rank}`]?.disposition === "follow-up" && <Bookmark size={13} />}</span><strong>{c.period_days.toFixed(5)} <small>days</small></strong><small>{c.transits} transits · SNR {c.snr.toFixed(1)}</small></button>)}<p>Each pass masks the preceding signal before searching again.</p></aside>{candidate && <Candidate key={`${result.tic}:${candidate.rank}`} candidate={candidate} result={result} job={job} busy={busy} onAction={onAction} />}</div>
    <details className={styles.provenance}><summary>Sources and search settings</summary><p>{result.algorithm} · BLS over {result.searched_period_days[0]}–{result.searched_period_days[1].toFixed(2)} days · {job.trend_days}-day trend window · five-minute search bins. Epochs use BJD TDB.</p>{result.products.map(p => <p key={p.uri}>Sector {p.sector} · {p.pipeline} · {Math.round(p.cadence_seconds)} s · {p.flux_column}<br /><code>{p.uri}</code></p>)}<p>Automatic selection prefers SPOC, then TESS-SPOC, then QLP. Each sector contributes one light curve.</p></details>
  </article>;
}

function Candidate({ candidate: c, result, job, busy, onAction }: { candidate: DiscoveryCandidate; result: DiscoveryResult; job: DiscoveryJob; busy: boolean; onAction: (data: unknown) => Promise<boolean> }) {
  const saved = job.saved[`${result.tic}:${c.rank}`];
  const [disposition, setDisposition] = useState<DiscoveryReview["disposition"]>(saved?.disposition ?? "unreviewed");
  const [notes, setNotes] = useState(saved?.notes ?? "");
  const [pixelSector, setPixelSector] = useState(result.products[0].sector);
  const [savedMessage, setSavedMessage] = useState("");
  const pixels = job.pixels?.find(p => p.tic === result.tic && p.rank === c.rank && p.sector === pixelSector);
  const minX = c.folded[0]?.[0] ?? -c.duration_hours * 3, maxX = c.folded.at(-1)?.[0] ?? c.duration_hours * 3;
  const box = [[minX, 1], [-c.duration_hours / 2, 1], [-c.duration_hours / 2, 1 - c.depth_ppm / 1e6], [c.duration_hours / 2, 1 - c.depth_ppm / 1e6], [c.duration_hours / 2, 1], [maxX, 1]];
  return <div className={styles.candidate}>
    <div className={styles.metrics}><div><span>Period</span><strong>{c.period_days.toFixed(5)} d</strong></div><div><span>Depth</span><strong>{Math.round(c.depth_ppm)} ± {Math.round(c.depth_error_ppm)} ppm</strong></div><div><span>Duration</span><strong>{c.duration_hours.toFixed(2)} h</strong></div><div><span>Transit SNR</span><strong>{c.snr.toFixed(1)}</strong></div></div>
    <DiscoveryChart points={c.folded} model={box} errors xLabel="Time from mid-transit · hours" yLabel="Relative flux" label={`Signal ${c.rank} · folded light curve`} />
    <p className={styles.small}>Mid-transit: {c.epoch_bjd_tdb.toFixed(6)} BJD TDB. SNR uses formal depth uncertainty; correlated noise can inflate it.</p>
    <section className={styles.vetting}><h3>Signal checks</h3><dl><div><dt>Measurable transits</dt><dd>{c.transits}</dd></div><div><dt>Odd / even difference</dt><dd>{c.odd_even_sigma == null ? "Insufficient data" : `${c.odd_even_sigma.toFixed(1)} σ`}</dd></div><div><dt>Secondary eclipse</dt><dd>{c.secondary_sigma == null ? "Insufficient data" : `${c.secondary_sigma.toFixed(1)} σ`}</dd></div></dl>{c.flags.length > 0 ? <ul>{c.flags.map(flag => <li key={flag}>{flag}</li>)}</ul> : <p>No flags from these checks. Pixel and literature review are still needed.</p>}
      <details><summary>Individual transits and sectors</summary><div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Mid-transit (BTJD)</th><th>Depth (ppm)</th><th>Cadences</th></tr></thead><tbody>{c.events.map(event => <tr key={event.epoch}><td>{event.epoch.toFixed(5)}</td><td>{Math.round(event.depth_ppm)} ± {Math.round(event.error_ppm)}</td><td>{event.points}</td></tr>)}</tbody></table></div>{c.sectors.map(s => <p key={s.sector}>Sector {s.sector}: {s.depth_ppm == null ? "Insufficient transit coverage" : `${Math.round(s.depth_ppm)} ± ${Math.round(s.error_ppm ?? 0)} ppm`}</p>)}</details>
    </section>
    <section className={styles.vetting}><h3>Already reported?</h3>{c.matches.length > 0 ? c.matches.map((m, i) => <p key={i}><strong>{m.name}</strong> · {m.period?.toFixed(5)} d · {m.disposition || m.source} · period or harmonic match</p>) : <p>No period match in the catalogs successfully checked. This does not establish novelty.</p>}<div className={styles.catalogChecks}>{result.known.checks.map(check => <a key={check.source} href={check.url} target="_blank" rel="noreferrer">{check.source}: {check.status === "checked" ? `checked ${new Date((check.checked_at ?? 0) * 1000).toLocaleDateString()}` : "unavailable"}<ArrowUpRight size={11} /></a>)}</div>{result.known.signals.length > 0 && <details><summary>All reported signals on this star</summary>{result.known.signals.map((s, i) => <p key={i}>{s.name} · {s.period?.toFixed(5) ?? "Unknown period"} d · {s.disposition}</p>)}</details>}<p><a href={result.known.tce_url} target="_blank" rel="noreferrer">Review SPOC threshold-crossing events <ArrowUpRight size={12} /></a> · <a href={`https://ui.adsabs.harvard.edu/search/q=${encodeURIComponent(`"TIC ${result.tic}"`)}`} target="_blank" rel="noreferrer">Search literature <ArrowUpRight size={12} /></a></p></section>
    <section className={styles.vetting}><header><h3>Where is the dimming?</h3><div className={styles.inline}><label><span className="sr-only">Pixel sector</span><select value={pixelSector} onChange={e => setPixelSector(Number(e.target.value))}>{result.products.map(p => <option key={p.sector} value={p.sector}>Sector {p.sector}</option>)}</select></label><button className="secondary-button" disabled={busy || !!pixels} onClick={() => void onAction({ action: "pixels", tic: result.tic, rank: c.rank, sector: pixelSector })}>{pixels ? "Pixels loaded" : "Load pixel check"}</button></div></header>{pixels ? <PixelReview pixels={pixels} /> : <p>Load a small TESScut image to compare the star field with the pixels that dim during transit.</p>}</section>
    <section className={styles.review}><h3>Your assessment</h3><form onSubmit={async e => { e.preventDefault(); setSavedMessage(""); if (await onAction({ action: "save", tic: result.tic, rank: c.rank, disposition, notes })) setSavedMessage("Saved"); }}><label>Status<select value={disposition} onChange={e => { setDisposition(e.target.value as DiscoveryReview["disposition"]); setSavedMessage(""); }}><option value="unreviewed">Unreviewed</option><option value="follow-up">Keep for follow-up</option><option value="known">Known signal</option><option value="rejected">Reject signal</option></select></label><label>Notes<textarea rows={3} value={notes} maxLength={4000} onChange={e => { setNotes(e.target.value); setSavedMessage(""); }} placeholder="What supports this signal? What still needs checking?" /></label><button className="primary-button" disabled={busy}><Bookmark size={14} /> Save assessment</button><span className={styles.small} aria-live="polite">{savedMessage && saved?.notes === notes && saved?.disposition === disposition ? "Saved" : ""}</span></form><p className={styles.small}>A signal is a lead for investigation. Confirmation needs additional vetting and often independent observations.</p></section>
  </div>;
}

function PixelReview({ pixels }: { pixels: DiscoveryPixel }) {
  return <><div className={styles.pixelPair}>{(["mean", "difference"] as const).map(kind => {
    const data = pixels[kind], values = data.flat().filter((v): v is number => v !== null), lo = Math.min(...values), hi = Math.max(...values);
    return <figure key={kind}><svg viewBox="0 0 180 180" role="img" aria-label={kind === "mean" ? "Out-of-transit star field" : "Out minus in-transit difference image"}>{data.map((row, y) => row.map((value, x) => { const t = value === null ? 0 : (value - lo) / (hi - lo || 1); return <rect key={`${x}-${y}`} x={x * 20} y={(8 - y) * 20} width="20" height="20" fill={`rgb(${Math.round(t * 255)} ${Math.round(t * 255)} ${Math.round(t * 255)})`}><title>Pixel {x}, {y}: {value?.toFixed(2) ?? "missing"}</title></rect>; }))}{pixels.target && <circle cx={(pixels.target[0] + .5) * 20} cy={(8.5 - pixels.target[1]) * 20} r="10" stroke="#5dffb3" fill="none" strokeWidth="2" />}{kind === "difference" && pixels.centroid && <path d={`M${(pixels.centroid[0] + .5) * 20 - 5} ${(8.5 - pixels.centroid[1]) * 20}h10m-5 -5v10`} stroke="#ff9980" strokeWidth="2" />}</svg><figcaption>{kind === "mean" ? "Star field" : "Dimming pixels"}</figcaption></figure>;
  })}</div><p>Green circle: target. Orange cross: difference centroid. {pixels.offset_pixels === null ? "A reliable centroid could not be measured." : `Offset ${pixels.offset_pixels.toFixed(2)} pixels.`}</p><p className={styles.small}>{pixels.in_cadences} in-transit / {pixels.out_cadences} nearby out-of-transit cadences. This diagnostic does not rule out unresolved blends or calculate a false-positive probability.</p></>;
}
