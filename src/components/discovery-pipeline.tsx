"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { ArrowRight, Check, Download, LoaderCircle, Pause, Play } from "lucide-react";
import { discoveryApi as api, discoveryErrorText as errorText } from "@/lib/discovery-client";
import { discoveryActivity, type DiscoveryJob, type DiscoverySurvey } from "@/lib/discovery";
import { discoveryInbox, type DipPage, type ReviewItem } from "@/lib/discovery-pipeline";
import { huntKind, newDiscoveryDip, type HuntDip } from "@/lib/hunt";
import { secondLookDepth } from "@/lib/second-look";
import { reviewParam, rememberReview } from "@/lib/review-url";
import { Hunt, HuntReview } from "./hunt-review";
import { SurveyReview, type SurveyRow } from "./survey-review";
import { InvestigationLibrary } from "./investigations-workspace";
import { ToiFollowup } from "./toi-followup";
import { RubinWorkspace } from "./rubin-workspace";
import { DiscoveryComputers } from "./discovery-computers";
import { CandidateInvestigationStart } from "./candidate-investigation-start";
import { showResults } from "./second-look-review";
import { Terms } from "./terms";
import styles from "./discovery.module.css";
import flow from "./discovery-pipeline.module.css";

/** Closed tools do not poll or request data until the user opens them. */
export function DiscoveryDisclosure({ title, initialOpen = false, children }: { title: string; initialOpen?: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(initialOpen);
  return <details className={flow.disclosure} open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{title}</summary>{open && <div className={flow.disclosureBody}>{children}</div>}
  </details>;
}

type Data = { survey: DiscoverySurvey | null; systems: DipPage | null; binaries: DipPage | null };
const empty: Data = { survey: null, systems: null, binaries: null };

export function DiscoveryPipeline({ history, initialTool }: { history: ReactNode; initialTool?: string | null }) {
  const [data, setData] = useState<Data>(empty);
  const [errors, setErrors] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [page, setPage] = useState(1);
  const [session, setSession] = useState<ReviewItem[]>([]);
  const [position, setPosition] = useState(0);
  const [finished, setFinished] = useState(false);
  const [revision, setRevision] = useState(0);
  const request = useRef(0);
  const reviewing = useRef(false);
  const resume = useRef(reviewParam());
  const inbox = useMemo(() => discoveryInbox(data.survey, data.systems, data.binaries), [data]);
  const load = useCallback(async () => {
    const id = ++request.current;
    const sources = [
      ["survey", "Repeating signals", `survey?view=pending&page=${page}`],
      ["systems", "Dips around known systems", `hunt/dips?campaign=systems&review=open&novel=true&page=${page}`],
      ["binaries", "Dips around binary stars", `hunt/dips?campaign=binaries&review=open&novel=true&page=${page}`],
    ] as const;
    await Promise.allSettled(sources.map(async ([key, name, path]) => {
      try {
        const value = await api<DiscoverySurvey | DipPage>(path);
        if (id !== request.current) return;
        setData(previous => ({ ...previous, [key]: value }));
        setErrors(previous => previous.filter(error => !error.startsWith(`${name}:`)));
      } catch (reason) {
        if (id !== request.current) return;
        setErrors(previous => [...previous.filter(error => !error.startsWith(`${name}:`)), `${name}: ${errorText(reason)}`]);
      }
    }));
    if (id !== request.current) return;
    setLoading(false);
  }, [page]);
  useEffect(() => {
    let pending = false, stopped = false;
    const generation = request;
    const poll = async () => { if (pending || stopped || reviewing.current) return; pending = true; try { await load(); } finally { pending = false; } };
    const first = window.setTimeout(() => void poll(), 0);
    const timer = window.setInterval(() => { if (!document.hidden) void poll(); }, 10000);
    return () => { stopped = true; generation.current++; window.clearTimeout(first); window.clearInterval(timer); };
  }, [load]);
  useEffect(() => {
    if (loading || !resume.current) return;
    const key = resume.current;
    resume.current = null;
    reviewing.current = true;
    let stopped = false;
    const reopen = async () => {
      let item = inbox.find(candidate => candidate.key === key);
      if (!item) {
        if (key.includes(":")) {
          const [jobId, rank] = key.split(":");
          const job = await api<DiscoveryJob>(`jobs/${encodeURIComponent(jobId)}?novel=true`);
          const result = job.results?.find(result => result.screening_summary?.some(signal => signal.rank === Number(rank)));
          const signal = result?.screening_summary?.find(signal => signal.rank === Number(rank));
          if (result && signal?.review_eligible) item = { kind: "survey", key, signal, entry: { job_id: jobId, tic: result.tic, sector: job.sectors[0], state: job.state, signals: [signal], message: job.message, completed_at: 0, errors: {} } };
        } else {
          const dip = await api<HuntDip>(`hunt/dips/${encodeURIComponent(key)}`);
          if (newDiscoveryDip(dip)) item = { kind: "dip", key, dip };
        }
      }
      if (!stopped && item) { reviewing.current = true; setSession([item, ...inbox.filter(candidate => candidate.key !== key)]); setPosition(0); }
      else if (!stopped) { reviewing.current = false; rememberReview(null); }
    };
    void reopen().catch(reason => { if (!stopped) { reviewing.current = false; rememberReview(null); setErrors(previous => [...previous, errorText(reason)]); } });
    return () => { stopped = true; };
  }, [loading, inbox]);
  const control = async () => {
    setBusy(true);
    try { await api("survey", "POST", { action: enabled ? "pause" : "start" }); await load(); }
    catch (reason) { setErrors(previous => [...previous, errorText(reason)]); }
    finally { setBusy(false); }
  };
  const start = (index: number) => { reviewing.current = true; setSession(inbox.slice(index)); setPosition(0); setFinished(false); showResults(); };
  const exit = useCallback(() => { reviewing.current = false; setSession([]); setLoading(true); rememberReview(null); setRevision(value => value + 1); void load(); }, [load]);
  const advance = useCallback(() => {
    if (position + 1 < session.length) setPosition(value => value + 1);
    else { setFinished(true); exit(); }
  }, [position, session.length, exit]);
  const previous = useCallback(() => setPosition(value => Math.max(0, value - 1)), []);
  const saveDip = useCallback((dip: HuntDip) => setSession(items => items.map(item => item.key === dip.id ? { kind: "dip", key: dip.id, dip } : item)), []);
  const saveSignal = useCallback((row: SurveyRow) => setSession(items => items.map(item => item.kind === "survey" && item.key === `${row.entry.job_id}:${row.signal.rank}` ? { ...item, ...row } : item)), []);
  const survey = data.survey;
  const enabled = survey?.enabled ?? (survey?.state === "running" || survey?.state === "waiting");
  const activity = survey ? discoveryActivity(survey) : null;
  const total = survey && data.systems && data.binaries && !errors.length
    ? (survey.pending_count ?? 0) + data.systems.total + data.binaries.total : null;
  const hasMore = survey?.has_more || data.systems?.has_more || data.binaries?.has_more;
  const catalogPending = (survey?.catalog_pending ?? 0) + (data.systems?.catalog_pending ?? 0) + (data.binaries?.catalog_pending ?? 0);
  const unavailableCatalogs = [...new Set([data.survey, data.systems, data.binaries].flatMap(source => source?.catalog_unavailable ?? []))];
  const current = session[position];
  if (current) return <section className={flow.focus} aria-label="Review candidates">
    <header className={flow.focusHeading}><h2>Review candidate</h2><span>{position + 1} / {session.length}</span></header>
    {current.kind === "survey" ? <SurveyReview key={current.key} initial={[{ entry: current.entry, signal: current.signal, investigation: current.investigation }]} start={0} onExit={exit} onComplete={advance} onDecision={saveSignal} onPrevious={position > 0 ? previous : undefined} />
      : <HuntReview key={current.key} initial={[current.dip]} start={0} hasMore={false} campaign={current.dip.campaign} hidden={false} novelOnly onExit={exit} onComplete={advance} onDecision={saveDip} onPrevious={position > 0 ? previous : undefined} />}
  </section>;
  return <>
    <section id="discovery-search" className={flow.search} aria-labelledby="search-title">
      <div><h2 id="search-title">{activity?.title ?? (errors.some(error => error.startsWith("Repeating signals:")) ? "Search status unavailable" : "Loading…")}</h2>
        {activity?.detail && <p className={styles.caption}>{activity.detail}</p>}
        {(activity?.state === "waiting_for_storage" || survey?.wait_reason === "storage") && <p><Link href="/contact">Contact support</Link></p>}
        {activity?.pauseAfterCurrent && <p className={styles.caption}>Pausing after the current star.</p>}
        {activity?.progress != null && <progress className={flow.searchProgress} aria-label="Current star progress" max={100} value={activity.progress} />}
      </div>
      <div className={flow.searchActions}><button className="secondary-button" title="Controls the shared search for everyone" disabled={busy || !survey} onClick={() => void control()}>
        {busy ? <LoaderCircle size={15} className="spin" /> : enabled ? <Pause size={15} /> : <Play size={15} />}{enabled ? "Pause search" : "Start search"}</button>
        <small>{survey ? `${survey.screened.toLocaleString()} searches` : errors.some(error => error.startsWith("Repeating signals:")) ? "Status unavailable" : "Loading…"}</small><small>Shared search</small>
      </div>
    </section>
    <section id="discovery-review" className={flow.section} aria-labelledby="review-title">
      <header className={flow.sectionHeading}><h2 id="review-title">Review{total != null && <span className={flow.badge}>{total.toLocaleString()}</span>}</h2>
        <button className="primary-button" disabled={!inbox.length} onClick={() => start(0)}><Play size={15} /> Review next</button></header>
      {!!errors.length && <div className={styles.error} role="alert"><strong>Could not refresh candidates.</strong>{errors.map((error, index) => <p key={index}>{error}</p>)}<button className="text-button" onClick={() => void load()}>Retry</button></div>}
      {!!unavailableCatalogs.length && <p className={styles.error} role="status">Catalog checks unavailable: {unavailableCatalogs.join(", ")}. Retrying automatically.</p>}
      {finished && <p className={flow.saved} role="status"><Check size={16} /> Decisions saved.</p>}
      {inbox.length ? <Inbox items={inbox} onStart={start} /> : loading ? <p className={styles.empty}><LoaderCircle size={18} className="spin" /> Loading…</p>
        : <div className={flow.empty}><p>{errors.length ? "Candidates unavailable." : catalogPending ? unavailableCatalogs.length ? "Candidates are waiting for catalog checks to recover." : "Catalog checks in progress." : page > 1 ? "No candidates on this page." : "No candidates to review."}</p></div>}
      {!!catalogPending && !!inbox.length && <p className={styles.caption}>Catalog checks pending for {catalogPending.toLocaleString()} signals.</p>}
      {(page > 1 || hasMore) && <div className={styles.pagination}><button className="secondary-button" disabled={page === 1} onClick={() => { setPage(value => value - 1); setData(empty); setLoading(true); }}>Previous</button><span>Page {page}</span><button className="secondary-button" disabled={!hasMore} onClick={() => { setPage(value => value + 1); setData(empty); setLoading(true); }}>Next candidates</button></div>}
      {!!survey?.counts.incomplete && <p className={styles.caption}>{survey.counts.incomplete.toLocaleString()} awaiting evidence.</p>}
    </section>
    <section id="discovery-results" className={flow.section} aria-labelledby="results-title">
      <header className={flow.sectionHeading}><h2 id="results-title">Results</h2>{!!survey?.total && <a className="secondary-button" href="/api/discovery/survey/export" download><Download size={14} /> Search log</a>}</header>
      <InvestigationLibrary key={revision} embedded />
      <DiscoveryDisclosure title="Kept dips"><Hunt initialReview="kept" /></DiscoveryDisclosure>
      <DiscoveryDisclosure title="Observation targets" initialOpen={initialTool === "followup"}><ToiFollowup /></DiscoveryDisclosure>
    </section>
    <DiscoveryDisclosure title="More" initialOpen={initialTool === "rubin" || initialTool === "survey" || initialTool === "dips"}>
      <DiscoveryDisclosure title="Search history" initialOpen={initialTool === "survey"}>{history}</DiscoveryDisclosure>
      <DiscoveryDisclosure title="All dips" initialOpen={initialTool === "dips"}><Hunt /></DiscoveryDisclosure>
      <DiscoveryDisclosure title="Rubin experiments" initialOpen={initialTool === "rubin"}><RubinWorkspace /></DiscoveryDisclosure>
      <DiscoveryDisclosure title="Check a specific target"><CandidateInvestigationStart /></DiscoveryDisclosure>
      <DiscoveryComputers frame={panel => <DiscoveryDisclosure title="Connected computers">{panel}</DiscoveryDisclosure>} />
      <Terms terms={["TIC", "TOI", "BTJD", "Sector", "ppm", "SNR · MES · σ", "ExoFOP"]} />
    </DiscoveryDisclosure>
  </>;
}

export function Inbox({ items, onStart }: { items: ReviewItem[]; onStart: (index: number) => void }) {
  const [shown, setShown] = useState(8);
  return <><div className={styles.tableScroll}><table className={`${styles.table} ${flow.inbox}`}><thead><tr><th>Candidate</th><th>Signal</th><th>Depth</th><th /></tr></thead><tbody>{items.slice(0, shown).map((item, index) => {
    const signal = item.kind === "survey" ? item.signal : item.dip;
    return <tr key={item.key}><td><button className={flow.candidate} onClick={() => onStart(index)}>TIC {signal.tic}</button><small>{item.kind === "survey" ? `Repeating signal · sector ${item.entry.sector}` : item.dip.campaign === "binaries" ? "Dip around a binary star" : "Dip around a known system"}</small></td>
      <td data-label="Signal">{item.kind === "survey" ? `${item.signal.period_days.toFixed(4)} d · ${item.signal.transits} transits` : huntKind(item.dip)}</td><td data-label="Depth">{secondLookDepth(signal.depth_ppm)}</td>
      <td><button className="text-button" onClick={() => onStart(index)}>Review <ArrowRight size={14} /></button></td></tr>;
  })}</tbody></table></div>{items.length > shown && <button className={`text-button ${flow.showMore}`} onClick={() => setShown(value => value + 12)}>Show more</button>}</>;
}
