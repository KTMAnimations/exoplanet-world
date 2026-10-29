"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { ArrowRight, Check, Download, LoaderCircle, Pause, Play } from "lucide-react";
import { discoveryApi as api, discoveryErrorText as errorText } from "@/lib/discovery-client";
import { discoveryActivity, type DiscoveryJob, type DiscoverySurvey } from "@/lib/discovery";
import { discoveryInbox, type DipPage, type ReviewItem } from "@/lib/discovery-pipeline";
import { huntKind, type HuntDip } from "@/lib/hunt";
import { secondLookDepth } from "@/lib/second-look";
import { reviewParam, rememberReview } from "@/lib/review-url";
import { Hunt, HuntReview } from "./hunt-review";
import { SurveyReview, type SurveyRow } from "./survey-review";
import { InvestigationLibrary } from "./investigations-workspace";
import { ToiFollowup } from "./toi-followup";
import { RubinWorkspace } from "./rubin-workspace";
import { DiscoveryComputers } from "./discovery-computers";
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
    const responses = await Promise.allSettled([
      api<DiscoverySurvey>(`survey?view=pending&page=${page}`),
      api<DipPage>(`hunt/dips?campaign=systems&review=open&page=${page}`),
      api<DipPage>(`hunt/dips?campaign=binaries&review=open&page=${page}`),
    ]);
    if (id !== request.current) return;
    const keys = ["survey", "systems", "binaries"] as const;
    const names = ["Repeating signals", "Dips around known systems", "Dips around binary stars"];
    setData(previous => {
      const next = { ...previous };
      responses.forEach((response, index) => {
        if (response.status === "fulfilled") Object.assign(next, { [keys[index]]: response.value });
      });
      return next;
    });
    setErrors(responses.flatMap((response, index) => response.status === "rejected" ? [`${names[index]}: ${errorText(response.reason)}`] : []));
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
          const job = await api<DiscoveryJob>(`jobs/${encodeURIComponent(jobId)}`);
          const result = job.results?.find(result => result.screening_summary?.some(signal => signal.rank === Number(rank)));
          const signal = result?.screening_summary?.find(signal => signal.rank === Number(rank));
          if (result && signal) item = { kind: "survey", key, signal, entry: { job_id: jobId, tic: result.tic, sector: job.sectors[0], state: job.state, signals: [signal], message: job.message, completed_at: 0, errors: {} } };
        } else {
          const dip = await api<HuntDip>(`hunt/dips/${encodeURIComponent(key)}`);
          item = { kind: "dip", key, dip };
        }
      }
      if (!stopped && item) { reviewing.current = true; setSession([item, ...inbox.filter(candidate => candidate.key !== key)]); setPosition(0); }
      else if (!stopped) { reviewing.current = false; rememberReview(null); setErrors(previous => [...previous, "This saved review could not be reopened. Choose a candidate below."]); }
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
  const current = session[position];
  if (current) return <section className={flow.focus} aria-label="Review candidates">
    <header className={flow.focusHeading}><div><span className={flow.eyebrow}>Step 2 · Review candidates</span><h2>Keep what deserves a closer look</h2></div><span>{position + 1} / {session.length} in this batch</span></header>
    <p className={styles.caption}>Your decision is saved before the next candidate opens. Investigate queues the remaining checks automatically.</p>
    {current.kind === "survey" ? <SurveyReview key={current.key} initial={[{ entry: current.entry, signal: current.signal, investigation: current.investigation }]} start={0} onExit={exit} onComplete={advance} onDecision={saveSignal} onPrevious={position > 0 ? previous : undefined} />
      : <HuntReview key={current.key} initial={[current.dip]} start={0} hasMore={false} campaign={current.dip.campaign} hidden={false} onExit={exit} onComplete={advance} onDecision={saveDip} onPrevious={position > 0 ? previous : undefined} />}
  </section>;
  return <>
    <ol className={flow.steps} aria-label="Discovery pipeline">
      <li><a href="#discovery-search"><span>1</span><div><strong>Search</strong><small>Runs automatically</small></div></a></li>
      <li><a href="#discovery-review"><span>2</span><div><strong>Review</strong><small>Your decisions</small></div></a></li>
      <li><a href="#discovery-results"><span>3</span><div><strong>Results</strong><small>Reports & next observations</small></div></a></li>
    </ol>
    <section id="discovery-search" className={flow.search} aria-labelledby="search-title">
      <div><span className={flow.eyebrow}>1 · Automatic search</span><h2 id="search-title">{activity?.title ?? "Loading search status…"}</h2>
        <p>Discovery finds light curves, checks signals against catalogs, and gathers follow-up evidence. It keeps working when you leave this page.</p>
        {activity?.detail && <p className={styles.caption}>{activity.detail}</p>}
        {(activity?.state === "waiting_for_storage" || survey?.wait_reason === "storage") && <p><Link href="/contact">Contact support to resume discovery</Link></p>}
        {activity?.pauseAfterCurrent && <p className={styles.caption}>Pausing after the current star.</p>}
        {activity?.progress != null && <progress className={flow.searchProgress} aria-label="Current star progress" max={100} value={activity.progress} />}
      </div>
      <div className={flow.searchActions}><button className="secondary-button" disabled={busy || !survey} onClick={() => void control()}>
        {busy ? <LoaderCircle size={15} className="spin" /> : enabled ? <Pause size={15} /> : <Play size={15} />}{enabled ? "Pause discovery" : "Start discovery"}</button>
        <small>{survey ? `${survey.screened.toLocaleString()} star / sector searches saved` : "Loading…"}</small><small>Shared search · changes apply to everyone</small>
      </div>
    </section>
    <section id="discovery-review" className={flow.section} aria-labelledby="review-title">
      <header className={flow.sectionHeading}><div><span className={flow.eyebrow}>2 · Your review</span><h2 id="review-title">Candidates to review{total != null && <span className={flow.badge}>{total.toLocaleString()}</span>}</h2><p>One queue for dips and repeating signals. Review the evidence, then keep, investigate, or dismiss.</p></div>
        <button className="primary-button" disabled={loading || !inbox.length} onClick={() => start(0)}><Play size={15} /> Review next</button></header>
      {!!errors.length && <div className={styles.error} role="alert"><strong>Some discovery data could not be refreshed.</strong>{errors.map((error, index) => <p key={index}>{error}</p>)}<button className="text-button" onClick={() => void load()}>Retry</button></div>}
      {finished && <p className={flow.saved} role="status"><Check size={16} /> Review batch finished. Your choices are saved below.</p>}
      {loading ? <p className={styles.empty}><LoaderCircle size={18} className="spin" /> Loading candidates…</p> : inbox.length ? <Inbox items={inbox} onStart={start} />
        : <div className={flow.empty}><Check size={22} /><h3>{errors.length ? "Review queue is partially unavailable" : page > 1 ? "No candidates on this page" : "You’re caught up"}</h3><p>{errors.length ? "Retry to check every search. Saved results remain available below." : page > 1 ? "Return to the first page to see the current queue." : "New candidates will appear here as the automatic search finds them. You can use your saved results below."}</p></div>}
      {(page > 1 || hasMore) && <div className={styles.pagination}><button className="secondary-button" disabled={page === 1} onClick={() => { setPage(value => value - 1); setData(empty); setLoading(true); }}>Previous</button><span>Page {page}</span><button className="secondary-button" disabled={!hasMore} onClick={() => { setPage(value => value + 1); setData(empty); setLoading(true); }}>Next candidates</button></div>}
      {!!survey?.counts.incomplete && <p className={styles.caption}>{survey.counts.incomplete.toLocaleString()} signals are awaiting evidence. Unfinished checks retry automatically while discovery runs.</p>}
    </section>
    <section id="discovery-results" className={flow.section} aria-labelledby="results-title">
      <header className={flow.sectionHeading}><div><span className={flow.eyebrow}>3 · Saved outputs</span><h2 id="results-title">Results & next steps</h2><p>Open an investigation report, revisit a kept signal, or find a target for your next observation.</p></div>{!!survey?.total && <a className="secondary-button" href="/api/discovery/survey/export" download><Download size={14} /> Search log</a>}</header>
      <h3 className={flow.outputTitle}>Investigation reports</h3><p className={styles.caption}>Investigate a repeating signal to queue source checks and a report. New TESS data is checked automatically.</p>
      <InvestigationLibrary key={revision} embedded />
      <DiscoveryDisclosure title="Kept dips"><Hunt initialReview="kept" /></DiscoveryDisclosure>
      <DiscoveryDisclosure title="Targets for your next observation" initialOpen={initialTool === "followup"}><ToiFollowup /></DiscoveryDisclosure>
    </section>
    <DiscoveryDisclosure title="Search history & specialist tools" initialOpen={initialTool === "rubin" || initialTool === "survey" || initialTool === "dips"}>
      <DiscoveryDisclosure title="Search history & all screening outcomes" initialOpen={initialTool === "survey"}>{history}</DiscoveryDisclosure>
      <DiscoveryDisclosure title="All dips & previous decisions" initialOpen={initialTool === "dips"}><Hunt /></DiscoveryDisclosure>
      <DiscoveryDisclosure title="Rubin experiments" initialOpen={initialTool === "rubin"}><RubinWorkspace /></DiscoveryDisclosure>
      <DiscoveryDisclosure title="Connected computers"><DiscoveryComputers /></DiscoveryDisclosure>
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
  })}</tbody></table></div>{items.length > shown && <button className={`text-button ${flow.showMore}`} onClick={() => setShown(value => value + 12)}>Show more candidates</button>}</>;
}
