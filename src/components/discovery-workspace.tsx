"use client";
import { DiscoveryComputers } from "./discovery-computers";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { ArrowLeft, ArrowUpRight, Download, LockKeyhole, Play, Pause, LoaderCircle, Bookmark } from "lucide-react";
import { DiscoveryRestartNotice, PrivateWorkspacePrompt, usePrivateWorkspaceAccess } from "./private-workspace-access";
import { discoveryCatalogClass, discoveryFollowupEligible, type DiscoveryJointFit, discoveryActive, discoveryGroups, discoveryGroup, discoveryDecision, discoveryActivity, type DiscoveryGroup, discoveryCatalogAssessment, discoveryFollowupAssessment, discoverySignalSummary, type DiscoveryCandidate, type DiscoveryJob, type DiscoveryResult, type DiscoveryReview, type DiscoverySurvey } from "@/lib/discovery";
import { supportUrl } from "@/lib/support";
import styles from "./discovery.module.css";
import { discoveryApi as api, discoveryErrorText as errorText } from "@/lib/discovery-client";
import { DiscoveryFigureViewer as Figure } from "./discovery-figure";
import { InvestigateButton, InvestigationLibrary } from "./investigations-workspace";
import { DiscoveryContribute } from "./discovery-contribute";
import { RubinWorkspace } from "./rubin-workspace";
import { AsteroidsWorkspace } from "./asteroids-workspace";
import { ToiFollowup } from "./toi-followup";
import { Hunt } from "./hunt-review";
import { decideSurvey, StartReview, SurveyReview, SurveyTable, surveyKey, type SurveyRow } from "./survey-review";
import { reviewParam, rememberReview } from "@/lib/review-url";
import { Terms, type Term } from "./terms";
import { showResults } from "./second-look-review";
import local from "./second-look.module.css";

type TessView = "dips" | "survey" | "followup" | "investigations";
function Support({ id }: { id?: string }) { return id ? <a href={supportUrl(id, "discovery")}>Contact support <ArrowUpRight size={13} /></a> : <Link href="/contact">Contact support <ArrowUpRight size={13} /></Link>; }
const external = { target: "_blank", rel: "noreferrer" };

type WorkspaceProps = { userId?: string; accountLoading: boolean; onSignIn: () => void };
export function DiscoveryWorkspace(props: WorkspaceProps) {
  return <Suspense fallback={<div className={`product-page ${styles.page}`}><h1>Discover</h1><p className={styles.empty}>Loading…</p></div>}><Workspace {...props} /></Suspense>;
}
function Workspace({ userId, accountLoading, onSignIn }: WorkspaceProps) {
  const { discoveryId, investigationId } = useParams<{ discoveryId?: string; investigationId?: string }>();
  const pathname = usePathname();
  const query = useSearchParams();
  const router = useRouter();
  const investigating = pathname.startsWith("/discover/investigations");
  const source = !investigating && query.get("source") === "asteroids" ? "asteroids" : !investigating && query.get("source") === "rubin" ? "rubin" : "tess";
  const requestedView = query.get("tess");
  const tessView: TessView = investigating ? "investigations" : requestedView === "survey" || requestedView === "followup" || requestedView === "dips" ? requestedView : "dips";
  useEffect(() => {
    if (requestedView !== "second-look") return;
    const url = new URL(window.location.href);
    url.searchParams.set("tess", "dips");
    url.searchParams.delete("review"); url.searchParams.delete("group");
    window.history.replaceState(window.history.state, "", url);
  }, [requestedView]);
  const changeSource = (next: "tess" | "rubin" | "asteroids") => {
    if (investigating) { router.push(`/discover?source=${next}`, { scroll: false }); return; }
    const url = new URL(window.location.href);
    url.searchParams.set("source", next);
    window.history.pushState(null, "", url);
  };
  const changeTessView = (next: TessView) => {
    if (next === "investigations") { router.push("/discover/investigations", { scroll: false }); return; }
    if (investigating) { router.push(`/discover?tess=${next}`, { scroll: false }); return; }
    const url = new URL(window.location.href);
    url.searchParams.set("tess", next);
    url.searchParams.delete("review"); url.searchParams.delete("group");
    window.history.pushState(null, "", url);
  };
  return <div className={`product-page ${styles.page}`}>
    <header className={`page-head ${styles.pageHead}`}><div><h1>Discover</h1>{!discoveryId && <p className={styles.caption}>{source === "asteroids" ? "Follow moving objects through real observations and review the evidence." : "Find transit signals, review the evidence, and investigate promising candidates in one place."}</p>}</div></header>
    {!discoveryId && <div className="record-tabs" aria-label="Discovery data source"><button className={source === "tess" ? "active" : ""} aria-pressed={source === "tess"} onClick={() => changeSource("tess")}>TESS</button><button className={source === "rubin" ? "active" : ""} aria-pressed={source === "rubin"} onClick={() => changeSource("rubin")}>Rubin</button><button className={source === "asteroids" ? "active" : ""} aria-pressed={source === "asteroids"} onClick={() => changeSource("asteroids")}>Asteroids</button></div>}
    {!discoveryId && !investigationId && source === "tess" && <DiscoveryContribute />}
    <DiscoveryContent key={userId ?? "signed-out"} source={source} tessView={tessView} onTessView={changeTessView} discoveryId={discoveryId} investigationId={investigationId} userId={userId} accountLoading={accountLoading} onSignIn={onSignIn} />
  </div>;
}
function DiscoveryContent({ userId, accountLoading, onSignIn, discoveryId, investigationId, source, tessView, onTessView }: { userId?: string; accountLoading: boolean; onSignIn: () => void; discoveryId?: string; investigationId?: string; source: "tess" | "rubin" | "asteroids"; tessView: TessView; onTessView: (view: TessView) => void }) {
  const access = usePrivateWorkspaceAccess();
  const controlSurvey = async (action: "start" | "pause") => { await api("survey", "POST", { action }); };
  return <section className={styles.resultsWorkspace} aria-label="Results workspace">
      {!discoveryId && <header className={styles.workspaceHeading}><div><h2>{source === "asteroids" ? "Asteroids" : "Results"}</h2></div>{access.unlocked && userId && <button className="secondary-button" disabled={access.busy} onClick={() => void access.lock()}><LockKeyhole size={14} /> Lock</button>}</header>}
      <DiscoveryRestartNotice />
      {accountLoading ? <p className={styles.empty}>Loading…</p> : access.checking || !userId || !access.unlocked ? <PrivateWorkspacePrompt access={access} title="results" onSignIn={onSignIn} /> : discoveryId ? <><SearchDetail key={discoveryId} id={discoveryId} /><Terms terms={["TIC", "TOI", "CTOI", "TCE", "SPOC", "Sector", "BTJD", "ppm", "SNR · MES · σ", "Odd · Even", "Centroid", "ExoFOP", "ADS"]} /></> : source === "asteroids" ? <AsteroidsWorkspace /> : source === "rubin" ? <RubinWorkspace /> : <>
        <div className="record-tabs" aria-label="TESS workspace"><button className={tessView === "dips" ? "active" : ""} aria-pressed={tessView === "dips"} onClick={() => onTessView("dips")}>Dips</button><button className={tessView === "survey" ? "active" : ""} aria-pressed={tessView === "survey"} onClick={() => onTessView("survey")}>Survey</button><button className={tessView === "followup" ? "active" : ""} aria-pressed={tessView === "followup"} onClick={() => onTessView("followup")}>Follow-up</button><button className={tessView === "investigations" ? "active" : ""} aria-pressed={tessView === "investigations"} onClick={() => onTessView("investigations")}>Investigations</button></div>
        {!investigationId && <p className={styles.caption}>{tessPurpose[tessView]}</p>}
        {tessView === "investigations" ? <InvestigationLibrary key={investigationId ?? "library"} id={investigationId} /> : <>
          {tessView === "dips" ? <Hunt /> : tessView === "followup" ? <ToiFollowup /> : <Survey onControl={controlSurvey} />}
          <Terms terms={tessTerms[tessView]} />
        </>}
      </>}
    </section>;
}

/** What each catalog association means for whether the signal is that catalogued object. */
const matchMeaning: Record<string, string> = {
  ephemeris_candidate: "Its transits line up with this one: the same object.",
  inconsistent_ephemeris: "Same period, but its transits fall at other times.",
  ambiguous_harmonic: "Lines up at half or twice the period; which is real is unclear.",
  period_only: "Same period; transit times could not be compared.",
  single_event_association: "A single catalogued transit overlaps one of these.",
};

/** The names each TESS tab shows. */
const tessTerms: Record<Exclude<TessView, "investigations">, Term[]> = {
  dips: ["TIC", "TOI", "BTJD", "T", "Sector", "ppm", "SNR · MES · σ", "PDCSAP · SAP", "ExoFOP"],
  survey: ["TIC", "TOI", "TESS EB catalog", "Sector", "ppm", "SNR · MES · σ", "β", "Odd · Even", "Phase 0.5", "Centroid", "ExoFOP"],
  followup: ["TOI", "TIC", "T", "ppm", "Ephemeris", "BTJD", "ExoFOP"],
};

/** What each TESS tab holds and what a reviewer decides there. */
const tessPurpose: Record<TessView, string> = {
  dips: "Dips left around known planets and eclipsing binaries once their catalogued transits and eclipses are removed: possible unknown planets around known stars. Keep the ones that look like transits.",
  survey: "This site's own search of TESS stars for repeating transits. Ready to inspect holds signals no catalog has categorized; known ones are under Catalog matches. Tabs count signals; one search can find several.",
  followup: "Known TESS candidates, not yet confirmed or ruled out, whose transit times or periods need new observations.",
  investigations: "A closer look at candidates selected here: prior reports, transit checks, and which star is dimming. Start with a TOI below or choose Investigate while reviewing signals.",
};

function GroupHelp({ group }: { group?: DiscoveryGroup }) {
  const groups = group ? [group] : Object.keys(discoveryGroups) as DiscoveryGroup[];
  return <details className={styles.groupHelp}><summary>{group ? `About ${discoveryGroups[group].label}` : "About these groups"}</summary>
    <dl>{groups.map(key => <div key={key}><dt>{discoveryGroups[key].label}</dt><dd>{discoveryGroups[key].description}<p>{discoveryGroups[key].next}</p></dd></div>)}</dl>
  </details>;
}
function Survey({ onControl }: { onControl: (action: "start" | "pause") => Promise<void> }) {
  const [survey, setSurvey] = useState<DiscoverySurvey | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [page, setPage] = useState(1);
  const [view, setView] = useState<DiscoveryGroup | "history">(() => {
    const saved = reviewParam("group");
    return saved === "incomplete" || saved === "screened" || saved === "reported" || saved === "history" ? saved : "shortlist";
  });
  const [loaded, setLoaded] = useState("");
  const latestLoad = useRef(0);
  const load = useCallback(async () => {
    const request = ++latestLoad.current;
    try {
      const state = await api<DiscoverySurvey>(`survey?page=${page}&view=${view === "history" ? "all" : view}`);
      if (request !== latestLoad.current) return;
      setSurvey(state); setLoaded(`${view}:${page}`); setError("");
    } catch (error) { if (request === latestLoad.current) setError(errorText(error)); }
  }, [page, view]);
  useEffect(() => { let stopped = false, pending = false; const poll = async () => { if (stopped || pending) return; pending = true; await load(); pending = false; }; const initial = window.setTimeout(() => void poll(), 0); const timer = window.setInterval(() => { if (!document.hidden) void poll(); }, 5000); return () => { stopped = true; window.clearTimeout(initial); window.clearInterval(timer); }; }, [load]);
  const control = async (action: "start" | "pause") => { setBusy(true); try { await onControl(action); await load(); } catch (error) { setError(errorText(error)); } finally { setBusy(false); } };
  const selectView = (next: typeof view) => { setView(next); setPage(1); };
  const enabled = survey?.enabled ?? (survey?.state === "running" || survey?.state === "waiting");
  const activity = survey ? discoveryActivity(survey) : null;
  const ready = loaded === `${view}:${page}`;
  const [overrides, setOverrides] = useState<Record<string, SurveyRow>>({});
  const [decisionBusy, setDecisionBusy] = useState<string | null>(null);
  const [reviewing, setReviewing] = useState<number | null>(null);
  const rows: SurveyRow[] = useMemo(() => ready ? survey?.entries.flatMap(entry => entry.signals.filter(signal => discoveryGroup(signal) === view)
    .map(signal => overrides[`${entry.job_id}:${signal.rank}`] ?? { entry, signal })) ?? [] : [], [ready, survey, view, overrides]);
  const decide = async (row: SurveyRow, action: "investigate" | "dismiss" | "reset", reason?: string) => {
    setDecisionBusy(surveyKey(row));
    try { const updated = await decideSurvey(row, action, reason); setOverrides(all => ({ ...all, [surveyKey(updated)]: updated })); setError(""); }
    catch (error) { setError(errorText(error)); } finally { setDecisionBusy(null); }
  };
  // A reload during review reopens the same signal from its group's page.
  const resumeKey = useRef(reviewParam());
  useEffect(() => {
    if (!resumeKey.current || !ready) return;
    const index = rows.findIndex(row => surveyKey(row) === resumeKey.current);
    resumeKey.current = null;
    if (index >= 0) setReviewing(index); else rememberReview(null);
  }, [ready, rows]);
  useEffect(() => { rememberReview(reviewing != null && view !== "shortlist" ? view : null, "group"); }, [reviewing, view]);
  if (reviewing != null && rows.length) return <SurveyReview initial={rows} start={reviewing} onExit={() => { setReviewing(null); setOverrides({}); void load(); }} />;
  const groups = [
    ["shortlist", "Ready to inspect", survey?.counts?.shortlist], ["incomplete", "Awaiting evidence", survey?.counts?.incomplete], ["screened", "Flagged", survey?.counts?.screened], ["reported", "Catalog matches", survey?.counts?.reported], ["history", "All searches", survey?.total],
  ] as const;
  return <>
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button> <Support /></p>}
    <div className={`${styles.toolbar} ${local.filters}`}>
      <div className={styles.tabs} aria-label="Signal groups">{groups.map(([value, label, count]) => <button key={value} aria-pressed={view === value} onClick={() => selectView(value)}>{label}<span className={styles.count}>{count?.toLocaleString() ?? "—"}</span></button>)}</div>
      {view !== "history" && view !== "reported" && !!rows.length && <StartReview onStart={() => { setReviewing(0); showResults(); }} />}
    </div>
    <p className={styles.caption} aria-live="polite">{survey ? `${survey.screened.toLocaleString()} stars screened. ` : ""}{error && survey ? "Status unavailable" : activity?.title ?? "Loading…"}
      {survey?.active_search && ` · TIC ${survey.active_search.targets.join(", ")}, sector ${survey.active_search.sectors.join(", ")}`}{activity?.progress != null && ` · ${activity.progress}%`}
      {activity?.pauseAfterCurrent && " · Pausing after this star"}{!enabled && survey?.shared && ["running", "waiting"].includes(survey.state) && " · Running for other accounts"}
      {survey?.state === "waiting" && !!survey.next_check && ` · Next check ${new Date(survey.next_check * 1000).toLocaleString()}`}.{" "}
      <button className="text-button" disabled={busy || !survey} onClick={() => void control(enabled ? "pause" : "start")}>{busy ? <LoaderCircle className="spin" size={14} /> : enabled ? <Pause size={14} /> : <Play size={14} />} {enabled ? "Pause survey" : "Start survey"}</button>
      {survey?.active_job && <> <Link href={survey.active_search?.investigation_id ? `/discover/investigations/${survey.active_search.investigation_id}` : `/discover/${survey.active_job}`}>{survey.active_search?.investigation_id ? "Investigation" : "Current search"} <ArrowUpRight size={12} /></Link></>}
      {survey && activity && (activity.state === "waiting_for_storage" || (activity.state === "waiting" && survey.wait_reason === "storage")) && <> <Support id={survey.active_job} /></>}</p>
    {!!survey?.incomplete_searches && view !== "history" && <p className={styles.caption}>{survey.incomplete_searches} search{survey.incomplete_searches === 1 ? "" : "es"} did not finish. Ones stopped by a temporary archive error retry automatically. <button className="text-button" onClick={() => selectView("history")}>View history</button></p>}
    {!ready ? <p className={styles.empty}>{error ? "Results unavailable." : <LoaderCircle size={18} className="spin" />}</p> : view === "history" ? <div className={styles.history}>{survey?.entries.length ? survey.entries.map(entry => <Link className={styles.historyRow} key={entry.job_id} href={`/discover/${entry.latest_recheck ?? entry.job_id}`}><span><strong>TIC {entry.tic}</strong><small>Sector {entry.sector} · {entry.state === "complete" ? "Saved" : entry.state === "cancelled" ? "Stopped" : "Incomplete"} · {entry.signals.length} signal{entry.signals.length === 1 ? "" : "s"}</small></span><span>{entry.message}</span><ArrowUpRight size={16} /></Link>) : <p className={styles.empty}>No completed searches yet.</p>}</div>
      : rows.length ? <SurveyTable rows={rows} busy={decisionBusy} onStart={index => { setReviewing(index); showResults(); }} onDecide={(row, action, reason) => void decide(row, action, reason)} />
      : <p className={styles.empty}>{view === "shortlist" ? "No signals ready to inspect yet." : view === "screened" ? "No flagged signals." : view === "reported" ? "No catalog matches yet." : "No signals awaiting evidence."}</p>}
    {(page > 1 || survey?.has_more) && <div className={styles.pagination}><button className="secondary-button" disabled={page === 1} onClick={() => setPage(p => p - 1)}>Previous</button><span>Page {page}</span><button className="secondary-button" disabled={!ready || !survey?.has_more} onClick={() => setPage(p => p + 1)}>Next</button></div>}
    {view !== "history" && <GroupHelp group={view} />}
    <details className={styles.methods}><summary>Your computers</summary><DiscoveryComputers /></details>
    <details className={styles.methods}><summary>Methods</summary><MethodLinks />{!!survey?.total && <a href="/api/discovery/survey/export" download><Download size={14} /> Export audit log</a>}</details>
  </>;
}
function MethodLinks() { return <div className={styles.sources}><a {...external} href="https://docs.astropy.org/en/stable/timeseries/bls.html">Astropy BLS ↗</a><a {...external} href="https://lightkurve.github.io/lightkurve/">Lightkurve ↗</a><a {...external} href="https://github.com/mkunimoto/LEO-Vetter">LEO-Vetter code ↗</a><a {...external} href="https://arxiv.org/abs/2509.10619">Vetting paper ↗</a><a {...external} href="https://archive.stsci.edu/missions-and-data/tess">MAST data ↗</a></div>; }

function SearchDetail({ id }: { id: string }) {
  const router = useRouter();
  const [job, setJob] = useState<DiscoveryJob | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => { try { setJob(await api<DiscoveryJob>(`jobs/${id}`)); setError(""); } catch (error) { setError(errorText(error)); } }, [id]);
  useEffect(() => {
    let alive = true;
    const initial = window.setTimeout(() => {
      const request = new URLSearchParams(window.location.search).get("view") === "screening"
        ? api<DiscoveryJob>(`jobs/${id}`)
        : api<DiscoveryJob>(`jobs/${id}`, "POST", { action: "details" });
      void request.then(updated => {
        if (alive) { setJob(updated); setError(""); }
      }).catch(error => {
        if (!alive) return;
        setError(errorText(error));
        // Queue pressure must not hide the permanent screening summary.
        void api<DiscoveryJob>(`jobs/${id}`).then(saved => { if (alive) setJob(saved); }).catch(() => {});
      });
    }, 0);
    return () => { alive = false; window.clearTimeout(initial); };
  }, [id]);
  const active = job ? discoveryActive(job) : false;
  const pendingStages = (job?.stage_jobs?.some(stage => ["queued", "running", "paused"].includes(stage.state)) ?? false)
    || ["queued", "running", "paused"].includes(job?.evidence?.state ?? "");
  useEffect(() => {
    if (job?.evidence?.state === "rebuilt" && !job.render_job && job.evidence.job_id && job.evidence.job_id !== id
        && new URLSearchParams(window.location.search).get("view") !== "screening")
      router.replace(`/discover/${encodeURIComponent(job.evidence.job_id)}${window.location.search}`);
  }, [job?.evidence?.state, job?.evidence?.job_id, job?.render_job, id, router]);
  useEffect(() => { if (!active && !pendingStages) return; let pending = false; const timer = window.setInterval(async () => { if (pending || document.hidden) return; pending = true; await load(); pending = false; }, 4000); return () => window.clearInterval(timer); }, [active, pendingStages, load]);
  const action = async (body: unknown) => { setBusy(true); setError(""); try { const updated = await api<DiscoveryJob>(`jobs/${id}`, "POST", body); setJob(updated); if (updated.render_job) router.push(`/discover/${encodeURIComponent(updated.render_job)}`); return true; } catch (error) { setError(errorText(error)); return false; } finally { setBusy(false); } };
  return <>
    <div className={styles.toolbar}><Link href="/discover"><ArrowLeft size={15} /> Back to Discover</Link>{!!job?.results?.length && <a className="secondary-button" href={`/api/discovery/jobs/${id}/export${job.evidence && job.evidence.state !== "ready" ? "?summary=true" : ""}`}><Download size={14} /> {job.evidence && job.evidence.state !== "ready" ? "Download screening record" : "Download evidence"}</a>}</div>
    {job?.parent_job && <p className={styles.caption}>{job.cache_rebuild_of ? "Regenerated details" : job.operation === "recheck" ? "Updated checks" : job.operation === "render" ? "Scientific figures" : job.operation === "source" ? "Source verification" : `Follow-up · sector ${job.sectors.join(", ")}`} · <Link href={`/discover/${job.parent_job}${job.cache_rebuild_of ? "?view=screening" : ""}`}>{job.cache_rebuild_of ? "Original screening" : "Previous evidence"}</Link></p>}
    {/* Running stages stay in view; finished ones are history. */}
    {[true, false].map(running => { const stages = job?.stage_jobs?.filter(stage => ["queued", "running", "paused"].includes(stage.state) === running) ?? [];
      if (!stages.length) return null;
      const list = <div className={styles.caption}>{stages.map(stage => <p key={stage.id}><Link href={`/discover/${stage.id}`}>{stage.operation === "search" ? "Regenerated details" : stage.operation === "render" ? "Scientific figures" : stage.operation === "source" ? "Source verification" : stage.operation === "recheck" ? "Updated checks" : "Additional observations"}</Link> · {stage.message ?? stage.state}</p>)}</div>;
      return running ? <div key="running">{list}</div> : <details key="done" className={styles.methods}><summary>Processing history ({stages.length})</summary>{list}</details>; })}
    {job?.latest_recheck && <p className={styles.caption}><Link href={`/discover/${job.latest_recheck}`}>View updated checks <ArrowUpRight size={14} /></Link></p>}
    {!!job?.followups?.length && <details className={styles.methods}><summary>Follow-up history</summary>{job.followups.map(item => <p key={item.id}><Link href={`/discover/${item.id}`}>Sector {item.sectors.join(", ")}</Link> · {item.measured_sectors.length ? "Measurements available" : "Incomplete · scheduled to retry"}</p>)}</details>}
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button> <Support id={id} /></p>}
    {!job ? <p className={styles.empty}>{error ? "Evidence unavailable." : "Loading evidence…"}</p> : <>
      {job.state !== "complete" && <div className={styles.activity}><div><strong>{job.message}</strong><p>Sector {job.sectors.join(", ")}</p></div>{active && <><progress aria-label={job.message} max="100" value={job.progress} />{!job.shared && <button className="secondary-button" disabled={busy} onClick={() => void action({ action: "cancel" })}>Stop search</button>}</>}</div>}
      {Object.entries(job.errors ?? {}).map(([tic, message]) => <p className={styles.error} key={tic}>TIC {tic}: {errorText(new Error(message))} <Support id={id} /></p>)}
      {job.evidence && job.evidence.state !== "ready" ? <section className={styles.result} aria-live="polite">
        <h2>TIC {job.targets.join(", ")}</h2><p>{job.evidence.message}</p>
        {job.evidence.state === "rebuilt" && job.evidence.job_id && <Link href={`/discover/${job.evidence.job_id}`}>View regenerated details <ArrowUpRight size={14} /></Link>}
        {["queued", "running", "paused"].includes(job.evidence.state) && <progress aria-label="Preparing details" max="100" value={job.evidence.progress} />}
        {["expired", "failed"].includes(job.evidence.state) && <button className="secondary-button" disabled={busy} onClick={() => void action({ action: "details", retry: true })}>{job.evidence.state === "failed" ? "Retry details" : "Prepare details"}</button>}
        <p className={styles.caption}>Saved screening summary</p>
        {job.results?.map(result => <div key={result.tic}><InputCoverage result={result} />{result.candidates.map(candidate => <p key={candidate.rank}>Signal {candidate.rank} · {discoverySignalSummary(candidate)}<br />{result.screening_summary?.find(signal => signal.rank === candidate.rank) ? discoveryDecision(result.screening_summary.find(signal => signal.rank === candidate.rank)!) : discoveryCatalogAssessment(candidate, result.known)}</p>)}{!result.candidates.length && <p>No signals recorded.</p>}</div>)}
      </section> : job.results?.map(result => <Result key={result.tic} result={result} job={job} busy={busy || active} onAction={action} />)}
    </>}
  </>;
}
function Result({ result, job, busy, onAction }: { result: DiscoveryResult; job: DiscoveryJob; busy: boolean; onAction: (body: unknown) => Promise<boolean> }) {
  const [rank, setRank] = useState(1);
  useEffect(() => {
    const query = new URLSearchParams(window.location.search);
    const requested = Number(query.get("signal")), period = Number(query.get("period"));
    // A recheck can renumber signals; the period identifies the one that was linked.
    const match = period > 0 ? result.candidates.find(c => c.rank === requested && Math.abs(c.period_days / period - 1) < .01)
      ?? result.candidates.find(c => Math.abs(c.period_days / period - 1) < .01) : result.candidates.find(c => c.rank === requested);
    if (match) { const timer = window.setTimeout(() => setRank(match.rank), 0); return () => window.clearTimeout(timer); }
  }, [result.candidates]);
  const candidate = result.candidates.find(c => c.rank === rank) ?? result.candidates[0];
  return <article className={styles.result}><header className={styles.resultHead}><div><h2>TIC {result.tic}</h2><p>{job.parent_job && "Original search · "}{result.cadences.toLocaleString()} measurements · {result.products.map(p => `sector ${p.sector}`).join(", ")}</p></div><a {...external} href={result.known.exofop_url}>ExoFOP <ArrowUpRight size={14} /></a></header>
    <InputCoverage result={result} />
    <ExtendedSearch result={result} job={job} disabled={busy} />
    {job.parent_job && job.operation === "followup" && <p className={styles.caption}>Original search and follow-up measurements are shown separately.</p>}
    {result.report_error && <p className={styles.error}>{errorText(new Error(result.report_error))} <Support id={job.id} /></p>}
    {result.figures?.filter(f => !f.file.includes("periodogram")).map(figure => <Figure key={figure.file} figure={figure} id={job.id} />)}
    {!result.figures?.length && (result.figure_state === "deferred" ? <p className={styles.note}>Measurements and light-curve checks are saved. <button className="secondary-button" disabled={busy} onClick={() => void onAction({ action: "render" })}>Show scientific figures</button></p> : <p className={styles.note}>The original measurements remain available in Download evidence.</p>)}
    <div className={styles.tabs} aria-label="Detected signals">{result.candidates.map(c => <button key={c.rank} aria-pressed={candidate?.rank === c.rank} onClick={() => setRank(c.rank)}>Signal {c.rank} · {c.period_days.toFixed(3)} days</button>)}</div>
    {candidate && <Signal key={`${result.tic}:${candidate.rank}`} candidate={candidate} result={result} job={job} busy={busy} onAction={onAction} />}
    <details className={styles.methods}><summary>Data & reproducibility</summary>{result.figures?.filter(f => f.file.includes("periodogram")).map(figure => <Figure key={figure.file} figure={figure} id={job.id} />)}<p>{result.algorithm} · {result.time_system} · {result.quality_rejected} quality-rejected measurements</p><p>{Object.entries(result.software ?? {}).map(([name, version]) => `${name} ${version}`).join(" · ")}</p>{result.products.map(p => <p key={p.uri}><strong>Sector {p.sector} · {p.pipeline} · {p.flux_column}</strong><br /><code>{p.uri}</code><br /><code>SHA-256 {p.sha256}</code></p>)}<MethodLinks /></details>
  </article>;
}
function ExtendedSearch({ result, job, disabled }: { result: DiscoveryResult; job: DiscoveryJob; disabled: boolean }) {
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const requested = job.sectors.filter(sector => sector >= 1 && sector <= 999);
  const sectors = (requested.length ? requested : result.products.map(product => product.sector)
    .filter(sector => sector >= 1 && sector <= 999)).slice(0, 4);
  const start = async () => {
    if (pending || !sectors.length) return;
    setPending(true); setError("");
    try {
      const created = await api<DiscoveryJob>("jobs", "POST", { targets: [result.tic], sectors, source: job.source,
        period_min: .5, period_max: 60, trend_days: 2, mask_known: false, extended_search: true });
      router.push(`/discover/${encodeURIComponent(created.id)}`);
    } catch (cause) { setError(errorText(cause)); }
    finally { setPending(false); }
  };
  if (job.extended_search) return <p className={styles.caption}>Extended search · orbital periods up to {job.period_max} days</p>;
  return <details className={styles.methods}><summary>Search longer orbits</summary>
    <p>Use more of this star’s observations and look for orbital periods up to 60 days. This can take several minutes.</p>
    <button className="secondary-button" disabled={disabled || pending || !sectors.length} onClick={() => void start()}>
      {pending ? "Starting extended search…" : "Run extended search"}
    </button>
    {error && <p className={styles.error} role="alert">{error}</p>}
  </details>;
}

function InputCoverage({ result }: { result: DiscoveryResult }) {
  const unavailable = result.initial_coverage?.archive_selection?.unavailable_products;
  if (!unavailable?.length) return null;
  return <details className={styles.methods}><summary>{unavailable.length} additional {unavailable.length === 1 ? "sector unavailable" : "sectors unavailable"}</summary><p>These sectors were not searched.</p>{unavailable.map(product => <p key={product.uri}>Sector {product.sector} · {product.pipeline}: {product.reason}</p>)}</details>;
}
function Signal({ candidate: c, result, job, busy, onAction }: { candidate: DiscoveryCandidate; result: DiscoveryResult; job: DiscoveryJob; busy: boolean; onAction: (body: unknown) => Promise<boolean> }) {
  const saved = job.saved[`${result.tic}:${c.rank}`];
  const [notes, setNotes] = useState(saved?.notes ?? "");
  const [disposition, setDisposition] = useState<DiscoveryReview["disposition"]>(saved?.disposition ?? "unreviewed");
  const [savedMessage, setSavedMessage] = useState(false);
  const vet = c.vetting;
  const covariance = c.covariance_review;
  const screening = {
    status: c.matches.length ? "known" as const : covariance ? (covariance.alert ? "review" as const : "concern" as const) : vet?.status === "concern" ? "concern" as const : "review" as const,
    catalog_class: discoveryCatalogClass(c.matches, result.binary_catalog, c.period_days),
    followup_eligible: discoveryFollowupEligible(c, result.binary_catalog),
    flux_status: vet?.status ?? "not_evaluated",
    covariance_alert: covariance?.alert,
    covariance_score: covariance?.score,
    catalog_status: result.known.checks.length && result.known.checks.every(check => check.status === "checked") ? "checked" : "incomplete",
    reason: covariance ? (covariance.score == null ? "Covariance score unavailable; original flux checks retained" : covariance.alert ? "Frozen covariance review score passed" : "Frozen covariance review score did not pass") : vet?.checks?.find(check => check.status === "concern")?.description ?? vet?.reason ?? "Flux checks incomplete",
    review: saved,
  };
  const group = discoveryGroup(screening);
  const joint = result.followup?.joint?.signals.find(fit => fit.rank === c.rank);
  return <>
    <div className={styles.classification}><span className={styles.status} data-group={group}>{discoveryGroups[group].label}</span>{saved && saved.disposition !== "unreviewed" && <span>{discoveryDecision(screening)}</span>}<InvestigateButton jobId={job.id} tic={result.tic} rank={c.rank} disabled={busy} /><a href={`#checks-${result.tic}-${c.rank}`}>View checks</a><GroupHelp group={group} /></div>
    <p className={styles.finding}>{joint?.best && "Original search · "}{discoverySignalSummary(c)}</p>
    {joint && <CombinedObservations fit={joint} job={job} />}
    {joint?.figure ? <details className={styles.methods}><summary>Original search</summary>{c.figures?.filter(f => !f.file.includes("vetting")).map(figure => <Figure key={figure.file} figure={figure} id={job.id} />)}</details> : c.figures?.filter(f => !f.file.includes("vetting")).map(figure => <Figure key={figure.file} figure={figure} id={job.id} />)}
    {!!c.figures?.some(f => f.file.includes("vetting")) && <details className={styles.methods}><summary>LEO-Vetter diagnostic report</summary>{c.figures.filter(f => f.file.includes("vetting")).map(figure => <Figure key={figure.file} figure={figure} id={job.id} />)}</details>}
    <p className={styles.caption}>The folded plot aligns measurements by the detected period. A recurring dip should line up at zero.</p>
    <section id={`checks-${result.tic}-${c.rank}`} className={styles.checks}><h3>Evidence checks</h3><div><strong>Light-curve tests</strong><span>{vet?.status === "clear" ? "Passed" : vet?.status === "concern" ? "Concerns found" : "Incomplete"}</span></div>{vet?.reason && <p>{vet.reason}</p>}
      {covariance && <><div><strong>Covariance review</strong><span>{covariance.alert ? "Retained for review" : "Screened"}</span></div><p>Frozen review score {covariance.score == null ? "unavailable" : covariance.score.toFixed(3)}; threshold {covariance.threshold.toFixed(1)}. {covariance.score_meaning} The original light-curve checks remain above.</p></>}
      <div><strong>Prior reports</strong><span>{discoveryCatalogAssessment(c, result.known)}</span></div>
      {c.matches.filter(match => match.identity_confirmed === false).map(match => <p key={`${match.source}-${match.name}`}>{match.name}: {matchMeaning[match.match_confidence ?? ""] ?? match.reason ?? "Same period; transit times not compared."}</p>)}
      <div><strong>Which star is dimming?</strong><span>{c.source_attribution ? (c.source_attribution.localization ?? c.source_attribution.status).replaceAll("_", " ") : "Source checks outstanding"}</span></div>
      {c.source_attribution && <><p>{c.source_attribution.reason ?? c.source_attribution.interpretation}</p>{c.source_attribution.sectors?.map(sector => <p key={sector.sector}>Sector {sector.sector}: {sector.reason ?? sector.status.replaceAll("_", " ")}</p>)}</>}
      <div><strong>Other observations</strong><span>{discoveryFollowupAssessment(c, result.followup)}</span></div>
      {c.physical_fit && <><div><strong>Physical transit model</strong><span>{c.physical_fit.status === "fitted_for_review" ? "Fitted · review required" : "Incomplete"}</span></div><p>{c.physical_fit.reason ?? c.physical_fit.interpretation}</p></>}
      <div><strong>Planet validation</strong><span>{c.validation?.status === "computed_for_review" ? "Scenario probabilities calculated · review required" : "Not completed"}</span></div>
      {c.validation && <details><summary>Validation evidence and remaining requirements</summary><p>{c.validation.reason ?? c.validation.interpretation}</p>{c.validation.FPP_mean != null && <p>Conditional false-positive probability: {c.validation.FPP_mean.toPrecision(3)}{c.validation.FPP_std != null && ` ± ${c.validation.FPP_std.toPrecision(3)} across Monte Carlo repeats`}. This does not confirm a planet.</p>}{c.validation.requirements?.map(requirement => <p key={requirement}>{requirement}</p>)}</details>}
      {c.novelty && <><div><strong>Novelty review</strong><span>{c.novelty.status.replaceAll("_", " ")}</span></div><p>{c.novelty.interpretation}</p></>}
      {result.followup?.joint?.reason && <p>{result.followup.joint.reason} <Support id={job.id} /></p>}
      {result.followup?.reason && result.followup.status === "unavailable" && <p>{result.followup.reason} <Support id={job.id} /></p>}
      {!!result.followup?.errors?.length && <details className={styles.methods}><summary>{result.followup.errors.length} sector checks failed</summary>{result.followup.errors.map(error => <p key={error.sector}>Sector {error.sector}: {errorText(new Error(error.message))}</p>)}<Support id={job.id} /></details>}
      {!!result.followup?.sectors?.some(sector => sector.signals.some(signal => signal.rank === c.rank)) && <details><summary>Measurements at the predicted times</summary><p>These measurements use the original prediction. The combined fit is separate.</p>{result.followup.sectors.map(sector => { const signal = sector.signals.find(s => s.rank === c.rank); if (!signal) return null; const [depth, uncertainty] = signal.stats.depth; return <div key={sector.sector}><strong>Sector {sector.sector}</strong><span>{depth == null || uncertainty == null ? "Insufficient data" : `${(depth * 100).toFixed(3)} ± ${(uncertainty * 100).toFixed(3)}% dimming`} · {signal.stats.per_transit_count.filter(n => n > 0).length} covered predicted events</span></div>; })}{!!result.followup.unexamined_sectors?.length && <p>{result.followup.unexamined_sectors.length} more sectors remain unexamined.</p>}</details>}
      <details><summary>Individual light-curve tests</summary>{vet?.checks?.length ? vet.checks.map(check => <div key={check.test}><span>{check.description}{check.missing_metrics.length > 0 && <small>Missing: {check.missing_metrics.join(", ")}</small>}</span><span>{check.status === "clear" ? "Clear" : check.status === "concern" ? "Concern" : check.status === "needs_data" ? "More data needed" : "Not evaluated"}</span></div>) : <p>{vet?.reason ?? "This search predates LEO-Vetter integration."}</p>}<p>Exact metrics, thresholds and software versions are included in the evidence download.</p></details>
      <details><summary>Catalog checks</summary>{result.known.checks.map((check, index) => <div key={`${check.source}-${index}`}><a href={check.url} {...external}>{check.source} ↗</a><span>{check.status === "unavailable" ? "Unavailable · retry pending" : check.status === "stale" ? "Previous snapshot · retry pending" : check.provider === "NASA Exoplanet Archive" ? "Checked · NASA mirror" : check.status}</span></div>)}<p><a {...external} href={`https://ui.adsabs.harvard.edu/search/q=${encodeURIComponent(`"TIC ${result.tic}"`)}`}>Check the literature ↗</a></p></details>
    </section>
    <details className={styles.methods}><summary>Your assessment (optional)</summary><form className={styles.review} onSubmit={async e => { e.preventDefault(); setSavedMessage(await onAction({ action: "save", tic: result.tic, rank: c.rank, disposition, notes })); }}><label>Assessment<select value={disposition} onChange={e => { setDisposition(e.target.value as DiscoveryReview["disposition"]); setSavedMessage(false); }}><option value="unreviewed">Use automatic screening</option><option value="follow-up">Keep in shortlist</option><option value="known">Mark as reported</option><option value="rejected">Screen out</option></select></label><label>Notes<textarea rows={3} maxLength={4000} value={notes} onChange={e => { setNotes(e.target.value); setSavedMessage(false); }} /></label><div><button className="secondary-button" disabled={busy}><Bookmark size={14} /> Save assessment</button><span aria-live="polite">{savedMessage ? "Saved" : ""}</span></div></form></details>
  </>;
}

function CombinedObservations({ fit, job }: { fit: DiscoveryJointFit; job: DiscoveryJob }) {
  const status = { refined: "Period refined", ambiguous: "Several periods still fit", insufficient: "Insufficient evidence across sectors", uncertain: "Timing remains uncertain", unavailable: "Combined fit unavailable" }[fit.status];
  const best = fit.best;
  return <section className={styles.methods} aria-label="Combined observations">
    <h3>{status}</h3>
    {!!fit.sectors?.length && <p>Sector {fit.sectors.join(", ")}{best && ` · ${best.period_days.toFixed(7)} days`}</p>}
    {fit.reason && <p>{fit.reason}</p>}
    {fit.figure && <Figure figure={fit.figure} id={job.id} />}
    {fit.figure_error && <p className={styles.error}>{errorText(new Error(fit.figure_error))} <Support id={job.id} /></p>}
    {best && <details><summary>Timing measurements</summary>
      <p>Period: {best.period_days.toFixed(7)}{best.period_error_days != null && ` ± ${best.period_error_days.toPrecision(2)}`} days</p>
      <p>Mid-transit: {(best.epoch_btjd + 2457000).toFixed(6)}{best.epoch_error_days != null && ` ± ${best.epoch_error_days.toPrecision(2)}`} BJD TDB</p>
      <p>Formal uncertainties assume the selected period and model. They exclude correlated noise and period ambiguity.</p>
      {fit.status === "ambiguous" && <p>Other periods: {fit.alternatives?.filter(a => a.delta_chi2 <= 9).map(a => `${a.period_days.toFixed(7)} days`).join(", ")}</p>}
    </details>}
  </section>;
}
