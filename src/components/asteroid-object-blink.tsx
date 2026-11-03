"use client";
import { useEffect, useState, useSyncExternalStore } from "react";
import { Pause, Play } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { BLINK_SPEEDS, type AsteroidObjectMember } from "@/lib/asteroids";
import { objectPosition } from "@/lib/asteroid-marks";
import { AsteroidPixels, type FieldPreview, type PixelState } from "@/lib/asteroid-pixels";
import { FieldFrameCanvas } from "./asteroid-field-preview";
import { AsteroidProgress } from "./asteroid-progress";
import styles from "./asteroids.module.css";

const motionQuery = "(prefers-reduced-motion: reduce)";
const subscribe = (update: () => void) => { const media = window.matchMedia(motionQuery); media.addEventListener("change", update); return () => media.removeEventListener("change", update); };
const reduced = () => window.matchMedia(motionQuery).matches;

// The run's frames, blinked with a circle at the object's position on each frame.
export function AsteroidObjectBlink({ member }: { member: AsteroidObjectMember }) {
  const [preview, setPreview] = useState<FieldPreview | null>(null), [state, setState] = useState<PixelState>({ busy: true, message: "Loading images…" });
  const [frame, setFrame] = useState(0), [play, setPlay] = useState<boolean | null>(null), [speed, setSpeed] = useState<number>(BLINK_SPEEDS[0][0]);
  const reduceMotion = useSyncExternalStore(subscribe, reduced, () => true);
  const { run_id: runId, finding_id: findingId } = member;
  useEffect(() => {
    if (!runId) return;  // ZTF measurements have no run to blink.
    let active = true;
    const queue = new AsteroidPixels(next => { if (active) setState(next); }, () => {}, { preview: value => { if (active) setPreview(value); } });
    void fetch(`/api/asteroids/runs/${encodeURIComponent(runId)}/open`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ finding_id: findingId ?? null }), cache: "no-store" })
      .then(response => readApiResponse<{ job_id: string; packet_id: string }>(response, "Could not load images"))
      .then(opened => { if (active) return queue.view(opened.job_id, opened.packet_id); })
      .catch(error => { if (active) setState({ busy: false, message: "", error: apiErrorMessage(error, "Could not load images") }); });
    return () => { active = false; queue.dispose(); };
  }, [runId, findingId]);
  const frames = preview?.frames ?? [];
  const complete = !!preview && frames.length > 0 && frames.length === preview.total;
  const playing = complete && frames.length > 1 && (play ?? !reduceMotion);
  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => { if (!document.hidden) setFrame(value => (value + 1) % frames.length); }, speed);
    return () => window.clearInterval(timer);
  }, [playing, frames.length, speed]);
  const current = Math.min(frame, Math.max(0, frames.length - 1));
  const shown = frames[current];
  const position = complete && shown ? objectPosition(member.marks ?? [], frames, shown.index) : null;
  const step = (change: number) => { setPlay(false); setFrame((current + frames.length + change) % frames.length); };
  if (state.error) return <p className={styles.error} role="alert">{state.error}</p>;
  return <div className={styles.objectViewer}>
    <div className={styles.image} tabIndex={0} role="group" aria-label="Object images. Space plays or pauses; left and right arrows change frames."
      onKeyDown={event => { if (!complete || event.target !== event.currentTarget) return; if (event.key === " ") { event.preventDefault(); setPlay(!playing); } if (event.key === "ArrowLeft") { event.preventDefault(); step(-1); } if (event.key === "ArrowRight") { event.preventDefault(); step(1); } }}>
      {frames.map(item => <FieldFrameCanvas key={item.index} frame={item} limits={item.auto_limits} label={`Exposure ${item.index + 1}, ${item.date_utc} UTC`} className={styles.frame} style={{ visibility: complete && shown?.index === item.index ? "visible" : "hidden" }} />)}
      {position && <span className={styles.marker} role="img" aria-label="Object position" style={{ left: `${position.x * 100}%`, top: `${position.y * 100}%` }} />}
      {complete && <span className={styles.orientation}>N ↑ &nbsp; E ←</span>}
      {!complete && <span className={styles.imageLoading} role="status">{preview ? `Loading images ${frames.length} / ${preview.total}` : state.message || "Loading images…"}</span>}
    </div>
    {!complete && preview && <AsteroidProgress label="Loading frames" message={`${frames.length} / ${preview.total}`} completed={frames.length} total={preview.total} />}
    <div className={styles.playback}>
      <button className="secondary-button" disabled={!complete} aria-label={playing ? "Pause frames" : "Play frames"} onClick={() => setPlay(!playing)}>{playing ? <Pause size={17} /> : <Play size={17} />}</button>
      <label className={styles.scrub}><span>{frames.length ? current + 1 : 0} / {preview?.total ?? 0}</span><input type="range" disabled={!complete} aria-label="Exposure frame" min={0} max={Math.max(0, frames.length - 1)} value={current} onChange={event => { setPlay(false); setFrame(Number(event.target.value)); }} /></label>
    </div>
    <div className={styles.speed} role="group" aria-label="Blink speed">{BLINK_SPEEDS.map(([value, label]) => <button type="button" className="text-button" key={value} aria-pressed={speed === value} onClick={() => setSpeed(value)}>{label}</button>)}</div>
    {shown && <p className={styles.frameTime}>{shown.date_utc.replace("T", " · ")} UTC</p>}
  </div>;
}
