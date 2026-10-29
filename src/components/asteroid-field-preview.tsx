"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import Image from "next/image";
import { ArrowLeft, ArrowRight, Pause, Play } from "lucide-react";
import type { FieldPreview } from "@/lib/asteroid-pixels";
import styles from "./asteroids.module.css";

const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const subscribe = (update: () => void) => {
  const media = window.matchMedia("(prefers-reduced-motion: reduce)");
  media.addEventListener("change", update);
  return () => media.removeEventListener("change", update);
};

export function AsteroidFieldPreview({ preview, busy, canSkip, onFramesReady, onNext, onBack }: {
  preview: FieldPreview; busy: boolean; canSkip: boolean; onFramesReady: (packetId: string) => void; onNext?: () => void; onBack?: () => void;
}) {
  const [frame, setFrame] = useState(0), [play, setPlay] = useState<boolean | null>(null);
  const [loaded, setLoaded] = useState<Set<number>>(() => new Set());
  const [failed, setFailed] = useState(false);
  const [inverted, setInverted] = useState(false);
  const reduceMotion = useSyncExternalStore(subscribe, reduced, () => true);
  const frames = preview.frames.filter(f => loaded.has(f.index));
  const playing = !failed && frames.length > 1 && (play ?? !reduceMotion);
  const index = frame % Math.max(frames.length, 1), shown = frames[index];
  useEffect(() => {
    if (failed || preview.historical || preview.complete || !preview.total || frames.length !== preview.total) return;
    let second = 0;
    const first = requestAnimationFrame(() => { second = requestAnimationFrame(() => onFramesReady(preview.packetId)); });
    return () => { cancelAnimationFrame(first); cancelAnimationFrame(second); };
  }, [failed, preview.historical, preview.complete, preview.total, preview.packetId, frames.length, onFramesReady]);
  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => { if (!document.hidden) setFrame(value => (value + 1) % frames.length); }, 650);
    return () => window.clearInterval(timer);
  }, [playing, frames.length]);
  const step = (delta: number) => { setPlay(false); setFrame(value => (value + frames.length + delta) % Math.max(frames.length, 1)); };
  return <section className={styles.fieldPreview} aria-label="Archive field preview" data-packet={preview.packetId}>
    <div className={styles.previewHeading}><span>{preview.historical ? "Saved field" : preview.complete ? "Field" : "Field preview"} · {preview.search.date}</span>
      <div>{onNext && <button className="secondary-button" disabled={busy && !canSkip} onClick={onNext} title={preview.complete ? "Load the next field" : "Return this unchecked field to the shared pool without recording a classification"}>{preview.complete ? "Next field" : "Skip field"} <ArrowRight size={15} /></button>}
        {onBack && <button className="secondary-button" onClick={onBack}>Back to current</button>}</div>
    </div>
    <div className={styles.image} tabIndex={0} role="group" aria-label="Field images. Space to play or pause; arrow keys change frames." onKeyDown={event => {
      if (event.target !== event.currentTarget || !frames.length) return;
      if (event.key === " ") { event.preventDefault(); setPlay(!playing); }
      if (event.key === "ArrowLeft") { event.preventDefault(); step(-1); }
      if (event.key === "ArrowRight") { event.preventDefault(); step(1); }
    }}>
      {preview.frames.map(item => <Image unoptimized loading="eager" key={item.index} src={`data:image/png;base64,${item.png}`} alt={`Field exposure ${item.index + 1}, ${item.date_utc} UTC`} width={item.width} height={item.width}
        className={`${styles.frame} ${inverted ? styles.inverted : ""}`} style={{ visibility: shown?.index === item.index ? "visible" : "hidden" }}
        onLoad={() => setLoaded(value => new Set([...value, item.index]))} onError={() => setFailed(true)} />)}
      {shown && <span className={styles.orientation}>N ↑ &nbsp; E ←</span>}
      {failed && <span className={styles.imageLoading} role="alert">Could not display the image. Reload this field.</span>}
    </div>
    <div className={styles.playback}>
      <button className="secondary-button" disabled={frames.length < 2} aria-label={playing ? "Pause field frames" : "Play field frames"} onClick={() => setPlay(!playing)}>{playing ? <Pause size={17} /> : <Play size={17} />}</button>
      <button className="text-button" disabled={!frames.length} aria-label="Previous field frame" onClick={() => step(-1)}><ArrowLeft size={16} /></button>
      <label className={styles.scrub}><span>{shown ? index + 1 : 0} / {frames.length}</span><input type="range" aria-label="Field frame" disabled={!frames.length} min={0} max={Math.max(frames.length - 1, 0)} value={index} onChange={e => { setPlay(false); setFrame(Number(e.target.value)); }} /></label>
      <button className="text-button" disabled={!frames.length} aria-label="Next field frame" onClick={() => step(1)}><ArrowRight size={16} /></button>
    </div>
    {shown && <p className={styles.frameTime}>{shown.date_utc.replace("T", " · ")} UTC</p>}
    <div className={styles.displayOptions}><label><input type="checkbox" checked={inverted} onChange={e => setInverted(e.target.checked)} /> Invert</label><span>6′ across</span></div>
  </section>;
}
