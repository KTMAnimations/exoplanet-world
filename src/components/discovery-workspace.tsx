"use client";
/* eslint-disable @next/next/no-img-element -- Native scientific figures must preserve the package-rendered image. */
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft, ArrowUpRight, Download, LockKeyhole, Play, Pause, LoaderCircle, Bookmark } from "lucide-react";
import { PrivateWorkspacePrompt, usePrivateWorkspaceAccess } from "./private-workspace-access";
import { discoveryActive, needsDiscoveryReview, discoveryCatalogAssessment, discoveryFollowupAssessment, type DiscoveryCandidate, type DiscoveryFigure, type DiscoveryJob, type DiscoveryResult, type DiscoveryReview, type DiscoverySurvey } from "@/lib/discovery";
import styles from "./discovery.module.css";

async function api<T>(path: string, method = "GET", data?: unknown): Promise<T> {
  const response = await fetch(`/api/discovery/${path}`, { method, cache: "no-store", signal: AbortSignal.timeout(35_000), headers: data ? { "Content-Type": "application/json" } : undefined, body: data ? JSON.stringify(data) : undefined });
  if ([401, 403].includes(response.status)) window.dispatchEvent(new Event("discovery-locked"));
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload) throw new Error(payload?.error ?? "Discover could not load. Retry or contact support.");
  return payload as T;
}
const errorText = (error: unknown) => error instanceof Error ? error.message : "Something went wrong. Try again.";
function Support({ id }: { id?: string }) { return <Link href={`/contact${id ? `?search=${encodeURIComponent(id)}` : ""}`}>Contact support <ArrowUpRight size={13} /></Link>; }
const external = { target: "_blank", rel: "noreferrer" };

export function DiscoveryWorkspace({ userId, accountLoading, onSignIn }: { userId?: string; accountLoading: boolean; onSignIn: () => void }) {
  return <DiscoveryContent key={userId ?? "signed-out"} userId={userId} accountLoading={accountLoading} onSignIn={onSignIn} />;
}
function DiscoveryContent({ userId, accountLoading, onSignIn }: { userId?: string; accountLoading: boolean; onSignIn: () => void }) {
  const access = usePrivateWorkspaceAccess();
  const { discoveryId } = useParams<{ discoveryId?: string }>();
  return <div className={`product-page ${styles.page}`}>
    <header className={styles.heading}><h1>Discover</h1>{access.unlocked && userId && <button className="secondary-button" disabled={access.busy} onClick={() => void access.lock()}><LockKeyhole size={14} /> Lock</button>}</header>
    {accountLoading ? <p className={styles.empty}>Loading…</p> : access.checking || !userId || !access.unlocked ? <PrivateWorkspacePrompt access={access} title="Discover" onSignIn={onSignIn} /> : discoveryId ? <SearchDetail key={discoveryId} id={discoveryId} /> : <Survey />}
  </div>;
}

function Survey() {
  const [survey, setSurvey] = useState<DiscoverySurvey | null>(null);
  const [history, setHistory] = useState<DiscoveryJob[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [page, setPage] = useState(1);
  const [view, setView] = useState<"review" | "all" | "history">("review");
  const latestLoad = useRef(0);
  const load = useCallback(async () => {
    const request = ++latestLoad.current;
    try {
      const [state, jobs] = await Promise.all([api<DiscoverySurvey>(`survey?page=${page}&view=${view === "review" ? "review" : "all"}`), view === "history" ? api<{ jobs: DiscoveryJob[] }>("jobs") : Promise.resolve(null)]);
      if (request !== latestLoad.current) return;
      setSurvey(state); if (jobs) setHistory(jobs.jobs); setError("");
    } catch (error) { if (request === latestLoad.current) setError(errorText(error)); }
  }, [page, view]);
  useEffect(() => { let stopped = false, pending = false; const poll = async () => { if (stopped || pending) return; pending = true; await load(); pending = false; }; const initial = window.setTimeout(() => void poll(), 0); const timer = window.setInterval(() => { if (!document.hidden) void poll(); }, 5000); return () => { stopped = true; window.clearTimeout(initial); window.clearInterval(timer); }; }, [load]);
  const control = async (action: "start" | "pause") => { setBusy(true); try { await api("survey", "POST", { action }); await load(); } catch (error) { setError(errorText(error)); } finally { setBusy(false); } };
  const running = survey?.state === "running" || survey?.state === "waiting";
  const rows = survey?.entries.flatMap(entry => entry.signals.filter(signal => view === "all" || needsDiscoveryReview(signal)).map(signal => ({ entry, signal }))) ?? [];
  return <>
    <section className={styles.surveyHead}>
      <div><span className={styles.eyebrow}>TESS SURVEY</span><h2>Search the archive.<br />Review the evidence.</h2><p>Automatically screen public light curves for repeating transits.</p></div>
      <button className={running ? "secondary-button" : "primary-button"} disabled={busy || !survey} onClick={() => void control(running ? "pause" : "start")}>{busy ? <LoaderCircle className="spin" size={16} /> : running ? <Pause size={16} /> : <Play size={16} />}{running ? "Pause survey" : survey?.state === "paused" ? "Resume survey" : "Start survey"}</button>
    </section>
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button> <Support /></p>}
    {survey && <section className={styles.activity} aria-live="polite"><span className={styles.status}>{survey.state}</span><div><strong>{survey.screened.toLocaleString()} light curve{survey.screened === 1 ? "" : "s"} screened</strong><p>{survey.message}</p>{survey.active_search && <><p>{survey.active_search.message}</p><progress aria-label={survey.active_search.message} max="100" value={survey.active_search.progress} /></>}{survey.active_job && <Link href={`/discover/${survey.active_job}`}>View current search <ArrowUpRight size={12} /></Link>}</div><span>{survey.errors > 0 && `${survey.errors} incomplete`}</span></section>}
    <div className={styles.toolbar}><div className={styles.tabs} aria-label="Survey results">{(["review", "all", "history"] as const).map(tab => <button key={tab} aria-pressed={view === tab} onClick={() => { setView(tab); setPage(1); }}>{tab === "review" ? "Review signals" : tab === "all" ? "All results" : "Search history"}</button>)}</div>{!!survey?.total && <a href="/api/discovery/survey/export" download><Download size={14} /> Audit log</a>}</div>
    {view === "history" ? <div className={styles.history}>{history.length ? history.map(job => <Link className={styles.historyRow} key={job.id} href={`/discover/${job.id}`}><span><strong>TIC {job.targets.join(", ")}</strong><small>Sector {job.sectors.join(", ")} · {job.message}</small></span><ArrowUpRight size={16} /></Link>) : <p className={styles.empty}>Completed searches will appear here.</p>}</div> : <>
      <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Signal</th><th>Repeats every</th><th>Observed transits</th><th>Assessment</th><th /></tr></thead><tbody>{rows.map(({ entry, signal }) => <tr key={`${entry.job_id}:${signal.rank}`}><td><strong>TIC {signal.tic}</strong><small>Signal {signal.rank} · sector {entry.sector}</small>{!!entry.new_sectors?.length && <small>New data: sector {entry.new_sectors.join(", ")}</small>}</td><td>{signal.period_days.toFixed(4)} days</td><td>{signal.transits}</td><td><span className={styles.status}>{signal.status === "known" ? "Catalog match" : signal.status === "concern" ? "Concern" : signal.flux_status === "clear" ? "Flux tests clear" : "Checks incomplete"}</span><small>{signal.reason}</small>{signal.review?.disposition && signal.review.disposition !== "unreviewed" && <small>Your assessment: {signal.review.disposition === "follow-up" ? "Keep for follow-up" : signal.review.disposition === "known" ? "Known signal" : "Rejected"}</small>}</td><td><Link href={`/discover/${entry.job_id}?signal=${signal.rank}`}>Inspect <ArrowUpRight size={14} /></Link></td></tr>)}</tbody></table></div>
      {!rows.length && <div className={styles.empty}>{!survey ? (error ? "Survey unavailable." : "Loading survey…") : survey.total ? (view === "review" ? "No unresolved signals on this page. All results includes reviewed and flagged signals." : "No signals on this page. Search outcomes are listed below.") : running ? "Screening light curves. Results will appear as searches finish." : survey.active_job ? "The current star is finishing. Its results will appear here." : survey.state === "paused" ? "Survey paused. Resume to screen more light curves." : "Start the survey. Results will appear as light curves are screened."}</div>}
      {view === "all" && survey?.entries.filter(e => !e.signals.length).map(entry => <div className={styles.historyRow} key={entry.job_id}><Link href={`/discover/${entry.job_id}`}>TIC {entry.tic} · sector {entry.sector}</Link><span>{entry.message}</span></div>)}
      <div className={styles.pagination}><button className="secondary-button" disabled={page === 1} onClick={() => setPage(p => p - 1)}>Previous</button><span>Results page {page}</span><button className="secondary-button" disabled={!survey?.has_more} onClick={() => setPage(p => p + 1)}>Next</button></div>
    </>}
    <details className={styles.methods}><summary>Methods & coverage</summary><p>MAST public SPOC, TESS-SPOC and QLP light curves, scanned in batches. One extraction per star and sector. Observation reductions take priority. Saved evidence is retained; the survey pauses when storage is full.</p><p>Astropy BLS searches periods of 0.5–15 days within half each sector’s baseline. This first survey pass targets repeating, short-period signals. Single transits and joint multi-sector searches are not yet included. Unresolved signals are measured at fixed predicted times in up to two other available sectors.</p><p>Lightkurve removes slow trends. LEO-Vetter applies its published default flux tests. No catalog match means novelty is unverified; pixel vetting, validation and literature checks remain outstanding. Threshold performance on this survey has not yet been calibrated by injection/recovery.</p><p>Unresolved stars are periodically checked for new sectors while the survey is enabled. The full archive sweep also repeats. Existing successful star/sector searches are retained. Pausing lets the current star finish.</p><MethodLinks /></details>
  </>;
}
function MethodLinks() { return <div className={styles.sources}><a {...external} href="https://docs.astropy.org/en/stable/timeseries/bls.html">Astropy BLS ↗</a><a {...external} href="https://lightkurve.github.io/lightkurve/">Lightkurve ↗</a><a {...external} href="https://github.com/mkunimoto/LEO-Vetter">LEO-Vetter code ↗</a><a {...external} href="https://arxiv.org/abs/2509.10619">Vetting paper ↗</a><a {...external} href="https://archive.stsci.edu/missions-and-data/tess">MAST data ↗</a></div>; }

function SearchDetail({ id }: { id: string }) {
  const [job, setJob] = useState<DiscoveryJob | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => { try { setJob(await api<DiscoveryJob>(`jobs/${id}`)); setError(""); } catch (error) { setError(errorText(error)); } }, [id]);
  useEffect(() => { const initial = window.setTimeout(() => void load(), 0); return () => window.clearTimeout(initial); }, [load]);
  const active = job ? discoveryActive(job) : false;
  useEffect(() => { if (!active) return; let pending = false; const timer = window.setInterval(async () => { if (pending || document.hidden) return; pending = true; await load(); pending = false; }, 4000); return () => window.clearInterval(timer); }, [active, load]);
  const action = async (body: unknown) => { setBusy(true); setError(""); try { setJob(await api<DiscoveryJob>(`jobs/${id}`, "POST", body)); return true; } catch (error) { setError(errorText(error)); return false; } finally { setBusy(false); } };
  return <>
    <div className={styles.toolbar}><Link href="/discover"><ArrowLeft size={15} /> Survey</Link>{!!job?.results?.length && <a className="secondary-button" href={`/api/discovery/jobs/${id}/export`}><Download size={14} /> Download evidence</a>}</div>
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button> <Support id={id} /></p>}
    {!job ? <p className={styles.empty}>{error ? "Evidence unavailable." : "Loading evidence…"}</p> : <>
      <div className={styles.activity}><div><strong>{job.message}</strong><p>Sector {job.sectors.join(", ")} · {job.state}</p></div>{active && <><progress aria-label={job.message} max="100" value={job.progress} /><button className="secondary-button" disabled={busy} onClick={() => void action({ action: "cancel" })}>Stop search</button></>}</div>
      {Object.entries(job.errors ?? {}).map(([tic, message]) => <p className={styles.error} key={tic}>TIC {tic}: {message} <Support id={id} /></p>)}
      {job.results?.map(result => <Result key={result.tic} result={result} job={job} busy={busy || active} onAction={action} />)}
      {active && !job.results?.length && <p className={styles.empty}><LoaderCircle className="spin" size={18} /> Results are saved as each star finishes.</p>}
    </>}
  </>;
}
function Figure({ figure, id }: { figure: DiscoveryFigure; id: string }) {
  const url = `/api/discovery/jobs/${id}/figures/${figure.file}`;
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  return <figure className={styles.figure}><figcaption><strong>{figure.label}</strong><a href={url} {...external}>Open full size <ArrowUpRight size={12} /></a></figcaption>{failed ? <p className={styles.error}>Figure unavailable. <button className="text-button" onClick={() => { setFailed(false); setRetry(r => r + 1); }}>Retry</button> <Support id={id} /></p> : <a href={url} {...external}><img loading="lazy" src={`${url}?retry=${retry}`} alt={figure.label} onError={() => setFailed(true)} /></a>}<small>Generated by {figure.package}</small></figure>;
}
function Result({ result, job, busy, onAction }: { result: DiscoveryResult; job: DiscoveryJob; busy: boolean; onAction: (body: unknown) => Promise<boolean> }) {
  const [rank, setRank] = useState(1);
  useEffect(() => { const requested = Number(new URLSearchParams(window.location.search).get("signal")); if (requested >= 1 && requested <= 3) { const timer = window.setTimeout(() => setRank(requested), 0); return () => window.clearTimeout(timer); } }, []);
  const candidate = result.candidates.find(c => c.rank === rank) ?? result.candidates[0];
  return <article className={styles.result}><header className={styles.resultHead}><div><h2>TIC {result.tic}</h2><p>{result.cadences.toLocaleString()} measurements · {result.products.map(p => `sector ${p.sector}`).join(", ")}</p></div><a {...external} href={result.known.exofop_url}>ExoFOP <ArrowUpRight size={14} /></a></header>
    {result.report_error && <p className={styles.error}>{result.report_error} <Support id={job.id} /></p>}
    {result.figures?.filter(f => !f.file.includes("periodogram")).map(figure => <Figure key={figure.file} figure={figure} id={job.id} />)}
    {!result.figures?.length && <p className={styles.note}>This earlier search predates the scientific reports. Its original measurements remain available in Download evidence.</p>}
    <div className={styles.tabs} aria-label="Detected signals">{result.candidates.map(c => <button key={c.rank} aria-pressed={candidate?.rank === c.rank} onClick={() => setRank(c.rank)}>Signal {c.rank} · {c.period_days.toFixed(3)} days</button>)}</div>
    {candidate && <Signal key={`${result.tic}:${candidate.rank}`} candidate={candidate} result={result} job={job} busy={busy} onAction={onAction} />}
    <details className={styles.methods}><summary>Data & reproducibility</summary>{result.figures?.filter(f => f.file.includes("periodogram")).map(figure => <Figure key={figure.file} figure={figure} id={job.id} />)}<p>{result.algorithm} · {result.time_system} · {result.quality_rejected} quality-rejected measurements</p><p>{Object.entries(result.software ?? {}).map(([name, version]) => `${name} ${version}`).join(" · ")}</p>{result.products.map(p => <p key={p.uri}><strong>Sector {p.sector} · {p.pipeline} · {p.flux_column}</strong><br /><code>{p.uri}</code><br /><code>SHA-256 {p.sha256}</code></p>)}<MethodLinks /></details>
  </article>;
}
function Signal({ candidate: c, result, job, busy, onAction }: { candidate: DiscoveryCandidate; result: DiscoveryResult; job: DiscoveryJob; busy: boolean; onAction: (body: unknown) => Promise<boolean> }) {
  const saved = job.saved[`${result.tic}:${c.rank}`];
  const [notes, setNotes] = useState(saved?.notes ?? "");
  const [disposition, setDisposition] = useState<DiscoveryReview["disposition"]>(saved?.disposition ?? "unreviewed");
  const [savedMessage, setSavedMessage] = useState(false);
  const vet = c.vetting;
  return <>
    <p className={styles.finding}>Possible {(c.depth_ppm / 10000).toFixed(3)}% dimming every <strong>{c.period_days.toFixed(4)} days</strong>, with {c.transits} measurable events.</p>
    {c.figures?.filter(f => !f.file.includes("vetting")).map(figure => <Figure key={figure.file} figure={figure} id={job.id} />)}
    {!!c.figures?.some(f => f.file.includes("vetting")) && <details className={styles.methods}><summary>LEO-Vetter diagnostic report</summary>{c.figures.filter(f => f.file.includes("vetting")).map(figure => <Figure key={figure.file} figure={figure} id={job.id} />)}</details>}
    <p className={styles.caption}>The folded plot aligns measurements by the detected period. A recurring dip should line up at zero.</p>
    <section className={styles.checks}><h3>Evidence checks</h3><div><strong>Flux tests</strong><span>{vet?.status === "clear" ? "Clear · source still unverified" : vet?.status === "concern" ? "Concerns found" : "Incomplete"}</span></div>{vet?.reason && <p>{vet.reason}</p>}
      <div><strong>Prior reports</strong><span>{discoveryCatalogAssessment(c, result.known)}</span></div>
      <div><strong>Which star is dimming?</strong><span>Pixel vetting outstanding</span></div><div><strong>Other observations</strong><span>{discoveryFollowupAssessment(c, result.followup)}</span></div><div><strong>Planet validation</strong><span>Not performed</span></div>
      {result.followup?.reason && result.followup.status === "unavailable" && <p>{result.followup.reason} <Support id={job.id} /></p>}
      {!!result.followup?.errors?.length && <p>Some additional-sector checks could not finish. {result.followup.errors.map(error => `Sector ${error.sector}: ${error.message}`).join(" ")} <Support id={job.id} /></p>}
      {!!result.followup?.sectors?.some(sector => sector.signals.some(signal => signal.rank === c.rank)) && <details><summary>Measurements at the predicted times</summary><p>The original period and transit time were saved before loading these sectors. No period search or refit was performed. Timing uncertainty has not been propagated.</p>{result.followup.sectors.map(sector => { const signal = sector.signals.find(s => s.rank === c.rank); if (!signal) return null; const [depth, uncertainty] = signal.stats.depth; return <div key={sector.sector}><strong>Sector {sector.sector}</strong><span>{depth == null || uncertainty == null ? "Insufficient data" : `${(depth * 100).toFixed(3)} ± ${(uncertainty * 100).toFixed(3)}% dimming`} · {signal.stats.per_transit_count.filter(n => n > 0).length} covered predicted events</span></div>; })}{!!result.followup.unexamined_sectors?.length && <p>{result.followup.unexamined_sectors.length} more sectors remain unexamined.</p>}</details>}
      <details><summary>Every flux test</summary>{vet?.checks?.length ? vet.checks.map(check => <div key={check.test}><span>{check.description}{check.missing_metrics.length > 0 && <small>Missing: {check.missing_metrics.join(", ")}</small>}</span><span>{check.status === "clear" ? "Clear" : check.status === "concern" ? "Concern" : "Not evaluated"}</span></div>) : <p>{vet?.reason ?? "This search predates LEO-Vetter integration."}</p>}<p>Exact metrics, thresholds and software versions are included in the evidence download.</p></details>
      <details><summary>Catalog checks</summary>{result.known.checks.map(check => <div key={check.source}><a href={check.url} {...external}>{check.source} ↗</a><span>{check.status}</span></div>)}<p><a {...external} href={`https://ui.adsabs.harvard.edu/search/q=${encodeURIComponent(`"TIC ${result.tic}"`)}`}>Check the literature ↗</a></p></details>
    </section>
    <form className={styles.review} onSubmit={async e => { e.preventDefault(); setSavedMessage(await onAction({ action: "save", tic: result.tic, rank: c.rank, disposition, notes })); }}><label>Assessment<select value={disposition} onChange={e => { setDisposition(e.target.value as DiscoveryReview["disposition"]); setSavedMessage(false); }}><option value="unreviewed">Unreviewed</option><option value="follow-up">Keep for follow-up</option><option value="known">Known signal</option><option value="rejected">Reject signal</option></select></label><label>Notes<textarea rows={3} maxLength={4000} value={notes} onChange={e => { setNotes(e.target.value); setSavedMessage(false); }} /></label><div><button className="secondary-button" disabled={busy}><Bookmark size={14} /> Save</button><span aria-live="polite">{savedMessage ? "Saved" : ""}</span></div></form>
  </>;
}
