"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import Image from "next/image";
import { ArrowLeft, ArrowRight, Pause, Play } from "lucide-react";
import type { AsteroidFinding, AsteroidMark, AsteroidPreliminary } from "@/lib/asteroids";
import type { FieldPreview } from "@/lib/asteroid-pixels";
import styles from "./asteroids.module.css";

const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const subscribe = (update: () => void) => {
  const media = window.matchMedia("(prefers-reduced-motion: reduce)");
  media.addEventListener("change", update);
  return () => media.removeEventListener("change", update);
};

export function AsteroidFieldPreview({ preview, busy, canSkip, onNext, onBack, onEngage, onFlag, savedMarks, reports = [], preliminary, checking, checkError, onFramesReady, onCheck }: {
  preview: FieldPreview; busy: boolean; canSkip: boolean; onNext?: () => void; onBack?: () => void; onEngage?: () => void; onFlag?: (decision: "keep" | "unsure", marks: AsteroidMark[]) => Promise<void>; savedMarks?: AsteroidMark[]; reports?: AsteroidFinding[]; preliminary?: AsteroidPreliminary | null; checking?: boolean; checkError?: string; onFramesReady?: (preview:FieldPreview)=>void; onCheck?:()=>void;
}) {
  const [frame, setFrame] = useState(0), [play, setPlay] = useState<boolean | null>(null);
  const [loaded, setLoaded] = useState<Set<number>>(() => new Set());
  const [failed, setFailed] = useState(false);
  const [speed, setSpeed] = useState(180), [positions,setPositions]=useState(true);
  const [cursor,setCursor]=useState({x:.5,y:.5});
  const [decision, setDecision] = useState<"keep" | "unsure" | null>(null), [marks, setMarks] = useState<AsteroidMark[]>(savedMarks ?? []);
  const [saving, setSaving] = useState(false), [error, setError] = useState("");
  const [inverted, setInverted] = useState(false);
  const reduceMotion = useSyncExternalStore(subscribe, reduced, () => true);
  const frames = preview.frames.filter(f => loaded.has(f.index));
  const playing = !failed && frames.length > 1 && (play ?? !reduceMotion);
  const index = frame % Math.max(frames.length, 1), shown = frames[index];
  useEffect(()=>{
    if(frames.length!==preview.total||!preview.runId||failed||!onFramesReady)return;
    let second=0;const first=requestAnimationFrame(()=>{second=requestAnimationFrame(()=>onFramesReady(preview));});
    return()=>{cancelAnimationFrame(first);cancelAnimationFrame(second);};
  },[frames.length,preview,failed,onFramesReady]);
  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => { if (!document.hidden) setFrame(value => (value + 1) % frames.length); }, speed);
    return () => window.clearInterval(timer);
  }, [playing, frames.length, speed]);
  const step = (delta: number) => { setPlay(false); setFrame(value => (value + frames.length + delta) % Math.max(frames.length, 1)); };
  const engage = (value: "keep" | "unsure") => { onEngage?.(); setDecision(value); setPlay(false); setFrame(0); setMarks([]); };
  const mark = (x: number, y: number) => {
    if (!decision || !shown || saving) return;
    setCursor({x,y});
    const next = [...marks.filter(m => m.index !== shown.index), { index: shown.index, x, y }]; setMarks(next);
    if(next.length === 1) setFrame(index === frames.length - 1 ? 0 : frames.length - 1);
  };
  const submit = async () => { if(!decision || marks.length < 2 || !onFlag) return; setSaving(true); setError("");
    try { await onFlag(decision, marks); setDecision(null); setMarks([]);setPlay(true); } catch(error) { setError(error instanceof Error ? error.message : "Could not save your flag. Retry."); }
    finally { setSaving(false); }
  };
  return <section className={styles.fieldPreview} aria-label="Archive field preview" data-packet={preview.packetId}>
    <div className={styles.previewHeading}><span>{preview.historical ? "Saved field" : preview.complete ? "Field" : "Field preview"} · {preview.search.date}</span>
      <div>
        {onBack && <button className="secondary-button" onClick={onBack}>Back to current</button>}</div>
    </div>
    <div className={styles.review}><div className={styles.viewer}>
    <div className={styles.playback}>
      <button className="secondary-button" disabled={frames.length < 2} aria-label={playing ? "Pause field frames" : "Play field frames"} onClick={() => setPlay(!playing)}>{playing ? <Pause size={17} /> : <Play size={17} />}</button>
      <button className="text-button" disabled={!frames.length} aria-label="Previous field frame" onClick={() => step(-1)}><ArrowLeft size={16} /></button>
      <label className={styles.scrub}><span>{shown ? index + 1 : 0} / {frames.length}</span><input type="range" aria-label="Field frame" disabled={!frames.length} min={0} max={Math.max(frames.length - 1, 0)} value={index} onChange={e => { setPlay(false); setFrame(Number(e.target.value)); }} /></label>
      <button className="text-button" disabled={!frames.length} aria-label="Next field frame" onClick={() => step(1)}><ArrowRight size={16} /></button>
    </div>
    <div className={styles.speed} aria-label="Blink speed">{([[650,"Slow"],[180,"Fast"]] as const).map(([value,label]) => <button className="text-button" key={value} aria-pressed={speed===value} onClick={() => setSpeed(value)}>{label}</button>)}</div>
    <div className={`${styles.image} ${decision ? styles.marking : ""}`} onClick={event => { const bounds=event.currentTarget.getBoundingClientRect();mark(Math.max(0,Math.min(1,(event.clientX-bounds.left)/bounds.width)),Math.max(0,Math.min(1,(event.clientY-bounds.top)/bounds.height))); }} tabIndex={0} role="group" aria-label={decision ? "Mark the moving object. Arrow keys move the crosshair; Enter marks a position." : "Field images. Space to play or pause; arrow keys change frames."} onKeyDown={event => {
      if (event.target !== event.currentTarget || !frames.length) return;
      if(decision) {
        if(event.key === "Enter" || event.key === " "){event.preventDefault();mark(cursor.x,cursor.y);}
        if(["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"].includes(event.key)){event.preventDefault();setCursor(p=>({x:Math.max(0,Math.min(1,p.x+(event.key==="ArrowRight"?.005:event.key==="ArrowLeft"?-.005:0))),y:Math.max(0,Math.min(1,p.y+(event.key==="ArrowDown"?.005:event.key==="ArrowUp"?-.005:0)))}));}
        return;
      }
      if (event.key === " ") { event.preventDefault(); setPlay(!playing); }
      if (event.key === "ArrowLeft") { event.preventDefault(); step(-1); }
      if (event.key === "ArrowRight") { event.preventDefault(); step(1); }
    }}>
      {preview.frames.map(item => <Image unoptimized loading="eager" key={item.index} src={`data:image/png;base64,${item.png}`} alt={`Field exposure ${item.index + 1}, ${item.date_utc} UTC`} width={item.width} height={item.width}
        className={`${styles.frame} ${inverted ? styles.inverted : ""}`} style={{ visibility: shown?.index === item.index ? "visible" : "hidden" }}
        onLoad={() => setLoaded(value => new Set([...value, item.index]))} onError={() => setFailed(true)} />)}
      {decision && <span className={styles.markCursor} style={{left:`${cursor.x*100}%`,top:`${cursor.y*100}%`}} aria-hidden="true">+</span>}
      {shown && positions && !decision && preliminary?.tracks.flatMap(t=>t.marks.filter(m=>m.index===shown.index).map(m=><span key={`suggested:${t.id}`} className={`${styles.marker} ${styles.suggested}`} role="img" aria-label={`Suggested motion ${t.id}`} style={{left:`${m.x*100}%`,top:`${m.y*100}%`}} />))}
      {shown && positions && !decision && shown.markers?.map(m => <span key={m.id} className={styles.marker} role="img" aria-label="Measured motion position" style={{left:`${m.x*100}%`,top:`${m.y*100}%`,borderColor:m.status === "unmatched" ? "#a2d9c0" : "#e8b96b"}} />)}
      {shown && !decision && reports.flatMap((report,object)=>report.marks.filter(m=>m.index===shown.index).map(m=><span key={`${report.id}:${m.index}`} className={styles.marker} role="img" aria-label={`Flagged object ${object+1}`} style={{left:`${m.x*100}%`,top:`${m.y*100}%`}} />))}
      {shown && (decision || !reports.length) && marks.filter(m => m.index === shown.index).map(m => <span key={m.index} className={styles.marker} role="img" aria-label="Your marked position" style={{left:`${m.x*100}%`,top:`${m.y*100}%`}} />)}
      {shown && <span className={styles.orientation}>N ↑ &nbsp; E ←</span>}
      {failed && <span className={styles.imageLoading} role="alert">Could not display the image. Reload this field.</span>}
    </div>
    {shown && <p className={styles.frameTime}>{shown.date_utc.replace("T", " · ")} UTC</p>}
    <div className={styles.displayOptions}><label><input type="checkbox" checked={inverted} onChange={e => setInverted(e.target.checked)} /> Invert</label><label><input type="checkbox" checked={positions} onChange={e=>setPositions(e.target.checked)} /> Positions</label><span>6′ across</span></div>
    </div><aside className={styles.assessment}>
      <h2>Moving object?</h2>
      <p className={styles.savedDecision} role="status">{checking?"Checking motion…":preliminary?.state==='ready'?(preliminary.tracks.length?`${preliminary.tracks.length} motion suggestion${preliminary.tracks.length===1?'':'s'}`:"No motion suggested. You can still mark an object."):checkError||"Preliminary check pending"}{!checking&&!preliminary&&onCheck&&<> <button className="text-button" onClick={onCheck}>Check motion</button></>}</p>
      {!decision&&!!preliminary?.tracks.length&&<div className={styles.suggestionButtons}>{preliminary.tracks.map(t=><button className="text-button" key={t.id} onClick={()=>{onEngage?.();setDecision('keep');setMarks([t.marks[0],t.marks[t.marks.length-1]]);setFrame(Math.max(0,frames.findIndex(f=>f.index===t.marks[0].index)));setPlay(false);}}>Inspect suggestion {t.id}</button>)}</div>}
      {!!shown?.markers?.length && <p className={styles.savedDecision}>{shown.markers.length} measured track{shown.markers.length===1?"":"s"}{shown.markers.some(m=>m.status==="ambiguous")?" · catalog match uncertain":""}</p>}
      {decision ? <><p className={styles.markHelp}>{marks.length < 2 ? `Click the object in ${marks.length ? "this second" : "the first"} frame.` : "Two positions marked."}</p>
        <div className="action-row">
        <button className="primary-button" disabled={saving || marks.length < 2} onClick={() => void submit()}>{saving ? "Saving…" : "Send for analysis"}</button>
        <button className="text-button" disabled={saving} onClick={() => {setDecision(null);setMarks([]);setPlay(true);}}>Cancel</button>
        </div>
      </> : <div className={styles.decisions}>
        <button disabled={!onFlag || frames.length !== preview.total || saving} onClick={() => engage("keep")}>Yes</button>
        <button disabled={!onFlag || frames.length !== preview.total || saving} onClick={() => engage("unsure")}>Unsure</button>
        {onNext && <button disabled={saving || (busy && !canSkip)} onClick={onNext}>Next field</button>}
      </div>}
      {!!reports.length && <p className={styles.savedDecision} role="status">{reports.length} object{reports.length===1?"":"s"} flagged.</p>}
      {error && <p className={styles.error} role="alert">{error}</p>}
    </aside></div>
  </section>;
}
