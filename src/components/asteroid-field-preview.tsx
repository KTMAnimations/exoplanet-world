"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import Image from "next/image";
import { ArrowLeft, ArrowRight, Pause, Play } from "lucide-react";
import type { AsteroidFinding, AsteroidMark, AsteroidPreliminary, AsteroidDecision, AsteroidRunView } from "@/lib/asteroids";
import type { FieldPreview, PixelState } from "@/lib/asteroid-pixels";
import { frameReviewIndices } from "@/lib/frame-review";
import { FramePlayback } from "./frame-playback";
import { FrameReviewList, ignoresFrameKeys, type FrameReviewFilter } from "./frame-review";
import { AsteroidEvidence, AsteroidSources } from "./asteroid-evidence";
import { AsteroidProgress } from "./asteroid-progress";
import styles from "./asteroids.module.css";

const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const subscribe = (update: () => void) => {
  const media = window.matchMedia("(prefers-reduced-motion: reduce)");
  media.addEventListener("change", update);
  return () => media.removeEventListener("change", update);
};

const preloaded = async (index: number) => index;

export function AsteroidFieldPreview({ preview, tab, onTabChange: setTab, analyzing, busy, canSkip, onNext, onBack, onEngage, onFlag, savedMarks, reports = [], selectedFindingId, onSelectFinding, onReanalyze, onChangeFinding, onUndoFinding, preliminary, checkState, onFramesReady, onCheck }: {
  tab:AsteroidRunView; onTabChange:(tab:AsteroidRunView)=>void; analyzing?:boolean;
  preview: FieldPreview; busy: boolean; canSkip: boolean; onNext?: () => void; onBack?: () => void; onEngage?: () => void; onFlag?: (decision: "keep" | "unsure", marks: AsteroidMark[], excluded: number[]) => Promise<void>; savedMarks?: AsteroidMark[]; reports?: AsteroidFinding[]; selectedFindingId?:string|null; onSelectFinding?:(id:string)=>void; onReanalyze?:(finding:AsteroidFinding,excluded:number[])=>Promise<void>; onChangeFinding?:(finding:AsteroidFinding,decision:AsteroidDecision)=>Promise<void>; onUndoFinding?:(finding:AsteroidFinding)=>Promise<void>; preliminary?: AsteroidPreliminary | null; checkState?: PixelState; onFramesReady?: (preview:FieldPreview)=>void; onCheck?:()=>void;
}) {
  const [filter,setFilter]=useState<FrameReviewFilter>("selected");
  const sortedReports=[...reports].sort((a,b)=>(a.created_at??a.updated_at).localeCompare(b.created_at??b.updated_at)||a.id.localeCompare(b.id));
  const selected=reports.find(f=>f.id===selectedFindingId)??sortedReports.find(f=>f.decision==='keep'||f.decision==='unsure')??sortedReports[0];
  const [exclusionDraft,setExclusionDraft]=useState<{id:string;values:number[]}|null>(null);
  const excluded=exclusionDraft?.id===(selected?.id??"new")?exclusionDraft.values:selected?.excluded_frames??[];
  const changedFrames=!!selected&&JSON.stringify([...excluded].sort())!==JSON.stringify([...(selected.excluded_frames??[])].sort());
  const [reanalyzing,setReanalyzing]=useState(false);
  const [frame, setFrame] = useState(0), [play, setPlay] = useState<boolean | null>(null), [pauseKey, setPauseKey] = useState(0);
  const [loaded, setLoaded] = useState<Set<number>>(() => new Set());
  const [failed, setFailed] = useState(false);
  const [speed, setSpeed] = useState(180), [positions,setPositions]=useState(true);
  const [cursor,setCursor]=useState({x:.5,y:.5});
  const [decision, setDecision] = useState<"keep" | "unsure" | null>(null), [marks, setMarks] = useState<AsteroidMark[]>(savedMarks ?? []);
  const [saving, setSaving] = useState(false), [error, setError] = useState("");
  const [inverted, setInverted] = useState(false);
  const reduceMotion = useSyncExternalStore(subscribe, reduced, () => true);
  const frames = preview.frames.filter(f => loaded.has(f.index));
  const included=frames.filter(f=>!excluded.includes(f.index));
  const includedSequence=included.map(f=>f.index).join(",");
  const playing = !failed && included.length > 1 && (play ?? !reduceMotion) && tab==='review';
  const shown=frames.find(f=>f.index===frame&&(!playing||!excluded.includes(f.index)))??included[0]??frames[0];
  const index=shown?.index??0;
  const activeReports=reports.filter(f=>f.decision==='keep'||f.decision==='unsure');
  const reportMarks=selected?.measured_marks?.length?selected.measured_marks:selected?.marks??[];
  const currentSource=shown?.source?.products.image?.url;
  const goToFrame=(index:number)=>{setFrame(index);setPlay(false);setPauseKey(key=>key+1);};
  const reviewFrames=(preview.rows??Array.from({length:preview.total},()=>({obs_id:"",date_obs:undefined}))).map((row,i)=>({path:String(i),name:row.obs_id||`Exposure ${i+1}`,width:768,height:768,observed_at:row.date_obs??preview.frames.find(f=>f.index===i)?.date_utc??null,error:null}));
  const excludedPaths=excluded.map(String);
  const listed=frameReviewIndices(reviewFrames,undefined,excludedPaths,filter==='all'?'selected':filter);
  const selectedFrames=reviewFrames.flatMap((_,i)=>excluded.includes(i)?[]:[i]);
  const previousListed=listed.findLast(i=>i<index),nextListed=listed.find(i=>i>index);
  useEffect(()=>{
    if(tab!=='review'||frames.length!==preview.total||!preview.runId||failed||!onFramesReady)return;
    let second=0;const first=requestAnimationFrame(()=>{second=requestAnimationFrame(()=>onFramesReady(preview));});
    return()=>{cancelAnimationFrame(first);cancelAnimationFrame(second);};
  },[tab,frames.length,preview,failed,onFramesReady]);
  useEffect(() => {
    if (!playing) return;
    const indices=includedSequence.split(",").map(Number);
    const timer = window.setInterval(() => { if (!document.hidden) setFrame(value => indices[(indices.indexOf(value)+1)%indices.length]); }, speed);
    return () => window.clearInterval(timer);
  }, [playing, includedSequence, speed]);
  const step = (delta: number) => { setPlay(false);const sequence=tab==="frames"?frames:included;const at=sequence.findIndex(f=>f.index===shown?.index);setFrame(sequence[(at+sequence.length+delta)%Math.max(sequence.length,1)]?.index??0); };
  const engage = (value: "keep" | "unsure") => { onEngage?.(); setDecision(value); setPlay(false); setFrame(included[0]?.index??0); setMarks([]); };
  const mark = (x: number, y: number) => {
    if (!decision || !shown || saving || excluded.includes(shown.index)) return;
    setCursor({x,y});
    const next = [...marks.filter(m => m.index !== shown.index), { index: shown.index, x, y }]; setMarks(next);
    if(next.length === 1) setFrame(shown.index === included.at(-1)?.index ? included[0].index : included.at(-1)!.index);
  };
  // The Frames list has its own page-wide keys; Review follows the same rule.
  useEffect(() => {
    if (tab !== "review") return;
    const keys = (event: KeyboardEvent) => {
      if (!["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"," ","Enter"].includes(event.key) || ignoresFrameKeys(event) || !frames.length) return;
      const onControl = event.target instanceof Element && !!event.target.closest("button, a, summary");
      if (event.key === " " || event.key === "Enter") {
        if (onControl) return;
        event.preventDefault();
        if (decision) mark(cursor.x, cursor.y); else if (event.key === " " && !event.repeat) setPlay(!playing);
        return;
      }
      event.preventDefault();
      if (decision) setCursor(p => ({ x: Math.max(0, Math.min(1, p.x + (event.key === "ArrowRight" ? .005 : event.key === "ArrowLeft" ? -.005 : 0))), y: Math.max(0, Math.min(1, p.y + (event.key === "ArrowDown" ? .005 : event.key === "ArrowUp" ? -.005 : 0))) }));
      else step(event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 1);
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  });
  const submit = async () => { if(!decision || marks.length < 2 || !onFlag) return; setSaving(true); setError("");
    try { await onFlag(decision, marks, excluded); setDecision(null); setMarks([]);setPlay(true); } catch(error) { setError(error instanceof Error ? error.message : "Could not save your flag. Retry."); }
    finally { setSaving(false); }
  };
  return <section className={styles.fieldPreview} aria-label="Archive field preview" data-packet={preview.packetId}>
    <div className={styles.runHeading}><div><h2>{preview.search.date} · {preview.search.ra.toFixed(3)}°, {preview.search.dec.toFixed(3)}°</h2><p className={styles.savedDecision}>DECam · <a href="https://astroarchive.noirlab.edu/" target="_blank" rel="noreferrer">NOIRLab archive ↗</a> · {preview.total} exposures</p></div>{onBack&&<button className="text-button" onClick={onBack}>Back to current</button>}</div>
    <div className="record-tabs" role="group" aria-label="Run views">{([['review','Review'],['frames','Frames'],['results','Results'],['sources','Sources']] as const).map(([value,label])=><button key={value} className={tab===value?'active':''} aria-pressed={tab===value} onClick={()=>{setTab(value);if(value==='frames')setPlay(false);}}>{label}{value==='results'&&reports.length?` · ${reports.length}`:''}</button>)}</div>
    {!!sortedReports.length&&<div className={styles.objectTabs} aria-label="Objects">{sortedReports.map((f,i)=><button className="text-button" key={f.id} aria-pressed={selected?.id===f.id} onClick={()=>{onSelectFinding?.(f.id);setPlay(true);}}>Object {i+1}{f.decision==='unreviewed'?' · undone':f.state!=='ready'?' · pending':''}</button>)}</div>}
    {tab==='results'&&<AsteroidEvidence finding={selected} preview={preview} onChange={onChangeFinding} onUndo={onUndoFinding} analyzing={analyzing} onRetry={onReanalyze?f=>onReanalyze(f,f.excluded_frames??[]):undefined} onFrame={index=>{goToFrame(index);setTab('review');}}/>}
    {tab==='sources'&&<AsteroidSources preview={preview}/>}
    <div className={tab==='frames'?'observation-review':undefined} hidden={tab==='results'||tab==='sources'}><div className={tab==='frames'?'review-layout':styles.review}><div className={tab==='frames'?'review-images':styles.viewer}>
    {!failed && frames.length < preview.total && <AsteroidProgress label="Loading frames" message={`${frames.length} / ${preview.total}`} completed={frames.length} total={preview.total} />}
    {tab==='frames'&&<div className="review-frame-nav"><button className="icon-button" aria-label="Previous frame" disabled={previousListed===undefined} onClick={()=>previousListed!==undefined&&goToFrame(previousListed)}><ArrowLeft /></button><label>Frame <select value={index} onChange={e=>goToFrame(Number(e.target.value))}>{excluded.includes(index)&&<option value={index} disabled>{index+1} · {reviewFrames[index]?.name} (excluded)</option>}{selectedFrames.map(i=><option key={i} value={i}>{i+1} · {reviewFrames[i].name}</option>)}</select></label><button className="icon-button" aria-label="Next frame" disabled={nextListed===undefined} onClick={()=>nextListed!==undefined&&goToFrame(nextListed)}><ArrowRight /></button></div>}
    {tab!=='frames'&&<div className={styles.playback}>
      <button className="secondary-button" disabled={frames.length < 2} aria-label={playing ? "Pause field frames" : "Play field frames"} onClick={() => setPlay(!playing)}>{playing ? <Pause size={17} /> : <Play size={17} />}</button>
      <button className="text-button" disabled={!frames.length} aria-label="Previous field frame" onClick={() => step(-1)}><ArrowLeft size={16} /></button>
      <label className={styles.scrub}><span>{shown ? index + 1 : 0} / {preview.total}</span><input type="range" aria-label="Field frame" disabled={!frames.length} min={0} max={Math.max(preview.total - 1, 0)} value={index} onChange={e => { setPlay(false); setFrame(Number(e.target.value)); }} /></label>
      <button className="text-button" disabled={!frames.length} aria-label="Next field frame" onClick={() => step(1)}><ArrowRight size={16} /></button>
    </div>}
    {tab!=='frames'&&<div className={styles.speed} aria-label="Blink speed">{([[650,"Normal"],[180,"Fast"]] as const).map(([value,label]) => <button className="text-button" key={value} aria-pressed={speed===value} onClick={() => setSpeed(value)}>{label}</button>)}</div>}
    <div className={`${styles.image} ${decision ? styles.marking : ""}`} onClick={event => { const bounds=event.currentTarget.getBoundingClientRect();mark(Math.max(0,Math.min(1,(event.clientX-bounds.left)/bounds.width)),Math.max(0,Math.min(1,(event.clientY-bounds.top)/bounds.height))); }} tabIndex={0} role="group" aria-label={tab==='frames' ? "Field images. Arrow keys browse the frame list; Space toggles the current frame." : decision ? "Mark the moving object. Arrow keys move the crosshair; Enter marks a position." : "Field images. Space to play or pause; arrow keys change frames."}>
      {preview.frames.map(item => <Image unoptimized loading="eager" key={item.index} src={`data:image/png;base64,${item.png}`} alt={`Field exposure ${item.index + 1}, ${item.date_utc} UTC`} width={item.width} height={item.width}
        className={`${styles.frame} ${inverted ? styles.inverted : ""}`} style={{ visibility: shown?.index === item.index ? "visible" : "hidden" }}
        onLoad={() => setLoaded(value => new Set([...value, item.index]))} onError={() => setFailed(true)} />)}
      {decision && <span className={styles.markCursor} style={{left:`${cursor.x*100}%`,top:`${cursor.y*100}%`}} aria-hidden="true">+</span>}
      {shown && positions && !decision && preliminary?.tracks.flatMap(t=>t.marks.filter(m=>m.index===shown.index).map(m=><span key={`suggested:${t.id}`} className={`${styles.marker} ${styles.suggested}`} role="img" aria-label={`Suggested motion ${t.id}`} style={{left:`${m.x*100}%`,top:`${m.y*100}%`}} />))}
      {shown && positions && !decision && reportMarks.filter(m=>m.index===shown.index).map(m=><span key={`object:${m.index}`} className={styles.marker} role="img" aria-label={selected?.measured_marks?.length?`Measured object ${sortedReports.findIndex(f=>f.id===selected.id)+1}`:"Your marked position"} style={{left:`${m.x*100}%`,top:`${m.y*100}%`}} />)}
      {shown && (decision || !selected) && marks.filter(m => m.index === shown.index).map(m => <span key={m.index} className={styles.marker} role="img" aria-label="Your marked position" style={{left:`${m.x*100}%`,top:`${m.y*100}%`}} />)}
      {shown && <span className={styles.orientation}>N ↑ &nbsp; E ←</span>}
      {shown&&excluded.includes(shown.index)&&<span className={styles.excludedBadge}>Excluded from measurement</span>}
      {failed && <span className={styles.imageLoading} role="alert">Could not display the image. Reload this field.</span>}
    </div>
    {tab==='frames'&&<FramePlayback frames={reviewFrames} frameIndices={selectedFrames} index={index} ready={frames.length===preview.total} disabled={reanalyzing||saving} pauseKey={pauseKey} loadFrame={preloaded} onAdvance={setFrame} onFrame={goToFrame} />}
    {shown && <p className={styles.frameTime}>{shown.date_utc.replace("T", " · ")} UTC</p>}
    <div className={styles.displayOptions}><label><input type="checkbox" checked={inverted} onChange={e => setInverted(e.target.checked)} /> Invert</label><label><input type="checkbox" checked={positions} onChange={e=>setPositions(e.target.checked)} /> Positions</label><span>6′ across</span></div>
    {currentSource?.startsWith('https://datalab.noirlab.edu/')&&<a className={styles.sourceLink} href={currentSource} target="_blank" rel="noreferrer">Source FITS · frame {index+1} ↗</a>}
    </div>{tab==='frames'?<FrameReviewList frames={reviewFrames} excluded={excludedPaths} index={index} filter={filter} disabled={reanalyzing||saving} onFilter={value=>{setPauseKey(key=>key+1);setFilter(value);}} onFrame={goToFrame} onExclusions={paths=>{setPauseKey(key=>key+1);setPlay(false);setExclusionDraft({id:selected?.id??'new',values:paths.map(Number)});}} title="Frames" purpose="asteroid measurements" minimumRetained={4} showChecks={false}>
        <p className="review-help">Keep at least four frames. Exclusions apply to this object.</p>
        {changedFrames&&<button className="primary-button" disabled={reanalyzing} onClick={()=>{if(!selected||!onReanalyze)return;setReanalyzing(true);setError('');void onReanalyze(selected,excluded).then(()=>setTab('results')).catch(e=>setError(e instanceof Error?e.message:'Could not reanalyze')).finally(()=>setReanalyzing(false));}}>{reanalyzing?'Saving…':'Apply & reanalyze'}</button>}
        {error && <p className={styles.error} role="alert">{error}</p>}
      </FrameReviewList>:<aside className={styles.assessment}>
      <h2>{activeReports.length?"Another moving object?":"Moving object?"}</h2>
      {checkState?.busy ? <AsteroidProgress label="Motion check" message={checkState.message} /> : <p className={styles.savedDecision} role="status">{preliminary?.state==='ready'?(preliminary.tracks.length?`${preliminary.tracks.length} motion suggestion${preliminary.tracks.length===1?'':'s'}`:"No motion suggested. You can still mark an object."):checkState?.error||""}{!preliminary&&onCheck&&<button className="text-button" onClick={onCheck}>Check motion</button>}</p>}
      {!decision&&!!preliminary?.tracks.length&&<div className={styles.suggestionButtons}>{preliminary.tracks.map(t=><button className="text-button" key={t.id} onClick={()=>{onEngage?.();setDecision('keep');setMarks([t.marks[0],t.marks[t.marks.length-1]]);setFrame(Math.max(0,t.marks[0].index));setPlay(false);}}>Inspect suggestion {t.id}</button>)}</div>}
      {selected&&<button className="secondary-button" onClick={()=>setTab("results")}>View analysis{selected.result?.track?` · ${selected.result.track.observations.length} measured positions`:''} →</button>}
      {decision ? <><p className={styles.markHelp}>{marks.length < 2 ? `Click the object in ${marks.length ? "this second" : "the first"} frame.` : "Two positions marked."}</p>
        <div className="action-row">
        <button className="primary-button" disabled={saving || marks.length < 2} onClick={() => void submit()}>{saving ? "Saving…" : "Send for analysis"}</button>
        <button className="text-button" disabled={saving} onClick={() => {setDecision(null);setMarks([]);setPlay(true);}}>Cancel</button>
        </div>
      </> : <div className={styles.decisions}>
        <button disabled={!onFlag || frames.length !== preview.total || saving} onClick={() => engage("keep")}>Yes</button>
        <button disabled={!onFlag || frames.length !== preview.total || saving} onClick={() => engage("unsure")}>Unsure</button>
        {onNext && <button disabled={saving || frames.length !== preview.total || (busy && !canSkip)} onClick={onNext}>{activeReports.length>0 ? "Next field" : "Nothing spotted"}</button>}
      </div>}
      {!!activeReports.length && <p className={styles.savedDecision} role="status">{activeReports.length} object{activeReports.length===1?"":"s"} flagged.</p>}
      {error && <p className={styles.error} role="alert">{error}</p>}
    </aside>}</div></div>
  </section>;
}
