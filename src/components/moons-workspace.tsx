"use client";

import Link from "next/link";
import { PrivateWorkspaceLock } from "./private-workspace-access";
import { useParams } from "next/navigation";
import { useEffect, useState, useSyncExternalStore } from "react";
import { ArrowLeft, ArrowRight, ArrowUpRight, Check, ChevronLeft, ChevronRight, Download, LoaderCircle, Pause, Play, Search } from "lucide-react";
import { initialMoonsContribution, moonsContributor, type MoonsCompleted } from "@/lib/moons-contributor";
import { moonBytes, moonNumber, moonStatus, type MoonDetail, type MoonsSummary, type MoonTarget, type MoonCurveResponse } from "@/lib/moons";
import styles from "./moons.module.css";
import { CurvePlot, TimingPlot } from "./moons-plots";
import { moonTimeline } from "@/lib/moons-plot-data";

function useData<T>(path: string | null, interval = 15000) {
  const [revision, setRevision] = useState(0);
  const [record, setRecord] = useState<{ path: string | null; data: T | null; error: string }>({ path: null, data: null, error: "" });
  useEffect(() => {
    if (!path) return;
    let closed = false, pending = false;
    const abort = new AbortController();
    async function load() {
      if (pending) return; pending = true;
      try {
        const response = await fetch(path!, { cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(20000)]) });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.error || "Could not refresh. Retry.");
        if (!closed) setRecord({ path, data: payload, error: "" });
      } catch (error) {
        if (!closed) setRecord(previous => ({ path, data: previous.path === path ? previous.data : null, error: error instanceof Error ? error.message : "Connection unavailable." }));
      } finally { pending = false; }
    }
    void load(); const timer = setInterval(() => void load(), interval);
    return () => { closed = true; abort.abort(); clearInterval(timer); };
  }, [path, revision, interval]);
  return { data: record.path === path ? record.data : null, error: record.path === path ? record.error : "", refresh: () => setRevision(value => value + 1) };
}

function useRecoveredCurves(run: string | null, cycle?: number) {
  const [attempt, setAttempt] = useState(0);
  const [record, setRecord] = useState<{ run: string; data?: MoonCurveResponse; error?: string }>();
  const requestKey = run ? `${run}${cycle === undefined ? "" : `?cycle=${cycle}`}` : null;
  useEffect(() => {
    if (!run || !requestKey) return;
    const abort = new AbortController(); let timer: ReturnType<typeof setTimeout>;
    const deadline = Date.now() + 180_000;
    async function load() {
      try {
        const response = await fetch(`/api/moons/runs/${run}/curves${cycle === undefined ? "" : `?cycle=${cycle}`}`, { cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(20_000)]) });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || "Could not load TESS data.");
        if (abort.signal.aborted) return;
        if (data.state === "preparing" && Date.now() > deadline) throw new Error("TESS data is taking longer to load. Retry shortly.");
        setRecord({ run: requestKey!, data });
        if (data.state === "preparing") timer = setTimeout(load, 2000);
      } catch (error) {
        if (!abort.signal.aborted) setRecord({ run: requestKey!, error: error instanceof Error ? error.message : "Could not load TESS data." });
      }
    }
    void load();
    return () => { abort.abort(); clearTimeout(timer); };
  }, [run, cycle, requestKey, attempt]);
  return { ...(record?.run === requestKey ? record : {}), retry: () => { setRecord(undefined); setAttempt(value => value + 1); } };
}

const subscribeContribution = (listener: () => void) => moonsContributor().subscribe(listener);
const contributionSnapshot = () => moonsContributor().snapshot();
const serverContributionSnapshot = () => initialMoonsContribution;

export function MoonsActivity() {
  const state = useSyncExternalStore(subscribeContribution, contributionSnapshot, serverContributionSnapshot);
  return state.wanted ? <span className={styles.navActivity} aria-label="Contribution running"> · running</span> : null;
}

function Contribution({ userId, onSignIn }: { userId?: string; onSignIn: () => void }) {
  const state = useSyncExternalStore(subscribeContribution, contributionSnapshot, serverContributionSnapshot);
  const [mode, setMode] = useState<"browser" | "helper">("browser");
  const [ready, setReady] = useState(false);
  const [showCompleted, setShowCompleted] = useState(false);
  useEffect(() => { let mounted = true; void moonsContributor().status().finally(() => { if (mounted) setReady(true); }); return () => { mounted = false; }; }, []);
  const devices = useData<{ enabled: boolean; devices: { id: string; name: string; port: number; last_seen_at: string; moons: { submitted: number; active: boolean; tasks: number; recent: MoonsCompleted[] } | null }[] }>(mode === "helper" && userId ? "/api/moons/computers" : null);
  const helperTotal = devices.data?.devices.reduce((total, device) => total + (device.moons?.submitted ?? 0), 0);
  const helperActive = devices.data?.devices.filter(device => device.moons?.active).length ?? 0;
  const recent = mode === "browser" ? state.recent : (devices.data?.devices.flatMap(device => device.moons?.recent ?? []) ?? []).sort((a, b) => b.completed_at - a.completed_at).slice(0, 10);
  const active = state.wanted || state.phase === "pausing";
  async function choose(value: "browser" | "helper") { if (value === "helper" && state.wanted) await moonsContributor().pause(); setMode(value); }
  return <><section className={styles.contribute} aria-labelledby="moons-contribute-heading">
    <div className={styles.contributeMain}>
      <h2 id="moons-contribute-heading">Contribute</h2>
      <div className={styles.mode} role="group" aria-label="Where to contribute">
        <button aria-pressed={mode === "browser"} onClick={() => void choose("browser")}>This browser</button>
        <button aria-pressed={mode === "helper"} onClick={() => void choose("helper")}>Local helper <span>Faster orbital fits</span></button>
      </div>
      {mode === "browser" ? <>
        <div className={styles.actions}>
          {active ? <button className="primary-button" disabled={state.phase === "pausing"} onClick={() => void moonsContributor().pause()}><Pause size={15} />{state.phase === "pausing" ? "Pausing…" : "Pause contribution"}</button>
            : state.phase === "update-required" ? <button className="primary-button" onClick={() => window.location.reload()}>Reload tools <ArrowRight size={15} /></button>
            : <button className="primary-button" disabled={!ready} onClick={() => void moonsContributor().start(state.phase === "another-tab")}><Play size={15} />{state.phase === "another-tab" ? "Move contribution here" : state.phase === "error" ? "Retry contribution" : state.message.startsWith("Paused") ? "Resume contribution" : "Start contributing"}</button>}
          <span>{moonBytes(state.capacity.memory_bytes)} RAM · 1 CPU</span>
        </div>
        <details className={styles.resources}><summary>Resource settings</summary><div>
          <label>Memory allowance<select disabled={active} value={state.capacity.memory_bytes} onChange={event => moonsContributor().configure({ ...state.capacity, memory_bytes: Number(event.target.value) })}>
            <option value={512 * 1024 ** 2}>512 MiB</option><option value={1024 ** 3}>1 GiB</option><option value={2 * 1024 ** 3}>2 GiB</option>
          </select></label>
          <label className={styles.checkbox}><input type="checkbox" checked={state.capacity.joint_fits} disabled={active} onChange={event => moonsContributor().configure({ ...state.capacity, joint_fits: event.target.checked })} />Include orbital fits (slower)</label>
          <p>{moonBytes(state.capacity.input_bytes)} input limit per task.</p>
        </div></details>
      </> : <div className={styles.helper}>
        <p>Runs after this tab closes. Open <strong>Exomoons</strong> in the helper.</p>
        <div className={styles.actions}><a className="primary-button" href="/api/local/download" download><Download size={15} />Download local helper</a>
          {userId ? <Link className="text-button" href="/settings#local-computers">Connect a computer <ArrowUpRight size={14} /></Link> : <button className="text-button" onClick={onSignIn}>Sign in to connect a computer</button>}</div>
        <p className={styles.small}>Requires Python 3.11 on macOS or Linux. Extract the ZIP and run the launcher.</p>
        {devices.data?.devices.map(device => <div className={styles.device} key={device.id}><span>{device.name}<small>{device.moons ? `${device.moons.submitted} accepted · ${device.moons.active ? `${device.moons.tasks} active tasks` : "Not contributing now"}` : "Status unavailable"}</small></span>{device.port >= 1024 && device.port <= 65535 && <a href={`http://127.0.0.1:${device.port}/#moons`} target="_blank" rel="noreferrer">Open on this computer <ArrowUpRight size={13} /></a>}</div>)}
        {devices.error && <p role="alert">{devices.error}</p>}
      </div>}
    </div>
    <div className={styles.contributionStatus}>
      <span className={styles.eyebrow}>{mode === "helper" ? "CONNECTED COMPUTERS" : "THIS BROWSER"}</span><button className={styles.total} aria-label="View completed tasks" aria-expanded={showCompleted} aria-controls="moons-completed" onClick={() => setShowCompleted(value => !value)}>{mode === "helper" ? helperTotal?.toLocaleString() ?? "—" : state.submitted.toLocaleString()}</button><span>completed tasks</span>
      <div className={styles.liveStatus} role={state.phase === "error" ? "alert" : "status"}>
        {active && mode === "browser" && <LoaderCircle size={15} className={state.phase === "working" || state.phase === "loading" ? "spin" : undefined} />}
        <span>{mode === "helper" ? !userId ? "Sign in to see your computers." : devices.error ? "Computer status unavailable." : !devices.data ? "Checking your computers…" : helperActive ? `${helperActive} ${helperActive === 1 ? "computer is" : "computers are"} contributing.` : "Start Exomoons in the helper." : state.message}</span>
      </div>
      {state.target && mode === "browser" && <Link href={`/moons/${state.targetId}`} className={styles.currentTarget}>{state.target}</Link>}
      {active && mode === "browser" && ["loading", "downloading", "working", "publishing", "pausing"].includes(state.phase) && <>
        <progress aria-label={state.message} max={100} value={state.progress ?? undefined} />
        {state.download ? <small>{moonBytes(state.download.received)} / {moonBytes(state.download.total)} · {Math.floor(state.progress ?? 0)}%</small>
          : state.count && <small>{state.count.completed.toLocaleString()} / {state.count.total.toLocaleString()} {state.count.unit} · {Math.floor(state.progress ?? 0)}%</small>}
      </>}
      <button className={`text-button ${styles.completedToggle}`} aria-expanded={showCompleted} aria-controls="moons-completed" onClick={() => setShowCompleted(value => !value)}>{showCompleted ? "Hide completed tasks" : "View completed tasks"}</button>
    </div>
  </section>
    {showCompleted && <section id="moons-completed" className={styles.completed} aria-label="Completed tasks">
      <h3>Recent completed tasks</h3>
      {recent.length ? <ul>{recent.map(item => <li key={item.id}><Link href={item.stage.includes("control") ? `/moons/${item.target}#sensitivity` : `/moons/${item.target}/runs/${item.id}#light-curves`}><strong>{item.name}</strong><span>{completionLabel(item)} · View results <ArrowUpRight size={13} /></span></Link><time dateTime={new Date(item.completed_at * 1000).toISOString()}>{new Date(item.completed_at * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}</time></li>)}</ul> : <p>{mode === "helper" && !userId ? "Sign in to see completed tasks." : "No completed tasks yet."}</p>}
    </section>}
  </>;
}

function completionLabel(item: MoonsCompleted) {
  if (item.stage === "measure") return ["not-measurable", "no-observed-transits"].includes(item.outcome ?? "") ? "No usable transits" : `Transit measurements${item.sector !== null ? ` · sector ${item.sector}` : ""}`;
  return ({ joint: "Orbital fit", independent: "Independent check", "control-measure": "Control measurements", "control-joint": "Sensitivity test" } as Record<string, string>)[item.stage] ?? item.stage;
}

const exomoonCopy = (text?: string) => text?.replace(/\bmoon(s)?\b/gi, (_word, plural) => `exomoon${plural ? "s" : ""}`);

function ErrorNote({ error, retry }: { error: string; retry: () => void }) {
  return error ? <div className={styles.error} role="alert"><span>{error}</span><button className="text-button" onClick={retry}>Retry</button></div> : null;
}

function CompletedRuns({ search }: { search: string }) {
  const [offset, setOffset] = useState(0);
  const page = useData<{ total: number; runs: MoonsCompleted[] }>(`/api/moons/runs?${new URLSearchParams({ search, offset: String(offset), limit: "30" })}`);
  return <>
    <ErrorNote error={page.error} retry={page.refresh} />
    {page.data?.runs.length ? <div className={styles.completed}><ul>{page.data.runs.map(run => <li key={run.id}><Link href={`/moons/${run.target}/runs/${run.id}#light-curves`}><strong>{run.name}</strong><span>{completionLabel(run)}</span></Link><Link className={styles.resultLink} href={`/moons/${run.target}/runs/${run.id}#light-curves`}>View results <ArrowRight size={15} /></Link></li>)}</ul></div>
      : <p className={styles.empty}>{page.data ? search ? "No matching runs." : "No completed runs yet." : "Loading results…"}</p>}
    {page.data && page.data.total > 30 && <div className={styles.pagination}><span>{offset + 1}–{Math.min(offset + 30, page.data.total)} of {page.data.total.toLocaleString()}</span><div><button disabled={offset === 0} onClick={() => setOffset(value => Math.max(0, value - 30))}>Previous</button><button disabled={offset + 30 >= page.data.total} onClick={() => setOffset(value => value + 30)}>Next</button></div></div>}
  </>;
}

function Catalogue() {
  const [search, setSearch] = useState(""); const [query, setQuery] = useState("");
  const [view, setView] = useState("planets"); const [offset, setOffset] = useState(0);
  useEffect(() => { const timer = setTimeout(() => { setQuery(search); setOffset(0); }, 250); return () => clearTimeout(timer); }, [search]);
  const page = useData<{ total: number; targets: MoonTarget[] }>(`/api/moons/targets?${new URLSearchParams({ search: query, offset: String(offset), limit: "30" })}`);
  return <section aria-labelledby="exomoon-catalogue-heading" className={styles.catalogue}>
    <div className={styles.mode} role="group" aria-label="Browse survey"><button id="exomoon-catalogue-heading" aria-pressed={view === "planets"} onClick={() => setView("planets")}>Planets</button><button aria-pressed={view === "runs"} onClick={() => setView("runs")}>Completed runs</button></div>
    <div className={styles.toolbar}>
      <label className={styles.search}><Search size={16} /><span className={styles.srOnly}>Search planets by name</span><input type="search" placeholder="Search planets" value={search} onChange={event => setSearch(event.target.value)} /></label>

    </div>
    {view === "runs" ? <CompletedRuns key={query} search={query} /> : <>
    <ErrorNote error={page.error} retry={page.refresh} />
    {page.data?.targets.length ? <div className={styles.tableScroll}><table className={`${styles.table} ${styles.catalogueTable}`}><thead><tr><th>Planet</th><th>Orbital period</th><th>TESS coverage</th><th>Search status</th><th><span className={styles.srOnly}>Inspect</span></th></tr></thead><tbody>
      {page.data.targets.map(target => <tr key={target.id}><td><Link href={`/moons/${target.id}`}><strong>{target.name}</strong></Link><small>{target.tic ? `TIC ${target.tic}` : target.host}</small></td><td data-label="Orbit">{moonNumber(target.parameters.pl_orbper, 3)} days</td>
        <td data-label="TESS">{target.coverage.state === "pending" ? "Unchecked" : `${target.coverage.sectors ?? 0} ${target.coverage.sectors === 1 ? "sector" : "sectors"}`}<small>{target.assessment.measured_sectors ? `${target.assessment.measured_sectors} measured` : target.coverage.state === "no-public-light-curves" ? "No public light curves" : ""}</small></td>
        <td><span className={styles.status} data-signal={(target.assessment.score ?? 0) >= 10}>{moonStatus(target.assessment.state)}</span></td><td><Link className={styles.inspect} href={`/moons/${target.id}`} aria-label={`Inspect ${target.name}`}><ArrowRight size={17} /></Link></td></tr>)}
    </tbody></table></div> : <div className={styles.empty}>{page.data ? page.data.total === 0 && query ? "No matching planets." : "Preparing catalogue…" : !page.error ? <><LoaderCircle size={18} className="spin" />Loading planets…</> : "Catalogue unavailable."}</div>}
    {page.data && page.data.total > 30 && <div className={styles.pagination}><span>{offset + 1}–{Math.min(offset + 30, page.data.total)} of {page.data.total.toLocaleString()}</span><div><button aria-label="Previous planets" disabled={offset === 0} onClick={() => setOffset(value => Math.max(0, value - 30))}><ChevronLeft size={16} />Previous</button><button disabled={offset + 30 >= page.data.total} onClick={() => setOffset(value => value + 30)}>Next<ChevronRight size={16} /></button></div></div>}
    </>}
  </section>;
}

function TargetDetail({ id, run }: { id: string; run?: string }) {
  const detail = useData<MoonDetail>(`/api/moons/targets/${id}`);
  const [eventIndex, setEventIndex] = useState(0); const [eventLimit, setEventLimit] = useState(20);
  const [transitKey, setTransitKey] = useState("");
  const [requesting, setRequesting] = useState(false); const [requestMessage, setRequestMessage] = useState("");
  const target = detail.data?.target;
  const selected = run ? detail.data?.results.find(item => item.id === run) : undefined;
  const joint = run ? selected?.stage === "measure" ? undefined : selected : (detail.data?.results.find(item => item.id === target?.assessment.current_result_task) ?? detail.data?.results.find(item => item.stage === "joint"));
  const displayed = run ? selected : (joint ?? detail.data?.results.find(item => item.stage === "measure"));
  const fit = joint?.result.fit;
  const indicators = displayed?.result.indicators;
  const sectorPlanet = displayed?.result.measurement?.planet;
  const timeline = moonTimeline(detail.data?.results ?? [], Number(target?.parameters.pl_orbper));
  const transit = timeline.events.find(event => event.transit_key === transitKey) ?? timeline.events.find(event => event.run === run) ?? timeline.events[0];
  const transitIndex = transit ? timeline.events.indexOf(transit) : -1;
  const jointCurve = transit ? joint?.result.review_curves?.events.find(curve => curve.sector === transit.sector &&
    Math.abs(curve.center_btjd - transit.time_btjd!) < Number(target?.parameters.pl_orbper) / 4) : undefined;
  const viewed = jointCurve ? joint : transit ? detail.data?.results.find(item => item.id === transit.run) : displayed;
  const timingEvents = timeline.events.length ? timeline.events : indicators?.events ?? (displayed?.result.measurement?.events ?? []).map(event => ({ ...event,
    timing_residual_seconds: sectorPlanet && event.midpoint_btjd !== undefined ? (event.midpoint_btjd - sectorPlanet.epoch - event.cycle * sectorPlanet.period) * 86400 : undefined }));
  const measuredEvents = (selected ? [selected] : detail.data?.results.filter(item => item.stage === "measure"))?.flatMap(item => item.result.measurement?.events ?? []) ?? [];
  const events = timeline.events.length ? timeline.events : measuredEvents.length ? measuredEvents : timingEvents;
  const shadows = ((selected ? [selected] : detail.data?.results.filter(item => item.stage === "measure"))?.flatMap(item => item.result.shadows?.peaks ?? []) ?? []).sort((a, b) => b.formal_snr - a.formal_snr).slice(0, 8);
  const savedReview = viewed?.result.review_curves;
  const savedCurve = jointCurve ?? (transit ? savedReview?.events.find(curve => curve.cycle === transit.cycle && curve.sector === transit.sector) : savedReview?.events[Math.min(eventIndex, savedReview.events.length - 1)]);
  const recovered = useRecoveredCurves(viewed && !savedCurve ? viewed.id : null, transit?.cycle);
  const review = savedCurve ? savedReview : recovered.data?.review_curves;
  const curves = review?.events ?? [];
  const curve = savedCurve ?? (transit ? curves.find(curve => curve.cycle === transit.cycle && curve.sector === transit.sector) : curves[Math.min(eventIndex, curves.length - 1)]);
  const displayedId = displayed?.id;
  useEffect(() => {
    if (!run || !displayedId) return;
    const frame = requestAnimationFrame(() => document.getElementById("light-curves")?.scrollIntoView({ block: "start" }));
    return () => cancelAnimationFrame(frame);
  }, [run, displayedId]);
  function openTransit(key: string) {
    setTransitKey(key);
    document.getElementById("light-curves")?.scrollIntoView({ block: "start", behavior: "instant" });
  }
  async function prioritize() {
    setRequesting(true); setRequestMessage("");
    try {
      const response = await fetch(`/api/moons/targets/${id}/prioritize`, { method: "POST" });
      const value = await response.json(); if (!response.ok) throw new Error(value.error);
      setRequestMessage("Coverage check queued."); detail.refresh();
    } catch (error) { setRequestMessage(error instanceof Error ? error.message : "Could not request this check."); }
    finally { setRequesting(false); }
  }
  function download() {
    const url = URL.createObjectURL(new Blob([JSON.stringify({ ...detail.data, timing_view: timeline, ...(recovered.data ? { recovered_display: { run: viewed?.id, ...recovered.data } } : {}) }, null, 2)], { type: "application/json" }));
    const anchor = document.createElement("a"); anchor.href = url; anchor.download = `exomoons-${target!.name.replace(/[^a-z0-9-]/gi, "-")}.json`; anchor.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return <section className={styles.detail}>
    <Link href="/moons" className={styles.back}><ArrowLeft size={15} />Exomoons</Link>
    <ErrorNote error={detail.error} retry={detail.refresh} />
    {!target ? <div className={styles.empty}>{detail.error ? "This planet is temporarily unavailable." : <><LoaderCircle className="spin" size={18} />Loading results…</>}</div> : <>
      <div className={styles.sectionHead}><div><span className={styles.eyebrow}>{target.tic ? `TIC ${target.tic}` : target.host}</span><h2 className={styles.planetName}>{target.name}</h2><p>{moonNumber(target.parameters.pl_orbper, 5)} day orbit · {target.coverage.products?.length ?? 0} public TESS sectors</p></div><button className="secondary-button" onClick={download}><Download size={15} />Export evidence</button></div>
      {run && !selected && <p role="alert">Run unavailable.</p>}
      {selected && <p className={styles.small}>{selected.stage === "measure" ? "Transit measurements" : selected.stage === "independent" ? "Independent orbital fit" : "Orbital fit"} · Run {selected.id.slice(0, 8)}</p>}
      {!run && <><div className={styles.verdict}><span className={styles.status} data-signal={(target.assessment.score ?? 0) >= 10}>{moonStatus(target.assessment.state)}</span><p>{exomoonCopy(target.assessment.reason) || "Awaiting measurements."}</p><small>Exomoon hypotheses require follow-up.</small></div>
      <div className={styles.pipeline} aria-label="Search progress">{[["Coverage", target.coverage.state === "available"], ["Transit measurements", (target.assessment.available_sectors ?? 0) > 0 && target.assessment.measured_sectors === target.assessment.available_sectors], ["Orbital search", !!fit], ["Independent check", detail.data?.results.some(item => item.stage === "independent")], ["Calibration", (target.assessment.controls_planned ?? 0) > 0 && target.assessment.controls_completed === target.assessment.controls_planned]].map(([label, done]) => <span key={String(label)} data-done={!!done}>{done ? <Check size={14} /> : <i />}{label}</span>)}</div>
      <div className={styles.actions}><button className="secondary-button" disabled={requesting} onClick={() => void prioritize()}>{requesting ? <LoaderCircle size={14} className="spin" /> : <Search size={14} />}Check latest coverage</button><span>{target.assessment.measured_sectors ?? 0} / {target.assessment.available_sectors ?? target.coverage.products?.length ?? 0} sectors measured</span></div>
      {requestMessage && <p className={styles.small} role="status">{requestMessage}</p>}</>}
      {fit && <section id="orbit" className={styles.evidenceSection}><div className={styles.sectionHead}><div><h3>Orbital fit</h3><p>{exomoonCopy(fit.reason || fit.interpretation)}</p></div></div><div className={styles.metrics}>
        <div><span>Configurations evaluated</span><strong>{moonNumber(fit.evaluations, 0)}</strong><small>of {moonNumber(fit.budget, 0)} in this search</small></div>
        <div><span>Fit improvement, ΔBIC</span><strong>{moonNumber(fit.delta_bic, 1)}</strong><small>Uncalibrated statistic</small></div>
        <div><span>Reserved transits</span><strong>{fit.held_out?.state === "evaluated" ? (fit.held_out.delta_chi2 ?? 0) > 0 ? "Improved" : "Not improved" : "Too few events"}</strong><small>{moonNumber(fit.held_out_cycles?.length, 0)} events reserved from orbital fitting</small></div>
        <div><span>Independent search ΔBIC</span><strong>{moonNumber(target.assessment.independent_score, 1)}</strong><small>{target.assessment.independent_score === undefined || target.assessment.independent_score === null ? "Prediction check pending or not passed" : "Prediction check passed; aliases may remain"}</small></div>
      </div><p className={styles.small}>{fit.convergence?.converged ? "Optimiser converged; other orbital aliases may remain." : "Search incomplete; exomoons remain possible."}</p></section>}
      {displayed && <section id="light-curves" className={styles.evidenceSection}>
        <div className={styles.sectionHead}><div><h3>Light curves</h3><p>{transit ? `${timeline.events.length} transits · ${timeline.sectors} sectors` : "Observed flux and fitted models."}</p></div>
          {transit ? <div className={styles.transitNavigation}>
            <button className="secondary-button" aria-label="Previous transit" disabled={transitIndex <= 0} onClick={() => setTransitKey(timeline.events[transitIndex - 1].transit_key!)}><ChevronLeft size={16} /></button>
            <label className={styles.filter}>Transit<select aria-label="Transit" value={transit.transit_key} onChange={event => setTransitKey(event.target.value)}>{timeline.events.map((item, index) => <option key={item.transit_key} value={item.transit_key}>{index + 1} of {timeline.events.length} · Sector {item.sector} · BTJD {moonNumber(item.time_btjd, 3)}{item.state === "flagged" ? " · flagged" : ""}</option>)}</select></label>
            <button className="secondary-button" aria-label="Next transit" disabled={transitIndex >= timeline.events.length - 1} onClick={() => setTransitKey(timeline.events[transitIndex + 1].transit_key!)}><ChevronRight size={16} /></button>
          </div> : curves.length > 0 && <label className={styles.filter}>Transit<select aria-label="Transit" value={Math.min(eventIndex, curves.length - 1)} onChange={event => setEventIndex(Number(event.target.value))}>{curves.map((item, index) => <option key={`${item.sector}-${item.cycle}`} value={index}>Sector {item.sector} · orbit {item.cycle}{item.held_out ? " · reserved" : ""}</option>)}</select></label>}
        </div>
        {curve ? <><CurvePlot curve={curve} />{curve.has_fit === false && <p className={styles.small}>{curve.reason}</p>}{(curve.flags ?? transit?.flags)?.length ? <p className={styles.small}>Flagged: {(curve.flags ?? transit?.flags)!.join(" ")}</p> : null}<p className={styles.small}>{review?.scope}</p></>
          : recovered.error ? <ErrorNote error={recovered.error} retry={recovered.retry} /> : recovered.data?.state === "ready" ? <p>{review?.scope}</p> : <div className={styles.curveLoading}><p role="status"><LoaderCircle className="spin" size={16} /> Loading TESS light curve…</p></div>}
      </section>}
      <section id="transits" className={styles.evidenceSection}><h3>Transit timing</h3><p className={styles.small}>{timeline.events.length ? "Midpoint offsets across all sectors. Select a point to open its light curve." : "Midpoint offsets from the orbital prediction."}</p>
        {events.length ? <><TimingPlot events={timingEvents.length ? timingEvents : events} selection={transit?.transit_key} onSelect={openTransit} reference={timeline.events.length ? "shared linear ephemeris" : !indicators && sectorPlanet ? "sector planet ephemeris" : "best linear ephemeris"} />{timeline.ephemeris && <p className={styles.small}>{timeline.ephemeris.fitted_transits} unflagged midpoints · fitted period {moonNumber(timeline.ephemeris.period_days, 8)} days. Timing variations alone do not establish an exomoon.</p>}{!timeline.events.length && indicators && <p className={styles.small}>{indicators.usable_event_count} transits compared · {indicators.excluded_event_count} flagged or duplicate measurements excluded.</p>}<div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Orbit / sector</th><th>Midpoint, BTJD</th><th>Timing uncertainty</th><th>Duration</th><th>Depth</th><th>Quality</th></tr></thead><tbody>{events.slice(0, eventLimit).map((event, index) => <tr key={`${event.sector}-${event.cycle}-${index}`}><td>{event.transit_key ? <button className="text-button" onClick={() => openTransit(event.transit_key!)} aria-label={`Open transit at BTJD ${event.time_btjd}`}>{event.cycle} / {event.sector}</button> : `${event.cycle} / ${event.sector}`}</td><td>{moonNumber(event.midpoint_btjd, 7)}</td><td>± {moonNumber(event.midpoint_error_seconds, 2)} s</td><td>{moonNumber(event.duration_hours, 3)} h<small>± {moonNumber(event.duration_error_hours, 4)} h</small></td><td>{moonNumber(event.depth_ppm, 0)} ppm<small>± {moonNumber(event.depth_error_ppm, 0)} ppm</small></td><td><span>{event.state === "measured" ? "Measured" : "Needs review"}</span>{event.flags?.length ? <small>{event.flags.join(" ")}</small> : event.reason ? <small>{event.reason}</small> : null}</td></tr>)}</tbody></table></div>{events.length > eventLimit && <button className="text-button" onClick={() => setEventLimit(value => value + 50)}>Show more transits ({events.length - eventLimit} remaining)</button>}</> : <div className={styles.empty}>No transit measurements yet.</div>}
      </section>
      {(indicators || shadows.length > 0) && <section className={styles.evidenceSection}><h3>Run signal checks</h3><p className={styles.small}>Scores are uncalibrated. Sampled periods may alias faster exomoon orbits.</p>
        {indicators && <div className={styles.checks}>{([['Timing changes', indicators.timing], ['Duration changes', indicators.duration], ['Apparent planet size', indicators.radius]] as const).map(([name, scan]) => <div key={name}><strong>{name}</strong><p>{scan?.state === 'screened' ? `${scan.frequencies_tested} trial frequencies${scan.frequency_grid_capped ? ' (grid capped)' : ''}; strongest period ${moonNumber(scan.peaks?.[0]?.period_in_planet_orbits, 2)} planet orbits.` : 'More transits needed.'}</p><span>Δχ² {moonNumber(scan?.peaks?.[0]?.delta_chi2, 1)}</span></div>)}</div>}
        {shadows.length > 0 && <details className={styles.provenance}><summary>Extra dips</summary><p>Activity, other planets and processing can produce dips. S/N is not corrected for multiple trials.</p><div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Orbit / sector</th><th>Offset from transit</th><th>Depth</th><th>Duration</th><th>Formal S/N</th></tr></thead><tbody>{shadows.map((shadow, index) => <tr key={index}><td>{shadow.cycle} / {shadow.sector}</td><td>{moonNumber(shadow.offset_hours, 2)} h</td><td>{moonNumber(shadow.depth_ppm, 0)} ppm</td><td>{moonNumber(shadow.duration_hours, 2)} h</td><td>{moonNumber(shadow.formal_snr, 1)}</td></tr>)}</tbody></table></div></details>}
      </section>}
      {fit?.alternatives?.length ? <section className={styles.evidenceSection}><h3>Other explanations</h3><p className={styles.small}>These alternative models are not exhaustive.</p><div className={styles.checks}>{fit.alternatives.map(alternative => <div key={alternative.model}><strong>{alternative.model}</strong><p>{exomoonCopy(alternative.scope)}</p><span>χ² {moonNumber(alternative.chi2, 1)}</span></div>)}{joint?.result.indicators?.alternative_timing_checks?.map(check => <div key={check.model}><strong>{check.model}</strong><p>{exomoonCopy(check.interpretation)}</p><span>Timing Δχ² {moonNumber(check.delta_chi2, 1)}</span></div>)}</div></section> : null}
      {(!run || run === target.assessment.current_result_task) && <section id="sensitivity" className={styles.evidenceSection}><h3>Sensitivity</h3><p className={styles.small}>Injected exomoons test recovery; noise controls test false signals.</p>
        {target.assessment.calibration ? <><div className={styles.calibrationSummary}><strong>{target.assessment.controls_completed ?? 0} / {target.assessment.controls_planned ?? 0} controls completed</strong><span>{target.assessment.calibration.null.trials} null trials</span></div>
          {target.assessment.calibration.null.empirical_tail_probability !== undefined && <p className={styles.small}>Empirical per-target tail probability: {moonNumber(target.assessment.calibration.null.empirical_tail_probability * 100, 1)}%. Limited by {target.assessment.calibration.null.trials} trials; not an exomoon probability or survey-wide false discovery rate.</p>}
          {target.assessment.calibration.sensitivity.length ? <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Injected exomoon radius</th><th>Recovered / tested</th><th>Recovery interval, 95%</th></tr></thead><tbody>{target.assessment.calibration.sensitivity.map(cell => <tr key={cell.id}><td>{moonNumber(Number(cell.parameters.radius_relative_to_planet) * 100, 1)}% of the planet’s radius<small>Fixed orbit and mass; parameters in export</small></td><td>{cell.recovered} / {cell.trials}</td><td>{moonNumber(cell.binomial_interval_95[0] * 100, 1)}–{moonNumber(cell.binomial_interval_95[1] * 100, 1)}%</td></tr>)}</tbody></table></div> : <p className={styles.small}>Injection recovery pending.</p>}<p className={styles.small}>Sensitivity applies only to the tested parameters.</p></> : <div className={styles.empty}>Not calibrated. No exomoon exclusion can be inferred.</div>}
      </section>
      }<details className={styles.provenance}><summary>Sources and assumptions</summary><p>BTJD = BJD (TDB) − 2,457,000.</p><p>Plots: <a href="https://docs.bokeh.org/en/3.4.1/docs/user_guide/advanced/bokehjs.html" target="_blank" rel="noreferrer">Bokeh</a>, used by <a href="https://ascl.net/1812.013" target="_blank" rel="noreferrer">Lightkurve</a>.</p>
        <p>Catalogue: {target.catalogue?.provider ?? "NASA Exoplanet Archive"}. Checksums, versions and fitted parameters are in the export.</p>
        <p>Fits use pipeline-corrected flux and quality-filtered cadences. Dilution, pixel localisation and alternative pipelines need independent checks.</p>
        {fit?.assumptions?.map(value => <p key={value}>{value}</p>)}{joint && <p>Scientific source <code>{joint.result.science}</code></p>}
        <div className={styles.sourceList}>{target.coverage.products?.map(product => <a key={product.sequence_number} href={`https://mast.stsci.edu/api/v0.1/Download/file?uri=${encodeURIComponent(product.dataURL)}`} target="_blank" rel="noreferrer">Sector {product.sequence_number} · {product.provenance_name} · {product.t_exptime}s <ArrowUpRight size={12} /></a>)}</div>
      </details>
    </>}
  </section>;
}

export function MoonsWorkspace({ userId, onSignIn }: { userId?: string; onSignIn: () => void }) {
  const { target, run } = useParams<{ target?: string; run?: string }>();
  const survey = useData<MoonsSummary>("/api/moons/summary");
  return <div className={`product-page page-enter ${styles.page}`}>
    <header className={styles.pageHead}><div><h1>Exomoons</h1><p>Search TESS transits for exomoons.</p></div><PrivateWorkspaceLock /></header>
    <Contribution userId={userId} onSignIn={onSignIn} />
    <ErrorNote error={survey.error} retry={survey.refresh} />
    <div className={styles.surveyStats} aria-label="Live survey totals"><div><strong>{survey.data ? survey.data.targets.toLocaleString() : "—"}</strong><span>transiting planets</span></div><div><strong>{survey.data ? survey.data.completed_contributions.toLocaleString() : "—"}</strong><span>completed tasks</span></div><div><strong>{survey.data ? survey.data.contributors_online.toLocaleString() : "—"}</strong><span>computers active</span></div><div><strong>{survey.data ? moonBytes(survey.data.storage.stored_bytes + survey.data.storage.reserved_bytes) : "—"}</strong><span>cache · {survey.data ? moonBytes(survey.data.storage.limit_bytes) : "bounded"} limit</span></div></div>
    {target ? <TargetDetail key={`${target}:${run ?? "latest"}`} id={target} run={run} /> : <Catalogue />}

  </div>;
}
