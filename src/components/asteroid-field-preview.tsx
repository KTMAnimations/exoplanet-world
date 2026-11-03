"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties } from "react";
import { ArrowLeft, ArrowRight, Pause, Play } from "lucide-react";
import { BLINK_SPEEDS, type AsteroidFinding, type AsteroidMark, type AsteroidPreliminary, type AsteroidDecision, type AsteroidRunView, type AsteroidTarget } from "@/lib/asteroids";
import type { FieldPreview, PixelState } from "@/lib/asteroid-pixels";
import { DEFAULT_FITS_DISPLAY, displayByte, displayLimits, type DisplayStretch, type FitsDisplaySettings } from "@/lib/fits-display";
import { frameReviewIndices } from "@/lib/frame-review";
import { FrameReviewList, ignoresFrameKeys, type FrameReviewFilter } from "./frame-review";
import { AsteroidEvidence, AsteroidSources } from "./asteroid-evidence";
import { objectLabel } from "./asteroid-findings";
import { AsteroidProgress } from "./asteroid-progress";
import { FitsContrast, FitsDisplayToolbar } from "./fits-frame-viewer";
import styles from "./asteroids.module.css";
import speedStyles from "./playback-speed.module.css";

const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const subscribe = (update: () => void) => {
  const media = window.matchMedia("(prefers-reduced-motion: reduce)");
  media.addEventListener("change", update);
  return () => media.removeEventListener("change", update);
};

const markPath = (f: AsteroidFinding) => f.measured_marks?.length ? f.measured_marks : f.marks;
// About 4″ on the 6′ preview: a suggestion this close at shared frames is a flagged object.
const sameMotion = (a: AsteroidMark[], b: AsteroidMark[]) => {
  const shared = a.flatMap(m => { const n = b.find(item => item.index === m.index); return n ? [Math.hypot(m.x - n.x, m.y - n.y)] : []; });
  return shared.length >= 2 && shared.every(distance => distance <= .012);
};

type FieldFrame = FieldPreview["frames"][number];

// One histogram over a whole sequence: 128 bins across the frames' combined range.
export function frameHistogram(frames: Pick<FieldFrame, "minimum" | "maximum" | "values">[]) {
  if (!frames.length) return null;
  const minimum = Math.min(...frames.map(f => f.minimum)), maximum = Math.max(...frames.map(f => f.maximum)), span = maximum - minimum || 1;
  const counts = new Array<number>(128).fill(0); let sum = 0, count = 0;
  for (const f of frames) {
    const occurrences = new Uint32Array(65536), step = (f.maximum - f.minimum) / 65534;
    for (let i = 0; i < f.values.length; i++) occurrences[f.values[i]]++;
    for (let q = 1; q < 65536; q++) { const n = occurrences[q]; if (!n) continue; const value = f.minimum + (q - 1) * step; counts[Math.min(127, Math.floor((value - minimum) / span * 128))] += n; sum += value * n; count += n; }
  }
  return { minimum, maximum, counts, mean: count ? sum / count : minimum };
}

// 16-bit steps map to grey through one table per frame; 0 marks no data.
export function FieldFrameCanvas({ frame, limits, stretch = "linear", label, className, style }: { frame: Pick<FieldFrame, "width" | "minimum" | "maximum" | "values">; limits: [number, number]; stretch?: DisplayStretch; label: string; className: string; style: CSSProperties }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [black, white] = limits;
  useLayoutEffect(() => {
    const context = canvas.current?.getContext("2d");
    if (!context) return;
    const step = (frame.maximum - frame.minimum) / 65534, table = new Uint8Array(65536);
    for (let q = 1; q < 65536; q++) table[q] = displayByte(frame.minimum + (q - 1) * step, black, white, stretch, false);
    const image = context.createImageData(frame.width, frame.width), rgba = new Uint32Array(image.data.buffer);
    for (let i = 0; i < frame.values.length; i++) { const grey = table[frame.values[i]]; rgba[i] = 0xff000000 | grey << 16 | grey << 8 | grey; }
    context.putImageData(image, 0, 0);
  }, [frame, black, white, stretch]);
  return <canvas ref={canvas} width={frame.width} height={frame.width} role="img" aria-label={label} className={className} style={style} />;
}

export function AsteroidFieldPreview({ preview, tab, onTabChange: setTab, analyzing, busy, canSkip, onNext, onBack, onEngage, onFlag, savedMarks, reports = [], selectedFindingId, onSelectFinding, onReanalyze, onChangeFinding, onUndoFinding, preliminary, checkState, onFramesReady, onCheck, targets = [] }: {
  tab:AsteroidRunView; onTabChange:(tab:AsteroidRunView)=>void; analyzing?:boolean;
  preview: FieldPreview; busy: boolean; canSkip: boolean; onNext?: () => void; onBack?: () => void; onEngage?: () => void; onFlag?: (decision: "keep" | "unsure", marks: AsteroidMark[], excluded: number[], target?: string) => Promise<void>; targets?: AsteroidTarget[]; savedMarks?: AsteroidMark[]; reports?: AsteroidFinding[]; selectedFindingId?:string|null; onSelectFinding?:(id:string)=>void; onReanalyze?:(finding:AsteroidFinding,excluded:number[])=>Promise<void>; onChangeFinding?:(finding:AsteroidFinding,decision:AsteroidDecision)=>Promise<void>; onUndoFinding?:(finding:AsteroidFinding)=>Promise<void>; preliminary?: AsteroidPreliminary | null; checkState?: PixelState; onFramesReady?: (preview:FieldPreview)=>void; onCheck?:()=>void;
}) {
  const [filter,setFilter]=useState<FrameReviewFilter>("selected");
  // Undone, rejected and repeated flags are not separate objects.
  const objects=[...reports].filter(f=>(f.decision==='keep'||f.decision==='unsure')&&!f.duplicate_of).sort((a,b)=>(a.created_at??a.updated_at).localeCompare(b.created_at??b.updated_at)||a.id.localeCompare(b.id));
  const selected=reports.find(f=>f.id===selectedFindingId)??objects[0];
  const suggestions=preliminary?.tracks.filter(t=>!objects.some(f=>sameMotion(t.marks,markPath(f))))??[];
  const [exclusionDraft,setExclusionDraft]=useState<{id:string;values:number[]}|null>(null);
  const excluded=exclusionDraft?.id===(selected?.id??"new")?exclusionDraft.values:selected?.excluded_frames??[];
  const changedFrames=!!selected&&JSON.stringify([...excluded].sort())!==JSON.stringify([...(selected.excluded_frames??[])].sort());
  const [reanalyzing,setReanalyzing]=useState(false);
  const [frame, setFrame] = useState(0), [play, setPlay] = useState<boolean | null>(null);
  const [speed, setSpeed] = useState(180), [positions,setPositions]=useState(true);
  // The marking crosshair is for keyboard marking; pointer users already have one.
  const [cursor,setCursor]=useState({x:.5,y:.5}),[keyboardCursor,setKeyboardCursor]=useState(false);
  const [decision, setDecision] = useState<"keep" | "unsure" | null>(null), [marks, setMarks] = useState<AsteroidMark[]>(savedMarks ?? []), [target, setTarget] = useState<AsteroidTarget | null>(null);
  const [saving, setSaving] = useState(false), [error, setError] = useState("");
  // Levels, scale and inversion come from the exoplanet viewer's toolbar; "fixed" applies one setting to every frame.
  const [display, setDisplay] = useState<FitsDisplaySettings>(DEFAULT_FITS_DISPLAY), [levelError, setLevelError] = useState("");
  const inverted = display.inverted;
  const changeDisplay = (changes: Partial<FitsDisplaySettings>) => { setDisplay(current => ({ ...current, ...changes })); setLevelError(""); };
  const reduceMotion = useSyncExternalStore(subscribe, reduced, () => true);
  const frames = preview.frames;
  const included=frames.filter(f=>!excluded.includes(f.index));
  const includedSequence=included.map(f=>f.index).join(",");
  const playing = included.length > 1 && (play ?? !reduceMotion) && tab==='review';
  const shown=frames.find(f=>f.index===frame&&(!playing||!excluded.includes(f.index)))??included[0]??frames[0];
  const index=shown?.index??0;
  const position=included.findIndex(f=>f.index===index);
  const currentSource=shown?.source?.products.image?.url;
  const goToFrame=(index:number)=>{setFrame(index);setPlay(false);};
  const reviewFrames=(preview.rows??Array.from({length:preview.total},()=>({obs_id:"",date_obs:undefined}))).map((row,i)=>({path:String(i),name:row.obs_id||`Exposure ${i+1}`,width:768,height:768,observed_at:row.date_obs??preview.frames.find(f=>f.index===i)?.date_utc??null,error:null}));
  const excludedPaths=excluded.map(String);
  const listed=frameReviewIndices(reviewFrames,undefined,excludedPaths,filter==='all'?'selected':filter);
  const selectedFrames=reviewFrames.flatMap((_,i)=>excluded.includes(i)?[]:[i]);
  const previousListed=listed.findLast(i=>i<index),nextListed=listed.find(i=>i>index);
  useEffect(()=>{
    if(tab!=='review'||frames.length!==preview.total||!preview.runId||!onFramesReady)return;
    let second=0;const first=requestAnimationFrame(()=>{second=requestAnimationFrame(()=>onFramesReady(preview));});
    return()=>{cancelAnimationFrame(first);cancelAnimationFrame(second);};
  },[tab,frames.length,preview,onFramesReady]);
  // One histogram for the whole field, so it stays still while frames blink.
  const field=useMemo(()=>{
    if(!preview.total||preview.frames.length!==preview.total)return null;
    return frameHistogram(preview.frames);
  },[preview.frames,preview.total]);
  const editLevels=(next:[number,number])=>{
    if(!next.every(Number.isFinite)||next[0]>=next[1]){setLevelError("Black must be lower than white.");return false;}
    changeDisplay({ mode: "fixed", limits: next });return true;
  };
  useEffect(() => {
    if (!playing) return;
    const indices=includedSequence.split(",").map(Number);
    const timer = window.setInterval(() => { if (!document.hidden) setFrame(value => indices[(indices.indexOf(value)+1)%indices.length]); }, speed);
    return () => window.clearInterval(timer);
  }, [playing, includedSequence, speed]);
  const engage = (value: "keep" | "unsure", aim: AsteroidTarget | null = null) => { onEngage?.(); setDecision(value); setTarget(aim); setKeyboardCursor(false); setPlay(false); setFrame(aim?.marks.find(m => included.some(f => f.index === m.index))?.index ?? included[0]?.index ?? 0); setMarks([]); };
  // Predicted known asteroids whose path is not already a flagged object; the poorly known ones are listed first.
  const predictions = targets.filter(t => !objects.some(f => sameMotion(t.marks, markPath(f))));
  const radiusPercent = (t: AsteroidTarget) => Math.max(1.5, Math.min(30, ((t.uncertainty_arcsec ?? 0) + 3) / 360 * 100));
  const mark = (x: number, y: number) => {
    if (!decision || !shown || saving || excluded.includes(shown.index)) return;
    setCursor({x,y});
    const next = [...marks.filter(m => m.index !== shown.index), { index: shown.index, x, y }]; setMarks(next);
    if(next.length === 1) setFrame(shown.index === included.at(-1)?.index ? included[0].index : included.at(-1)!.index);
  };
  // The frame list owns arrow and Space keys, as in reductions; marking borrows them.
  useEffect(() => {
    if (tab !== "review" || !decision) return;
    const keys = (event: KeyboardEvent) => {
      if (!["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"," ","Enter"].includes(event.key) || ignoresFrameKeys(event) || !frames.length) return;
      if (event.key === " " || event.key === "Enter") {
        if (event.target instanceof Element && event.target.closest("button, a, summary")) return;
        event.preventDefault(); setKeyboardCursor(true); mark(cursor.x, cursor.y); return;
      }
      event.preventDefault(); setKeyboardCursor(true);
      setCursor(p => ({ x: Math.max(0, Math.min(1, p.x + (event.key === "ArrowRight" ? .005 : event.key === "ArrowLeft" ? -.005 : 0))), y: Math.max(0, Math.min(1, p.y + (event.key === "ArrowDown" ? .005 : event.key === "ArrowUp" ? -.005 : 0))) }));
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  });
  const submit = async () => { if(!decision || marks.length < 2 || !onFlag) return; setSaving(true); setError("");
    try { await onFlag(decision, marks, excluded, target?.id); setDecision(null); setTarget(null); setMarks([]);setPlay(true); } catch(error) { setError(error instanceof Error ? error.message : "Could not save your flag. Retry."); }
    finally { setSaving(false); }
  };
  return <section className={styles.fieldPreview} aria-label="Archive field preview" data-packet={preview.packetId}>
    <div className={styles.runHeading}><div><h2>{preview.search.date} · {preview.search.ra.toFixed(3)}°, {preview.search.dec.toFixed(3)}°</h2><p className={styles.savedDecision}>DECam · <a href="https://astroarchive.noirlab.edu/" target="_blank" rel="noreferrer">NOIRLab archive ↗</a> · {preview.total} exposures</p></div>{onBack&&<button className="text-button" onClick={onBack}>Back to current</button>}</div>
    <div className="record-tabs" role="group" aria-label="Run views">{([['review','Review'],['results','Results'],['sources','Sources']] as const).map(([value,label])=><button key={value} className={tab===value?'active':''} aria-pressed={tab===value} onClick={()=>setTab(value)}>{label}{value==='results'&&objects.length?` · ${objects.length}`:''}</button>)}</div>
    {!!objects.length&&<div className={styles.objectTabs} aria-label="Objects">{objects.map((f,i)=><button className="text-button" key={f.id} aria-pressed={selected?.id===f.id} onClick={()=>{onSelectFinding?.(f.id);setPlay(true);}}>{objectLabel(f,i)}{f.state!=='ready'?' · pending':''}</button>)}</div>}
    {tab==='results'&&<AsteroidEvidence finding={selected} preview={preview} onChange={onChangeFinding} onUndo={onUndoFinding} analyzing={analyzing} onRetry={onReanalyze?f=>onReanalyze(f,f.excluded_frames??[]):undefined} onFrame={index=>{goToFrame(index);setTab('review');}}/>}
    {tab==='sources'&&<AsteroidSources preview={preview}/>}
    <div className="observation-review" hidden={tab!=='review'}><div className="review-layout"><div className="review-images">
    {frames.length < preview.total && <AsteroidProgress compact label="Loading frames" completed={frames.length} total={preview.total} />}
    <div className="review-frame-nav"><button className="icon-button" aria-label="Previous frame" disabled={previousListed===undefined||!!decision} onClick={()=>previousListed!==undefined&&goToFrame(previousListed)}><ArrowLeft /></button><label>Frame <select value={index} disabled={!!decision} onChange={e=>goToFrame(Number(e.target.value))}>{excluded.includes(index)&&<option value={index} disabled>{index+1} · {reviewFrames[index]?.name} (excluded)</option>}{selectedFrames.map(i=><option key={i} value={i}>{i+1} · {reviewFrames[i].name}</option>)}</select></label><button className="icon-button" aria-label="Next frame" disabled={nextListed===undefined||!!decision} onClick={()=>nextListed!==undefined&&goToFrame(nextListed)}><ArrowRight /></button></div>
    {shown && <div className={`fits-viewer ${styles.toolbar}`}><FitsDisplayToolbar display={display} onChange={changeDisplay} black={displayLimits(display, shown)[0]} white={displayLimits(display, shown)[1]} disabled={false} onManual={() => editLevels(displayLimits(display, shown))} /></div>}
    <div className={`${styles.image} ${decision ? styles.marking : ""}`} onClick={event => { const bounds=event.currentTarget.getBoundingClientRect();mark(Math.max(0,Math.min(1,(event.clientX-bounds.left)/bounds.width)),Math.max(0,Math.min(1,(event.clientY-bounds.top)/bounds.height))); }} tabIndex={0} role="group" aria-label={decision ? "Mark the moving object. Arrow keys move the crosshair; Enter marks a position." : "Field images. Arrow keys browse frames; Space toggles the current frame."}>
      {preview.frames.map(item => <FieldFrameCanvas key={item.index} frame={item} limits={displayLimits(display, item)} stretch={display.stretch} label={`Field exposure ${item.index + 1}, ${item.date_utc} UTC`}
        className={`${styles.frame} ${inverted ? styles.inverted : ""}`} style={{ visibility: shown?.index === item.index ? "visible" : "hidden" }} />)}
      {decision && keyboardCursor && <span className={styles.markCursor} style={{left:`${cursor.x*100}%`,top:`${cursor.y*100}%`}} aria-hidden="true">+</span>}
      {shown && positions && (!decision || target) && predictions.filter(t => !target || t.id === target.id).flatMap(t => t.marks.filter(m => m.index === shown.index).map(m => <span key={`target:${t.id}`} className={`${styles.marker} ${styles.target}`} role="img" aria-label={`Predicted ${t.name}`} style={{ left: `${m.x * 100}%`, top: `${m.y * 100}%`, width: `${radiusPercent(t) * 2}%`, height: `${radiusPercent(t) * 2}%` }}><span className={`${styles.markerLabel}${m.x > .7 ? ` ${styles.markerLabelLeft}` : ""}`} aria-hidden="true">{t.name}</span></span>))}
      {shown && positions && !decision && suggestions.flatMap(t=>t.marks.filter(m=>m.index===shown.index).map(m=><span key={`suggested:${t.id}`} className={`${styles.marker} ${styles.suggested}`} role="img" aria-label={`Suggested motion ${t.id}`} style={{left:`${m.x*100}%`,top:`${m.y*100}%`}} />))}
      {shown && positions && objects.flatMap((f,i)=>markPath(f).filter(m=>m.index===shown.index).map(m=><span key={`object:${f.id}`} className={`${styles.marker}${f.id===selected?.id?` ${styles.selectedMarker}`:''}`} role="img" aria-label={objectLabel(f,i)} style={{left:`${m.x*100}%`,top:`${m.y*100}%`}}><span className={`${styles.markerLabel}${m.x>.5?` ${styles.markerLabelLeft}`:''}`} aria-hidden="true">{objectLabel(f,i)}</span></span>))}
      {shown && (decision || !selected) && marks.filter(m => m.index === shown.index).map(m => <span key={m.index} className={styles.marker} role="img" aria-label="Your marked position" style={{left:`${m.x*100}%`,top:`${m.y*100}%`}} />)}
      {shown && <span className={styles.orientation}>N ↑ &nbsp; E ←</span>}
      {shown&&excluded.includes(shown.index)&&<span className={styles.excludedBadge}>Excluded from measurement</span>}
    </div>
    <div className="frame-playback" aria-label="Frame playback controls">
      <div className="frame-playback-timeline">
        <button className="secondary-button" disabled={included.length < 2 || !!decision} aria-label={playing ? "Pause field frames" : "Play field frames"} aria-pressed={playing} onClick={() => setPlay(!playing)}>{playing ? <Pause aria-hidden="true" /> : <Play aria-hidden="true" />}{playing ? "Pause" : "Play"}</button>
        <input type="range" aria-label="Field frame" min={0} max={Math.max(0, included.length - 1)} step={1} value={Math.max(0, position)} disabled={included.length < 2 || !!decision} onChange={e => { const next = included[Number(e.target.value)]; if (next) goToFrame(next.index); }} />
        <output aria-label="Playback frame">{position >= 0 ? `${position + 1} / ${included.length}` : `Frame ${index + 1} excluded`}</output>
      </div>
      <div className="frame-playback-options">
        <div className={speedStyles.buttons} role="group" aria-label="Blink speed">{BLINK_SPEEDS.map(([value,label]) => <button type="button" className="text-button" key={value} aria-pressed={speed===value} onClick={() => setSpeed(value)}>{label}</button>)}</div>
        {shown && <span>{shown.date_utc.replace("T", " · ")} UTC</span>}
      </div>
    </div>
    <div className={styles.displayOptions}><label><input type="checkbox" checked={positions} onChange={e=>setPositions(e.target.checked)} /> Positions</label><span>6′ across</span></div>
    {field&&shown&&<div className="fits-viewer"><FitsContrast minimum={field.minimum} maximum={field.maximum} counts={field.counts} mean={field.mean}
      black={displayLimits(display, shown)[0]} white={displayLimits(display, shown)[1]} inverted={inverted} disabled={false} onEdit={editLevels} error={levelError} /></div>}
    {currentSource?.startsWith('https://datalab.noirlab.edu/')&&<a className={styles.sourceLink} href={currentSource} target="_blank" rel="noreferrer">Source FITS · frame {index+1} ↗</a>}
    </div><div className={styles.reviewSide}><section className={styles.assessment} aria-label="Classification">
      <h2>{objects.length?"Another moving object?":"Moving object?"}</h2>
      {checkState?.busy ? <AsteroidProgress compact label="Motion check" message={checkState.message} /> : <p className={styles.savedDecision} role="status">{preliminary?.state==='ready'?(suggestions.length?`${suggestions.length} motion suggestion${suggestions.length===1?'':'s'}`:objects.length?"No new motion suggested.":"No motion suggested. You can still mark an object."):checkState?.error||""}{!preliminary&&onCheck&&<button className="text-button" onClick={onCheck}>Check motion</button>}</p>}
      {!decision&&!!suggestions.length&&<div className={styles.suggestionButtons}>{suggestions.map(t=><button className="text-button" key={t.id} onClick={()=>{onEngage?.();setDecision('keep');setKeyboardCursor(false);setMarks([t.marks[0],t.marks[t.marks.length-1]]);setFrame(Math.max(0,t.marks[0].index));setPlay(false);}}>Inspect suggestion {t.id}</button>)}</div>}
      {!decision&&!!predictions.length&&<div className={styles.predictions}><h3>Known asteroids predicted here</h3>{predictions.slice(0, 8).map(t => <div key={t.id}><span>{t.name}{t.magnitude != null ? ` · V ${t.magnitude.toFixed(1)}` : ""}{t.uncertainty_arcsec != null ? ` · ±${t.uncertainty_arcsec < 10 ? t.uncertainty_arcsec.toFixed(1) : Math.round(t.uncertainty_arcsec)}″` : ""}{t.worth_measuring ? " · orbit worth improving" : ""}</span><button className="text-button" disabled={!onFlag || frames.length !== preview.total || saving} onClick={() => engage("keep", t)}>Mark</button></div>)}</div>}
      {decision ? <><p className={styles.markHelp}>{marks.length < 2 ? `Click ${target ? target.name : "the object"} in ${marks.length ? "this second" : "the first"} frame.` : "Two positions marked."}</p>
        <div className="action-row">
        <button className="primary-button" disabled={saving || marks.length < 2} onClick={() => void submit()}>{saving ? "Saving…" : "Send for analysis"}</button>
        <button className="text-button" disabled={saving} onClick={() => {setDecision(null);setTarget(null);setMarks([]);setPlay(true);}}>Cancel</button>
        </div>
      </> : <div className={styles.decisions}>
        {/* Marked objects save as Yes; Results changes them to No or Unsure. */}
        <button disabled={!onFlag || frames.length !== preview.total || saving} onClick={() => engage("keep")}>{suggestions.length || objects.length ? "Mark another object" : "Mark an object"}</button>
        {onNext && <button disabled={saving || frames.length !== preview.total || (busy && !canSkip)} onClick={onNext}>Next field</button>}
      </div>}
      {error && <p className={styles.error} role="alert">{error}</p>}
    </section><FrameReviewList frames={reviewFrames} excluded={excludedPaths} index={index} filter={filter} disabled={reanalyzing||saving||!!decision} keyboardShortcuts={!decision} onFilter={value=>{setPlay(false);setFilter(value);}} onFrame={goToFrame} onExclusions={paths=>{setPlay(false);setExclusionDraft({id:selected?.id??'new',values:paths.map(Number)});}} title="Frames" purpose="asteroid measurements" minimumRetained={4} showChecks={false}>
        <p className="review-help">Keep at least four frames. {selected?`Exclusions apply to ${objectLabel(selected,objects.indexOf(selected))}.`:"Exclusions apply to the next object you mark."}</p>
        {changedFrames&&<button className="primary-button" disabled={reanalyzing} onClick={()=>{if(!selected||!onReanalyze)return;setReanalyzing(true);setError('');void onReanalyze(selected,excluded).then(()=>setTab('results')).catch(e=>setError(e instanceof Error?e.message:'Could not reanalyze')).finally(()=>setReanalyzing(false));}}>{reanalyzing?'Saving…':'Apply & reanalyze'}</button>}
      </FrameReviewList></div></div></div>
  </section>;
}
