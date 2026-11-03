"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import Image from "next/image";
import Link from "next/link";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { ArrowLeft, ArrowRight, Check, Download, LoaderCircle, Pause, Play, RefreshCw, X, HelpCircle, LockKeyhole } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { asteroidObjectHref, asteroidRunHref, BLINK_SPEEDS, type AsteroidCatalog, type AsteroidRunView, type AsteroidDecision, type AsteroidJob, type AsteroidTrack, type AsteroidReview, type AsteroidFinding, type AsteroidMark, type AsteroidPreliminary, type AsteroidTarget } from "@/lib/asteroids";
import { AsteroidPixels, type PixelState, type FieldPreview } from "@/lib/asteroid-pixels";
import { AsteroidFieldPreview, FieldFrameCanvas, frameHistogram } from "./asteroid-field-preview";
import { FitsContrast, FitsDisplayToolbar } from "./fits-frame-viewer";
import { DEFAULT_FITS_DISPLAY, displayLimits, type FitsDisplaySettings } from "@/lib/fits-display";
import { AsteroidObjects, AsteroidObjectPage } from "./asteroid-objects";
import { AsteroidReports } from "./asteroid-reports";
import { AsteroidZtf } from "./asteroid-ztf";
import { AsteroidHistory } from "./asteroid-history";
import { AsteroidOrbits, type LocalOrbit } from "@/lib/asteroid-orbits";
import { PrivateWorkspacePrompt, usePrivateWorkspaceAccess } from "./private-workspace-access";
import styles from "./asteroids.module.css";
import { AsteroidProgress } from "./asteroid-progress";
import { MeasurerName, type AsteroidMeasurer } from "./asteroid-measurer";

async function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  return readApiResponse<T>(await fetch(`/api/asteroids/${path}`, { method, cache: "no-store", signal: AbortSignal.timeout(35_000),
    ...(method !== "GET" ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) } : {}) }), "Could not load asteroid evidence");
}
const timestamp = (value: string) => `${value.slice(0, 10)} · ${value.slice(11, 19)} UTC`;

const REVIEW_STATE = { awaiting_review: "waiting for a second review", agreement: "confirmed by two reviewers", disagreement: "reviewers disagree", needs_review: "needs another look" } as const;

export function AsteroidsPage(props: { userId?: string; accountLoading: boolean; onSignIn: () => void }) {
  return <PrivateAsteroids key={props.userId ?? "signed-out"} {...props} />;
}

function PrivateAsteroids({ userId, accountLoading, onSignIn }: { userId?: string; accountLoading: boolean; onSignIn: () => void }) {
  const access = usePrivateWorkspaceAccess();
  return <div className={`product-page ${styles.page}`}>
    <header className={`page-head ${styles.pageHead}`}><div><h1>Asteroids</h1></div>
      {userId && access.unlocked && <button className="secondary-button" disabled={access.busy} onClick={() => void access.lock()}><LockKeyhole size={14} /> Lock</button>}
    </header>
    {access.unlocked && access.error && <p className={styles.error} role="alert">{access.error}</p>}
    {accountLoading ? <p role="status">Loading…</p> : access.checking || !userId || !access.unlocked ? <PrivateWorkspacePrompt access={access} title="asteroids" onSignIn={onSignIn} /> : <Suspense fallback={<p role="status">Loading…</p>}><AsteroidsWorkspace userId={userId} /></Suspense>}
  </div>;
}

function AsteroidsWorkspace({ userId }: { userId: string }) {
  const router=useRouter(),params=useParams(),query=useSearchParams(),pathname=usePathname();
  const runId=typeof params.run==='string'?params.run:undefined;
  const objectKey=typeof params.object==='string'?params.object:undefined;
  const section=objectKey||pathname.startsWith('/asteroids/objects')?'objects':runId||pathname.startsWith('/asteroids/runs')?'runs':pathname.startsWith('/asteroids/reports')?'reports':'search';
  const requestedFinding=query.get('object');
  const requestedTile=query.get('tile'),requestedTrack=query.get('track');
  const runView:AsteroidRunView=query.get('view')==='results'?'results':query.get('view')==='sources'?'sources':'review';
  const openedRun=useRef<string|null>(null);
  const [preliminary,setPreliminary]=useState<AsteroidPreliminary|null>(null),[checkState,setCheckState]=useState<PixelState>({busy:false,message:""});
  const checkQueue=useRef<AsteroidPixels|null>(null),checked=useRef(new Set<string>()),checkToken=useRef(0);
  useEffect(()=>{const queue=new AsteroidPixels(setCheckState,()=>{});checkQueue.current=queue;return()=>{queue.dispose();checkQueue.current=null;};},[userId]);
  const checkPreview=useCallback((p:FieldPreview)=>{
    if(checked.current.has(p.packetId))return;
    checked.current.add(p.packetId);const token=++checkToken.current;setPreliminary(null);
    void checkQueue.current?.preliminary(p.jobId,p.packetId).then(value=>{if(token===checkToken.current)setPreliminary(value);});
  },[]);
  const [loaded, setLoaded] = useState(false);
  const [jobs, setJobs] = useState<AsteroidJob[]>([]);
  const [selected, setSelected] = useState("");
  const selection = useRef(selected);
  useEffect(() => { selection.current = selected; }, [selected]);
  const [job, setJob] = useState<AsteroidJob | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [orbits, setOrbits] = useState<LocalOrbit[]>([]);
  const [pixelState, setPixelState] = useState<PixelState>({ busy: false, message: "" });
  const [findings,setFindings]=useState<AsteroidFinding[]>([]);
  const [rubinAccess,setRubinAccess]=useState<AsteroidCatalog["rubin"]>();
  // null means no saved name yet; the Search tasks wait for one.
  const [measurer,setMeasurer]=useState<AsteroidMeasurer|null>();
  useEffect(()=>{let active=true;void api<{measurer:AsteroidMeasurer|null}>("measurer").then(v=>{if(active)setMeasurer(v.measurer);}).catch(()=>{if(active)setMeasurer(null);});return()=>{active=false;};},[userId]);
  const [targets,setTargets]=useState<Record<string,AsteroidTarget[]>>({});
  const [designation,setDesignation]=useState("");
  useEffect(()=>{const timer=window.setTimeout(()=>void api<AsteroidCatalog>("catalog").then(c=>setRubinAccess(c.rubin)).catch(()=>{}),0);return()=>window.clearTimeout(timer);},[]);
  const [savedMarks,setSavedMarks]=useState<AsteroidMark[]>([]);
  const [selectedFinding,setSelectedFinding]=useState<string|null>(null);
  const showRunView=(view:AsteroidRunView,finding=requestedFinding??selectedFinding)=>{if(runId)window.history.replaceState(null,'',asteroidRunHref(runId,view,finding));};
  const [findingState,setFindingState]=useState<PixelState>({busy:false,message:""});
  const findingQueue=useRef<AsteroidPixels|null>(null),findingActive=useRef(false),pendingFindings=useRef<AsteroidFinding[]>([]);
  const loadFindings=useCallback(async()=>{const data=await api<{items:AsteroidFinding[]}>("findings");setFindings(data.items);},[]);
  useEffect(()=>{const timer=window.setTimeout(()=>void loadFindings().catch(()=>{}),0);return()=>window.clearTimeout(timer);},[loadFindings]);
  useEffect(()=>{
    let active=true;
    const queue=new AsteroidPixels(state=>{if(active)setFindingState(state);},next=>{if(active&&selection.current===next.id)setJob(next);});findingQueue.current=queue;
    return()=>{active=false;pendingFindings.current=[];queue.dispose();findingQueue.current=null;};
  },[userId]);
  async function analyzeFinding(flag:AsteroidFinding) {
    if(findingActive.current){if(!pendingFindings.current.some(f=>f.id===flag.id))pendingFindings.current.push(flag);return;}
    findingActive.current=true;
    try { await findingQueue.current?.analyzeFinding(flag);await loadFindings(); }
    catch(error){setError(apiErrorMessage(error,"Could not refresh saved findings"));}
    finally {findingActive.current=false;const next=pendingFindings.current.shift();if(next)void analyzeFinding(next);}
  }
  const [preview, setPreview] = useState<FieldPreview | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const pixelQueue = useRef<AsteroidPixels | null>(null);
  useEffect(() => {
    let active = true;
    const queue = new AsteroidPixels(state => { if (active) setPixelState(state); }, next => { if (active && selection.current === next.id) setJob(next); }, { preview: value => { if (active) {setPreview(value);if(value?.runId&&!value.historical)router.push(`/asteroids/runs/${value.runId}`);} } });
    pixelQueue.current = queue;
    return () => { active = false; queue.dispose(); pixelQueue.current = null; };
  }, [userId,router]);
  useEffect(()=>{
    if(!loaded)return;
    if(!runId){
      // Other tabs keep the current field open; only a reopened past run closes.
      if(openedRun.current){openedRun.current=null;if(!preview?.historical)return;let active=true;queueMicrotask(()=>{if(active){checkToken.current++;checkQueue.current?.stop();pixelQueue.current?.stop();setPreview(null);setPreliminary(null);setReviewing(false);}});return()=>{active=false;};}
      return;
    }
    const requested=findings.find(f=>f.id===requestedFinding),openKey=`${runId}:${requestedFinding??''}`;
    if(preview?.runId===runId&&(!requested||preview.packetId===requested.packet_id)){openedRun.current=openKey;return;}
    if(openedRun.current===openKey)return;
    openedRun.current=openKey;let active=true,opened=false;
    checkToken.current++;checkQueue.current?.stop();
    void api<{job_id:string;packet_id:string}>(`runs/${runId}/open`,"POST",{finding_id:requestedFinding}).then(value=>{
      if(!active)return;
      opened=true;
      pixelQueue.current?.stop();setPreview(null);setPreliminary(null);setReviewing(false);setSavedMarks([]);setSelectedFinding(null);
      selection.current=value.job_id;setSelected(value.job_id);setJob(null);void pixelQueue.current?.view(value.job_id,value.packet_id);void loadFindings();
    }).catch(e=>{if(active)setError(apiErrorMessage(e,"Could not open this run"));});
    return()=>{active=false;if(!opened&&openedRun.current===openKey)openedRun.current=null;};
  },[runId,requestedFinding,loaded,loadFindings,preview?.runId,preview?.packetId,preview?.historical,findings]);
  const orbitQueue = useRef<AsteroidOrbits | null>(null);
  useEffect(() => {
    const queue = new AsteroidOrbits(userId, setOrbits); orbitQueue.current = queue;
    return () => { queue.dispose(); orbitQueue.current = null; };
  }, [userId]);
  useEffect(() => { if (job) for (const track of job.result?.tracks ?? []) orbitQueue.current?.update(job, track); }, [job]);
  const reviewed = (id: string, review: AsteroidReview) => {
    if (job && review.decision !== "keep") pixelQueue.current?.revise(job.id, id);
    const track = job?.result?.tracks.find(t => t.id === id);
    if (job && track) orbitQueue.current?.update(job, track, review);
    setJob(current => current?.id === job?.id && current?.result ? { ...current, result: { ...current.result, tracks: current.result.tracks.map(t => t.id === id ? { ...t, review } : t) } } : current);
    void refresh().then(() => {
      if (review.decision === "keep" && job?.execution === "browser" && track?.followup?.state !== "ready") void pixelQueue.current?.run(job.id, id);
    }).catch(() => {});
  };
  const mounted = useRef(true);
  const updating = !job || job.id !== selected || ["queued", "running"].includes(job.state)
    || !!job.result?.tracks.some(track => ["queued", "loading"].includes(track.images.state) || ["queued", "running"].includes(track.followup?.state ?? ""));
  const load = useCallback(async () => {
    try {
      const saved = await api<{ items: AsteroidJob[] }>("jobs");
      const searches = saved.items.filter(item => item.mode === "images");
      let started: AsteroidJob | null = null;
      if (!searches.some(item => item.survey && item.execution === "browser")) {
        started = await api<AsteroidJob>("jobs", "POST", { survey: true, execution: "browser" });
        const existing = searches.findIndex(item => item.id === started!.id);
        if (existing >= 0) searches.splice(existing, 1);
        searches.unshift(started);
      }
      if (!mounted.current) return;
      setLoaded(true); setJobs(searches);
      const tile = requestedTile && searches.some(item => item.id === requestedTile) ? requestedTile : "";
      setSelected(value => tile || started?.id || value || searches.find(item => item.survey && item.execution === "browser")?.id || ""); setError("");
    } catch (error) { if (mounted.current) setError(apiErrorMessage(error, "Could not load the archive list")); }
  }, [requestedTile]);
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
  useEffect(() => {
    if (!selected || !job?.shared || job.state === "failed" || !preview || preview.jobId !== job.id || preview.packetId !== job.device_work?.id) return;
    let active = true;
    let failures = 0;
    const timer = window.setInterval(() => {
      void api<AsteroidJob>(`jobs/${selected}`, "POST", { action: "heartbeat" }).then(next => {
        failures = 0;
        if (active && selection.current === next.id) setJob(next);
      }).catch(error => {
        const message = apiErrorMessage(error, "Could not renew this reservation. Load again.");
        if (active && (++failures >= 3 || message.includes("reservation expired"))) { pixelQueue.current?.stop(); setError(message); }
      });
    }, 60_000);
    return () => { active = false; window.clearInterval(timer); };
  }, [selected, job?.shared, job?.id, job?.state, job?.device_work?.id, preview]);
  const refresh = async () => {
    const next = await api<AsteroidJob>(`jobs/${selected}`);
    if (mounted.current && selection.current === next.id) setJob(next);
  };
  const action = async (action: "retry" | "cancel" | "continue" | "skip") => {
    setBusy(true);
    try { setJob(await api<AsteroidJob>(`jobs/${selected}`, "POST", { action })); setError(""); }
    catch (error) { setError(apiErrorMessage(error, "Could not update this sequence")); }
    finally { setBusy(false); }
  };
  const readyJob = job?.id === selected && job.mode === "images" ? job : null;
  const hasCandidates = !!readyJob?.result?.tracks.some(t => t.catalog_status === "unmatched");
  // An Objects link to a tile measurement opens that tile's review at the track.
  const openedTile = useRef<string | null>(null);
  useEffect(() => {
    if (!requestedTile || !requestedTrack || readyJob?.id !== requestedTile || !hasCandidates || openedTile.current === requestedTile) return;
    openedTile.current = requestedTile;
    queueMicrotask(() => setReviewing(true));
  }, [requestedTile, requestedTrack, readyJob?.id, hasCandidates]);
  const shownPreview = !reviewing && preview?.jobId === selected ? preview : null;
  const more = () => {
    if (readyJob?.execution === "browser") {
      const target = !readyJob.survey ? jobs.find(item => item.survey) ?? readyJob : readyJob;
      if (target.id !== selected) { setSelected(target.id); setJob(null); }
      setSavedMarks([]);setSelectedFinding(null);setReviewing(false);
      void pixelQueue.current?.browse(target.id);
    }
    else if (readyJob?.survey) void action("continue");
    else { const survey = jobs.find(item => item.survey); if (survey) { setSelected(survey.id); setJob(null); } }
  };
  const nextField = () => {
    const target = readyJob?.survey ? readyJob : jobs.find(item => item.survey && item.execution === "browser");
    if (!target || !shownPreview) return;
    checkToken.current++; checkQueue.current?.stop();
    setSavedMarks([]); setSelectedFinding(null); setPreliminary(null); setReviewing(false); 
    selection.current = target.id; setSelected(target.id);
    if (target.id !== readyJob?.id) setJob(null);
    void pixelQueue.current?.next(target.id, shownPreview.packetId);
  };
  const followupAction = async (item: LocalOrbit, action: "retry" | "cancel" | "load") => {
    if (action === "load" || (action === "retry" && readyJob?.execution === "browser")) { void pixelQueue.current?.run(item.jobId, item.trackId); return; }
    if (action === "cancel") pixelQueue.current?.stop();
    try { await api(`jobs/${item.jobId}/tracks/${item.trackId}/followup`, "POST", { action }); await refresh(); }
    catch (error) { setError(apiErrorMessage(error, "Could not update the additional-night search")); }
  };
  const flagObject=async(decision:"keep"|"unsure",marks:AsteroidMark[],excluded:number[],target?:string)=>{
    if(!preview)return;
    const flag=await api<AsteroidFinding>(`jobs/${preview.jobId}/device/${preview.packetId}/flags`,"POST",{decision,marks,excluded_frames:excluded,...(target?{target}:{})});
    setSelectedFinding(flag.id);
    setFindings(items=>[flag,...items.filter(item=>item.id!==flag.id)]);
    // Stay on Review for the next object; the new object's tab shows pending until analyzed.
    showRunView(runView,flag.id);
    if(flag.state!=="ready")void analyzeFinding(flag);else void refresh().catch(()=>{});

  };
  const reanalyzeFinding=async(flag:AsteroidFinding,excluded:number[])=>{
    checkToken.current++;checkQueue.current?.stop();
    findingQueue.current?.stop();pendingFindings.current=pendingFindings.current.filter(f=>f.id!==flag.id);
    const next=await api<AsteroidFinding>(`jobs/${flag.job_id}/device/${flag.packet_id}/flags`,"POST",{decision:flag.decision==='unreviewed'||flag.decision==='artifact'?'unsure':flag.decision,marks:flag.marks,excluded_frames:excluded,reanalyze:true});
    if(job?.id===flag.job_id&&flag.result?.track)orbitQueue.current?.update(job,flag.result.track,{decision:'unreviewed',updated_at:next.updated_at});
    await loadFindings();await refresh();void analyzeFinding(next);
  };
  const changeFinding=async(flag:AsteroidFinding,decision:AsteroidDecision)=>{
    if(decision==='artifact'||decision==='unreviewed'){findingQueue.current?.stop();pendingFindings.current=pendingFindings.current.filter(f=>f.id!==flag.id);}
    const next=await api<AsteroidFinding>(`jobs/${flag.job_id}/device/${flag.packet_id}/flags`,"POST",{decision,marks:flag.marks});
    await loadFindings();await refresh();
    if((decision==='keep'||decision==='unsure')&&next.state!=='ready')void analyzeFinding(next);
  };
  const undoFinding=async(flag:AsteroidFinding)=>{
    findingQueue.current?.stop();pendingFindings.current=pendingFindings.current.filter(f=>f.id!==flag.id);
    await api(`jobs/${flag.job_id}/device/${flag.packet_id}/flags`,"POST",{decision:"unreviewed",marks:flag.marks});await loadFindings();await refresh();
  };
  const fieldPreview=shownPreview && <><AsteroidFieldPreview key={shownPreview.packetId} preview={shownPreview} tab={runView} onTabChange={showRunView} analyzing={findingState.busy} busy={pixelState.busy} canSkip={!!pixelState.canSkip} savedMarks={savedMarks} reports={findings.filter(f=>f.packet_id===shownPreview.packetId)} selectedFindingId={requestedFinding??selectedFinding} onSelectFinding={id=>{setSelectedFinding(id);showRunView(runView,id);}} onReanalyze={reanalyzeFinding} onChangeFinding={changeFinding} onUndoFinding={undoFinding} preliminary={preliminary} checkState={checkState} targets={targets[shownPreview.packetId]} onFramesReady={p=>{checkPreview(p);if(!(p.packetId in targets))void api<{items:AsteroidTarget[]}>(`jobs/${p.jobId}/device/${p.packetId}/targets`).then(t=>setTargets(known=>({...known,[p.packetId]:t.items}))).catch(()=>setTargets(known=>({...known,[p.packetId]:[]})));}} onCheck={()=>{checked.current.delete(shownPreview.packetId);checkPreview(shownPreview);}} onEngage={()=>{checkToken.current++;checkQueue.current?.stop();pixelQueue.current?.stop();}} onFlag={flagObject}
      onNext={readyJob?.survey || jobs.some(item => item.survey && item.execution === "browser") ? nextField : undefined} /><Guide /></>;
  const surveyJob = jobs.find(item => item.survey && item.execution === "browser");
  const surveyId = surveyJob?.id;
  // The DECam candidate queue belongs to the survey job. Keep its record while a Rubin tile or ZTF search is selected so the card stays put.
  const [surveyRecord, setSurveyRecord] = useState<AsteroidJob | null>(null);
  useEffect(() => {
    if (!surveyId || surveyId === selected) return;
    let active = true;
    void api<AsteroidJob>(`jobs/${surveyId}`).then(next => { if (active) setSurveyRecord(next); }).catch(() => {});
    return () => { active = false; };
  }, [surveyId, selected]);
  const confirmJob = readyJob?.id === surveyId ? readyJob : surveyRecord?.id === surveyId ? surveyRecord : null;
  const unmatched = (record: AsteroidJob | null) => record?.result?.tracks.filter(t => t.catalog_status === "unmatched") ?? [];
  const waitingIn = (record: AsteroidJob | null) => unmatched(record).filter(t => !t.review || t.review.decision === "unreviewed").length;
  const waiting = confirmJob ? waitingIn(confirmJob) : surveyJob?.waiting ?? 0;
  // Candidates you already judged stay listed, marked as yours; another account confirms them.
  const yours = unmatched(confirmJob).filter(t => t.review && t.review.decision !== "unreviewed");
  const tileWaiting = readyJob?.rubin ? waitingIn(readyJob) : 0;
  const reviewCandidates = () => {
    if (surveyId && surveyId !== selected) { selection.current = surveyId; setSelected(surveyId); setJob(null); }
    setReviewing(true);
  };
  const queue = surveyJob?.survey;
  const rubinJob = readyJob?.rubin ? readyJob : [...jobs].filter(item => item.rubin).sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
  const rubinWaiting = jobs.filter(item => item.rubin && (item.waiting ?? 0) > 0 && item.id !== readyJob?.id && item.id !== rubinJob?.id);
  const blink = () => {
    if (!surveyJob) return;
    if (surveyJob.id !== selected) { setSelected(surveyJob.id); setJob(null); }
    setSavedMarks([]); setSelectedFinding(null); setReviewing(false);
    void pixelQueue.current?.browse(surveyJob.id);
  };
  const checkAsteroid = async () => {
    if (!designation.trim()) return;
    setBusy(true);
    try { const created = await api<AsteroidJob>("jobs", "POST", { ztf: designation.trim(), execution: "server" }); setJobs(items => [created, ...items.filter(i => i.id !== created.id)]); selection.current = created.id; setSelected(created.id); setJob(created); setReviewing(false); setError(""); }
    catch (error) { setError(apiErrorMessage(error, "Could not start the ZTF search")); }
    finally { setBusy(false); }
  };
  const nextRubinTile = async () => {
    setBusy(true);
    try { const created = await api<AsteroidJob>("jobs", "POST", { rubin: true, execution: "server" }); setJobs(items => [created, ...items.filter(i => i.id !== created.id)]); selection.current = created.id; setSelected(created.id); setJob(created); setReviewing(false); setError(""); }
    catch (error) { setError(apiErrorMessage(error, "Could not start a Rubin tile")); }
    finally { setBusy(false); }
  };
  return <div className={styles.workspace}>
    <nav className={`record-tabs ${styles.views}`} aria-label="Asteroid views">{([["search", "Search", "/asteroids"], ["objects", "Objects", "/asteroids/objects"], ["runs", "Runs", "/asteroids/runs"], ["reports", "Reports", "/asteroids/reports"]] as const).map(([key, label, href]) => <Link key={key} href={href} aria-current={section === key ? "page" : undefined}>{label}</Link>)}</nav>
    {findingState.busy && <AsteroidProgress compact label="Object analysis" message={findingState.message} action={<button className="text-button" onClick={()=>{pendingFindings.current=[];findingQueue.current?.stop();}}>Pause</button>} />}
    {findingState.error && <p className={styles.error} role="alert">{findingState.error} Your flag is saved under Objects.</p>}
    {orbits.filter(item => ["queued", "loading", "computing"].includes(item.phase)).map(item =>
      <AsteroidProgress compact key={item.key} label={`Orbit · ${item.label}`} message={item.phase === "queued" ? "Waiting for this device…" : item.phase === "loading" ? "Loading tools…" : "Fitting orbit…"} />)}
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button></p>}
    {section === "search" && <>
      {!error && !pixelState.error && !pixelState.busy && (!loaded || (selected && !readyJob)) && <AsteroidProgress label="Loading" />}
      {pixelState.busy && !shownPreview && <AsteroidProgress label="Loading frames" message={pixelState.message} />}
      {readyJob && readyJob.execution !== "browser" && readyJob.state !== "ready" && !pixelState.busy && (["queued", "running"].includes(readyJob.state)
        ? <AsteroidProgress compact={hasCandidates} label={readyJob.message} action={<button className="text-button" disabled={busy} onClick={() => void action("cancel")}>Stop</button>} />
        : <div className={styles.wait} role="status"><p>{readyJob.message}</p><button className="secondary-button" disabled={busy} onClick={() => void action("retry")}><RefreshCw size={15} /> Retry</button></div>)}
      {readyJob && !pixelState.busy && !shownPreview && !reviewing && measurer !== undefined && (measurer === null ? <MeasurerName measurer={null} reason="Set your name before loading fields." onSaved={setMeasurer} /> : <div className={styles.tasks}>
        {surveyJob && <section className={styles.task} aria-label="Blink a field">
          <h2>Blink a field</h2>
          <p>Find moving objects in 4–8 exposures of one spot. DECam · NOIRLab public archive.</p>
          {queue && (queue.total != null || queue.searched > 0) && <p>{queue.total != null ? `${Math.max(queue.total - queue.cursor, 0)} fields in the queue` : ""}{queue.searched > 0 ? `${queue.total != null ? " · " : ""}${queue.searched} searched` : ""}</p>}
          <button className="primary-button" disabled={busy} onClick={blink}>{surveyJob.device_work ? "Load images" : surveyJob.result ? "Load next field" : "Load images"}</button>
          {pixelState.error && readyJob.survey && <button className="text-button" onClick={() => void action("skip")}>Skip field</button>}
        </section>}
        <section className={styles.task} aria-label="Confirm a candidate">
          <h2>Confirm a candidate</h2>
          <p>A second, independent look at a track someone flagged as moving.</p>
          <p>{waiting ? `${waiting} waiting` : "None waiting"}</p>
          {waiting > 0 && <button className="secondary-button" onClick={reviewCandidates}>Review</button>}
          {!!yours.length && <ul className={styles.yours}>{yours.map(t => <li key={t.id}>
            <Link href={asteroidObjectHref(`track-${t.id}`)}>Candidate · {t.observations[0].date_utc.slice(0, 10)} · {t.id.slice(-6)}</Link>
            {` · ${t.shared_review?.role === "independent" ? "Reviewed" : "Flagged"} by you · ${REVIEW_STATE[t.shared_review?.state ?? "awaiting_review"]}`}
          </li>)}</ul>}
        </section>
        {rubinAccess?.allowed && <section className={styles.task} aria-label="Rubin tile">
          <h2>Rubin tile</h2>
          <p>Detections Rubin&apos;s pipeline left unlinked, in repeated visits near the ecliptic. Private to your account.</p>
          {rubinJob?.rubin && <p>{rubinJob.rubin.date} · {rubinJob.rubin.ra.toFixed(2)}°, {rubinJob.rubin.dec.toFixed(2)}° · {rubinJob.rubin.schema.toUpperCase()} · {rubinJob.state === "ready" ? `${jobs.find(item => item.id === rubinJob.id)?.waiting ?? 0} to confirm` : rubinJob.id === readyJob.id ? readyJob.message : rubinJob.message}</p>}
          <div className="action-row">
            <button className="primary-button" disabled={busy} onClick={() => void nextRubinTile()}>Next Rubin tile</button>
            {rubinJob && rubinJob.id !== readyJob.id && <button className="text-button" onClick={() => { selection.current = rubinJob.id; setSelected(rubinJob.id); setJob(null); }}>Open last tile</button>}
            {tileWaiting > 0 && <button className="secondary-button" onClick={() => setReviewing(true)}>Review · {tileWaiting}</button>}
          </div>
          {!!rubinWaiting.length && <ul className={styles.yours}>{rubinWaiting.map(tile => <li key={tile.id}>
            <button className="text-button" onClick={() => { selection.current = tile.id; setSelected(tile.id); setJob(null); }}>{tile.rubin!.date} · {tile.rubin!.ra.toFixed(2)}°, {tile.rubin!.dec.toFixed(2)}°</button>{` · ${tile.waiting} to confirm`}
          </li>)}</ul>}
        </section>}
        <section className={styles.task} aria-label="Check a known asteroid">
          <h2>Check a known asteroid</h2>
          <p>Find a catalogued asteroid in public ZTF images since 2018 and measure it; poorly known orbits gain the most.</p>
          <label className={styles.runSearch}>Number or designation<input value={designation} maxLength={30} placeholder="2009 SD403" onChange={e => setDesignation(e.target.value)} onKeyDown={e => { if (e.key === "Enter") void checkAsteroid(); }} /></label>
          <button className="primary-button" disabled={busy || !designation.trim()} onClick={() => void checkAsteroid()}>Find ZTF images</button>
          {readyJob.ztf && <p>{readyJob.ztf.designation} · {readyJob.message}</p>}
        </section>
      </div>)}
      {pixelState.error && <p className={styles.error} role="alert">{pixelState.error}</p>}
      {fieldPreview}
      {readyJob?.ztf && <AsteroidZtf key={readyJob.id} job={readyJob} />}
      {readyJob && reviewing && hasCandidates && <><button className="text-button" onClick={() => setReviewing(false)}><ArrowLeft size={14} /> Search</button><Review key={readyJob.id} job={readyJob} running={!!pixelState.running} initialTrack={readyJob.id === requestedTile ? requestedTrack ?? undefined : undefined} onRefresh={refresh} onReviewed={reviewed} onMore={more} /></>}
      <OrbitResults items={orbits} onRetry={key => orbitQueue.current?.retry(key)} onFollowup={(item, action) => void followupAction(item, action)} />
      <footer className={styles.links}>
        {readyJob && <a href={`/api/asteroids/jobs/${readyJob.id}/export`} download><Download size={14} /> Export</a>}
        {readyJob?.state === "ready" && !!readyJob.result?.known_object_failures?.length && <button className="text-button" disabled={busy} onClick={() => void action("retry")}>Retry known-object checks</button>}
      </footer>
    </>}
    {section === "runs" && (runId ? <>
      {!error && !pixelState.error && !pixelState.busy && !preview && <AsteroidProgress label="Opening run" />}
      {pixelState.busy && !shownPreview && <AsteroidProgress label="Loading frames" message={pixelState.message} />}
      {pixelState.error && <p className={styles.error} role="alert">{pixelState.error}</p>}
      {fieldPreview}
      <OrbitResults items={orbits} onRetry={key => orbitQueue.current?.retry(key)} onFollowup={(item, action) => void followupAction(item, action)} />
    </> : <AsteroidHistory />)}
    {section === "objects" && (objectKey ? <AsteroidObjectPage key={objectKey} objectKey={objectKey} /> : <AsteroidObjects />)}
    {section === "reports" && <AsteroidReports />}
  </div>;
}

function Review({ job, running, initialTrack, onRefresh, onReviewed, onMore }: { job: AsteroidJob; running: boolean; initialTrack?: string; onRefresh: () => Promise<void>; onReviewed: (id: string, review: AsteroidReview) => void; onMore: () => void }) {
  const tracks = job.result!.tracks.filter(t => t.catalog_status === "unmatched");
  const [index, setIndex] = useState(() => {
    const selected = tracks.findIndex(t => t.id === initialTrack);
    if (selected >= 0) return selected;
    const first = tracks.findIndex(t => !t.review || t.review.decision === "unreviewed");
    return first < 0 ? tracks.length : first;
  });
  const [saving, setSaving] = useState(false);
  const [reviews, setReviews] = useState<Record<string, AsteroidReview>>({});
  // Stable ordering includes previous decisions, so Back always permits a revision.
  // Failed/ambiguous catalog checks cannot become discovery candidates.
  const current = tracks[index];
  const next = tracks[index + 1];
  const prefetched = useRef(new Set<string>());
  useEffect(() => {
    if (current?.images.state !== "ready" || !next || next.images.state !== "not_loaded" || prefetched.current.has(next.id)) return;
    prefetched.current.add(next.id);
    void api(`jobs/${job.id}/tracks/${next.id}/images`, "POST").then(onRefresh).catch(() => {
      prefetched.current.delete(next.id);
    });
  }, [current?.images.state, next, job.id, onRefresh]);
  const saved = (id: string, review: AsteroidReview) => {
    setReviews(previous => ({ ...previous, [id]: review }));
    onReviewed(id, review);
    if (review.decision !== "unreviewed") setIndex(i => tracks[i]?.id === id ? i + 1 : i);
  };
  return <section aria-label="Asteroid review">
    <div className={styles.reviewHeading}><span className={styles.catalog}>{job.rubin ? "Rubin · unlinked tracks · unconfirmed" : current?.shared_review?.role === "independent" ? "Independent review · unconfirmed" : "Unmatched candidates · unconfirmed"}</span>
      <div className={styles.navigation}><button className="secondary-button" aria-label="Previous object" disabled={saving || !index} onClick={() => setIndex(i => i - 1)}><ArrowLeft size={16} /></button><span>{tracks.length ? Math.min(index + 1, tracks.length) : 0} / {tracks.length}</span><button className="secondary-button" aria-label="Next object" disabled={saving || index >= tracks.length - 1} onClick={() => setIndex(i => i + 1)}><ArrowRight size={16} /></button></div>
    </div>
    {current ? <Track key={current.id} track={{ ...current, review: reviews[current.id] ?? current.review }} jobId={job.id} onRefresh={onRefresh} onSaved={saved} onSaving={setSaving} /> : (running || ["queued", "running"].includes(job.state) ? <AsteroidProgress compact label="Searching for the next candidate" /> : <div className={styles.empty} role="status"><p>Review complete.</p>{job.state === "ready" && <button className="primary-button" onClick={onMore}>Search more fields <ArrowRight size={15} /></button>}</div>)}
  </section>;
}

function OrbitResults({ items, onRetry, onFollowup }: { items: LocalOrbit[]; onRetry: (key: string) => void; onFollowup: (item: LocalOrbit, action: "retry" | "cancel" | "load") => void }) {
  if (!items.length) return null;
  const download = (item: LocalOrbit) => {
    const { jobId, trackId, review, specification, result, workerVersion, followup } = item;
    const url = URL.createObjectURL(new Blob([JSON.stringify({ jobId, trackId, review, specification, result, workerVersion, followup }, null, 2)], { type: "application/json" }));
    const link = document.createElement("a"); link.href = url; link.download = `orbit-${trackId}.json`; link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return <details className={styles.orbits}>
    <summary>Orbit results · {items.length}<span>On this device</span></summary>
    {items.map(item => <article key={item.key} aria-label={`Orbit ${item.trackId}`}>
      <div className={styles.orbitHeading}><span>{item.label}{item.review.observer_code ? ` · ${item.review.observer_code}` : ""}</span>
        <span role="status">{item.phase === "done" ? item.result?.message : item.phase === "error" ? "Could not compute" : item.phase === "queued" ? "Queued" : item.phase === "loading" ? "Loading tools…" : "Computing…"}</span></div>
      {item.result?.elements && <>
        <dl>{([
          ["a_au", "Semi-major axis", "AU"], ["e", "Eccentricity", ""], ["i_deg", "Inclination", "°"],
          ["node_deg", "Ascending node", "°"], ["perihelion_deg", "Argument of perihelion", "°"], ["mean_anomaly_deg", "Mean anomaly", "°"],
        ] as const).map(([key, label, unit]) => { const value = item.result!.elements![key], sigma = item.result?.formal_element_sigma?.[key];
          return <div key={key}><dt>{label}</dt><dd>{value === null ? "Undefined" : `${value.toFixed(key === "a_au" || key === "e" ? 4 : 2)}${sigma != null ? ` ± ${sigma.toPrecision(2)}` : ""} ${unit}`}</dd></div>; })}</dl>
        <p>Epoch JD {item.result.epoch_jd_tdb?.toFixed(6)} TDB · ecliptic J2000. Uncertainties are formal estimates.</p>
      </>}
      {(item.result?.reason || item.error) && <p>{item.error ?? item.result?.reason}</p>}
      {item.followup && <p>{["queued", "running"].includes(item.followup.state) ? `Searching additional nights · ${item.followup.cursor} / ${item.followup.fields.length}` : item.followup.state === "ready" ? `Additional nights searched: ${item.followup.cursor}. Nights with unmatched tracks: ${item.followup.groups.length}.` : item.followup.message}
        {item.followup.state === "pending" && <> <button className="text-button" onClick={() => onFollowup(item, "load")}>Search on this device</button></>}
        {(["failed", "cancelled"].includes(item.followup.state)) && <> <button className="text-button" onClick={() => onFollowup(item, "retry")}>Retry search</button></>}
        {["queued", "running"].includes(item.followup.state) && <> <button className="text-button" onClick={() => onFollowup(item, "cancel")}>Stop search</button></>}
      </p>}
      {item.phase === "done" && <button className="text-button" onClick={() => download(item)}><Download size={13} /> Download orbit</button>}
      {item.phase === "error" && <button className="text-button" onClick={() => onRetry(item.key)}>Retry orbit</button>}
    </article>)}
  </details>;
}

function Guide() {
  const reduceMotion = useSyncExternalStore(subscribeMotion, reducedMotion, () => true);
  const [animate, setAnimate] = useState<boolean | null>(null);
  const playing = animate ?? !reduceMotion;
  return <details className={styles.guide}><summary>What to look for</summary>
    <p>A point of light moving steadily against fixed stars. Known asteroid (134710), DECam, 2016-05-04.</p>
    <Image unoptimized src={playing ? "/asteroids/guide.gif" : "/asteroids/guide.png"} width={320} height={320} alt="Known asteroid marked by a circle moving between five real DECam exposures" />
    <button className="text-button" onClick={() => setAnimate(!playing)}>{playing ? "Pause example" : "Play example"}</button>
  </details>;
}

const motionQuery = "(prefers-reduced-motion: reduce)";
const subscribeMotion = (update: () => void) => {
  const media = window.matchMedia(motionQuery);
  media.addEventListener("change", update);
  return () => media.removeEventListener("change", update);
};
const reducedMotion = () => window.matchMedia(motionQuery).matches;

function Track({ track, jobId, onRefresh, onSaved, onSaving }: { track: AsteroidTrack; jobId: string; onRefresh: () => Promise<void>; onSaved: (id: string, review: AsteroidReview) => void; onSaving: (value: boolean) => void }) {
  const [frame, setFrame] = useState(0), [playback, setPlayback] = useState<"auto" | "play" | "pause">("auto");
  const [speed,setSpeed]=useState(180);
  const [marker, setMarker] = useState(true);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [requested, setRequested] = useState(false);
  const [imageError, setImageError] = useState(false), [attempt, setAttempt] = useState(0);
  const [loaded, setLoaded] = useState<Set<number>>(() => new Set());
  // 16-bit display pixels drive a canvas with a histogram and levels; PNGs remain the fallback for a sequence rendered without them.
  const [pixels, setPixels] = useState<Record<number, Uint16Array>>({}), [pixelError, setPixelError] = useState(false);
  const [display, setDisplay] = useState<FitsDisplaySettings>(DEFAULT_FITS_DISPLAY), [levelError, setLevelError] = useState("");
  const inverted = display.inverted;
  const changeDisplay = (changes: Partial<FitsDisplaySettings>) => { setDisplay(current => ({ ...current, ...changes })); setLevelError(""); };
  const fetched = useRef(new Set<number>());
  const reduceMotion = useSyncExternalStore(subscribeMotion, reducedMotion, () => true);
  const count = track.observations.length;
  const prefix = `jobs/${jobId}/tracks/${track.id}`;
  const imagesReady = track.images.state === "ready" && count > 1 && track.images.frames?.length === count;
  const usePixels = imagesReady && !!track.images.pixels && !pixelError && track.images.frames!.every(f => f.minimum != null && f.maximum != null && f.auto_limits);
  const pixelFrames = useMemo(() => usePixels ? track.images.frames!.map((f, i) => pixels[i] && pixels[i].length === f.width * f.width
    ? { width: f.width, minimum: f.minimum!, maximum: f.maximum!, auto_limits: f.auto_limits!, values: pixels[i] } : null) : [], [usePixels, track.images.frames, pixels]);
  const pixelsReady = usePixels && pixelFrames.length === count && pixelFrames.every(Boolean);
  const histogram = useMemo(() => pixelsReady ? frameHistogram(pixelFrames.flatMap(f => f ? [f] : [])) : null, [pixelsReady, pixelFrames]);
  const current = pixelFrames[frame];
  const shownLevels: [number, number] = current ? displayLimits(display, current) : histogram ? [histogram.minimum, histogram.maximum] : [0, 1];
  const canPlay = imagesReady && !imageError && (usePixels ? pixelsReady : loaded.size === count);
  const widths = track.images.frames?.map(f => f.width).join(",") ?? "";
  const playing = canPlay && (playback === "play" || (playback === "auto" && !reduceMotion));
  const loadImages = useCallback(async () => {
    setRequested(true); setError(""); setImageError(false); setLoaded(new Set()); setPixels({}); setPixelError(false); fetched.current = new Set(); setAttempt(a => a + 1);
    try { await api(`${prefix}/images`, "POST"); await onRefresh(); }
    catch (error) { setError(apiErrorMessage(error, "Could not retrieve the images")); setRequested(false); }
  }, [prefix, onRefresh]);
  const once = useRef(false);
  // A sequence rendered before display pixels were kept is rendered again, once, so the viewer gets its histogram.
  useEffect(() => { if (!once.current && (track.images.state === "not_loaded" || (track.images.state === "ready" && !track.images.pixels))) { once.current = true; void loadImages(); } }, [track.images.state, track.images.pixels, loadImages]);
  useEffect(() => {
    if (!usePixels) return;
    const controller = new AbortController(); let next = 0;
    const load = async (i: number) => {
      const response = await fetch(`/api/asteroids/${prefix}/frames/${i}/pixels`, { signal: controller.signal, cache: "no-store" });
      if (!response.ok) await readApiResponse(response, "Could not load frame pixels");
      if (!response.body) throw new Error("Could not load frame pixels");
      const values = new Uint16Array(await new Response(response.body.pipeThrough(new DecompressionStream("gzip"))).arrayBuffer()), width = Number(widths.split(",")[i]);
      if (values.length !== width * width) throw new Error("Incomplete frame pixels");
      return values;
    };
    void Promise.all(Array.from({ length: 3 }, async () => {
      while (next < count && !controller.signal.aborted) {
        const i = next++;
        if (fetched.current.has(i)) continue;
        const values = await load(i);
        if (controller.signal.aborted) return;
        fetched.current.add(i); setPixels(previous => ({ ...previous, [i]: values }));
      }
    })).catch(() => { if (!controller.signal.aborted) setPixelError(true); });
    return () => controller.abort();
  }, [usePixels, count, prefix, widths, attempt]);
  const editLevels = (next: [number, number]) => {
    if (!next.every(Number.isFinite) || next[0] >= next[1]) { setLevelError("Black must be lower than white."); return false; }
    changeDisplay({ mode: "fixed", limits: next }); return true;
  };
  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => { if (!document.hidden) setFrame(f => (f + 1) % count); }, speed);
    return () => window.clearInterval(timer);
  }, [playing, count, speed]);
  const saving = useRef(false);
  const decide = async (decision: AsteroidDecision) => {
    if (!canPlay || saving.current) return;
    saving.current = true; setBusy(true); onSaving(true); setError("");
    try { const review = await api<AsteroidReview>(`${prefix}/review`, "POST", { decision }); onSaved(track.id, review); }
    catch (error) { setError(apiErrorMessage(error, "Your decision was not saved. Retry.")); }
    finally { saving.current = false; setBusy(false); onSaving(false); }
  };
  const shown = track.images.frames?.[frame];
  const step = (change: number) => { setPlayback("pause"); setFrame(f => (f + count + change) % count); };
  const toggle = () => setPlayback(playing ? "pause" : "play");
  const unavailable = imageError || track.images.state === "unavailable" || (track.images.state === "ready" && !imagesReady);
  return <>
    {imagesReady && !imageError ? <div className={styles.review}>
      <div className={styles.viewer}>
        <div className={`fits-viewer ${styles.toolbar}`}><FitsDisplayToolbar display={display} onChange={changeDisplay} black={shownLevels[0]} white={shownLevels[1]} disabled={!canPlay} levelsDisabled={!usePixels} onManual={() => editLevels(shownLevels)} /></div>
        <div className={styles.image} tabIndex={0} role="group" aria-label="Exposure viewer. Space to play or pause; left and right arrows change frames." onKeyDown={event => { if (!canPlay || event.target !== event.currentTarget) return; if (event.key === " ") { event.preventDefault(); toggle(); } if (event.key === "ArrowLeft") { event.preventDefault(); step(-1); } if (event.key === "ArrowRight") { event.preventDefault(); step(1); } }}>
          {/* Preload the complete sequence before blinking or allowing a review. */}
          {usePixels ? pixelFrames.map((item, i) => item && <FieldFrameCanvas key={`${attempt}-${i}`} frame={item} limits={displayLimits(display, item)} stretch={display.stretch} label={`${track.station === "X05" ? "Rubin" : "DECam"} exposure ${i + 1}, ${timestamp(track.observations[i].date_utc)}`} className={`${styles.frame} ${inverted ? styles.inverted : ""}`} style={{ visibility: canPlay && frame === i ? "visible" : "hidden" }} />)
            : track.images.frames!.map((item, i) => <Image unoptimized loading="eager" key={`${attempt}-${i}`} src={`/api/asteroids/${prefix}/frames/${i}`} alt={`${track.station === "X05" ? "Rubin" : "DECam"} exposure ${i + 1}, ${timestamp(track.observations[i].date_utc)}`} width={item.width} height={item.width} className={`${styles.frame} ${inverted ? styles.inverted : ""}`} style={{ visibility: canPlay && frame === i ? "visible" : "hidden" }} onLoad={() => setLoaded(previous => new Set([...previous, i]))} onError={() => setImageError(true)} />)}
          {!canPlay && <span className={styles.imageLoading} role="status"><LoaderCircle className="spin" size={18} /> Loading images…</span>}
          {canPlay && marker && shown && <span className={styles.marker} role="img" aria-label="Detected candidate position" style={{ left: `${shown.marker[0] / shown.width * 100}%`, top: `${shown.marker[1] / shown.width * 100}%` }} />}
          {canPlay && <span className={styles.orientation}>N ↑ &nbsp; E ←</span>}
        </div>
        <div className={styles.playback}><button className="secondary-button" disabled={!canPlay} aria-label={playing ? "Pause frames" : "Play frames"} onClick={toggle}>{playing ? <Pause size={17} /> : <Play size={17} />}</button><button className="text-button" disabled={!canPlay} aria-label="Previous frame" onClick={() => step(-1)}><ArrowLeft size={16} /></button><label className={styles.scrub}><input type="range" disabled={!canPlay} aria-label="Exposure frame" min={0} max={count - 1} value={frame} onChange={e => { setPlayback("pause"); setFrame(Number(e.target.value)); }} /><span>{frame + 1} / {count}</span></label><button className="text-button" disabled={!canPlay} aria-label="Next frame" onClick={() => step(1)}><ArrowRight size={16} /></button></div>
        <div className={styles.speed} aria-label="Blink speed">{BLINK_SPEEDS.map(([value,label])=><button className="text-button" key={value} aria-pressed={speed===value} onClick={()=>setSpeed(value)}>{label}</button>)}</div>
        <p className={styles.frameTime}>{timestamp(track.observations[frame].date_utc)}</p>
        <div className={styles.displayOptions}><label><input type="checkbox" checked={marker} onChange={e => setMarker(e.target.checked)} /> Position</label><span>{shown ? (shown.scale_arcsec_pixel * shown.width).toFixed(0) : "—"}″ across</span></div>
        {histogram && <div className="fits-viewer"><FitsContrast minimum={histogram.minimum} maximum={histogram.maximum} counts={histogram.counts} mean={histogram.mean}
          black={shownLevels[0]} white={shownLevels[1]}
          inverted={inverted} disabled={!canPlay} onEdit={editLevels} error={levelError} /></div>}
      </div>
      {canPlay && <aside className={styles.assessment}>
        <h2>Moving object?</h2>
        <div className={styles.decisions}>{([
          ["keep", "Yes", Check], ["artifact", "Artifact", X], ["unsure", "Unsure", HelpCircle],
        ] as const).map(([decision, label, Icon]) => <button key={decision} disabled={busy || track.shared_review?.available === false} aria-pressed={track.review?.decision === decision} onClick={() => void decide(decision)}><Icon size={17} />{label}</button>)}</div>
        {track.shared_review?.available === false && <p className={styles.savedDecision}>Review already assigned or completed.</p>}
        <p className={styles.savedDecision} role="status">{busy ? "Saving…" : track.review && track.review.decision !== "unreviewed" ? <>Saved{track.review.observer_code ? ` · ${track.review.observer_code}` : " · unattributed"}. <button disabled={busy} className="text-button" onClick={() => void decide("unreviewed")}>Undo</button></> : null}</p>
      </aside>}
    </div> : <div className={styles.wait} role="status">
      {unavailable ? <><p>{track.images.state === "unavailable" && track.images.message ? track.images.message : "Images unavailable."}</p><button className="secondary-button" onClick={() => void loadImages()}><RefreshCw size={15} /> Retry images</button></> : <><LoaderCircle className="spin" size={20} /><p>Loading images…</p></>}
    </div>}
    {error && <p className={styles.error} role="alert">{error} {!requested && !unavailable && <button className="text-button" onClick={() => void loadImages()}>Retry images</button>}</p>}
  </>;
}
