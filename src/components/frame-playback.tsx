"use client";

import { useEffect, useRef, useState } from "react";
import { LoaderCircle, Pause, Play } from "lucide-react";
import type { FramePreview } from "@/lib/frames";
import type { ObservationReview } from "@/lib/reduction-selection";
import { apiErrorMessage } from "@/lib/api-response";

type Seek = { index: number; from: number; pauseKey: number; pointerId: number };

export function FramePlayback({ frames, index, ready, disabled, pauseKey, loadFrame, onAdvance, onFrame }: {
  frames: ObservationReview["frames"]; index: number; ready: boolean; disabled: boolean; pauseKey: number;
  loadFrame: (index: number) => Promise<FramePreview>;
  onAdvance: (index: number, preview: FramePreview | null) => void; onFrame: (index: number) => void;
}) {
  const [session, setSession] = useState<number | null>(null);
  const [speed, setSpeed] = useState<"fast" | "normal">("normal");
  const [prepared, setPrepared] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [seek, setSeek] = useState<Seek | null>(null);
  const pendingSeek = useRef<Seek | null>(null);
  const seeking = seek !== null && seek.from === index && seek.pauseKey === pauseKey && !disabled;
  const timelineIndex = seeking ? seek.index : index;
  const playing = session === pauseKey && !disabled && !seeking;
  const nextIndex = index === frames.length - 1 ? 0 : index + 1;
  const frameDelay = speed === "fast" ? 0 : 500;

  useEffect(() => {
    if (!ready || disabled || seeking || frames.length < 2 || frames[index]?.error || frames[nextIndex]?.error) return;
    let cancelled = false;
    void loadFrame(nextIndex).then(() => { if (!cancelled) setPrepared(nextIndex); }).catch(() => {
      // Playback retries a failed preload and reports the error without skipping it.
    });
    return () => { cancelled = true; };
  }, [ready, disabled, seeking, frames, index, nextIndex, loadFrame]);

  useEffect(() => {
    if (!playing || !ready) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      if (frames[nextIndex].error) {
        setSession(null); onAdvance(nextIndex, null);
        setError(`Playback paused at frame ${nextIndex + 1}: ${frames[nextIndex].error}`);
        return;
      }
      void loadFrame(nextIndex).then((preview) => {
        if (cancelled) return;
        if (nextIndex === frames.length - 1) setSession(null);
        onAdvance(nextIndex, preview);
      }).catch((reason) => {
        if (!cancelled) { setSession(null); setError(`Playback paused. ${apiErrorMessage(reason, `Could not preload frame ${nextIndex + 1}`)}`); }
      });
    }, index === frames.length - 1 ? 0 : frameDelay);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [playing, ready, index, nextIndex, frameDelay, frames, loadFrame, onAdvance]);

  useEffect(() => {
    const pauseWhenHidden = () => {
      if (document.hidden) { setSession(null); pendingSeek.current = null; setSeek(null); }
    };
    document.addEventListener("visibilitychange", pauseWhenHidden);
    return () => document.removeEventListener("visibilitychange", pauseWhenHidden);
  }, []);

  useEffect(() => {
    if (!disabled) return;
    let cancelled = false;
    void Promise.resolve().then(() => {
      if (!cancelled) { setSession(null); pendingSeek.current = null; setSeek(null); }
    });
    return () => { cancelled = true; };
  }, [disabled]);

  const cancelSeek = () => { pendingSeek.current = null; setSeek(null); };

  return <div className="frame-playback" aria-label="Frame playback controls">
    <div className="frame-playback-timeline">
      <button className="secondary-button" aria-label={playing ? "Pause frame playback" : "Play frames"} aria-pressed={playing}
        disabled={disabled || seeking || !ready || frames.length < 2 || Boolean(frames[index]?.error)}
        onClick={() => { setError(""); setSession(playing ? null : pauseKey); }}>
        {playing ? <Pause aria-hidden="true" /> : <Play aria-hidden="true" />}{playing ? "Pause" : "Play"}
      </button>
      <input type="range" aria-label="Frame review timeline" aria-valuetext={`Frame ${timelineIndex + 1} of ${frames.length}`}
        min={0} max={frames.length - 1} step={1} value={timelineIndex} disabled={disabled || frames.length < 2}
        onPointerDown={(event) => {
          if (event.button !== 0 || !event.isPrimary || disabled) return;
          setSession(null); setError("");
          const next = { index, from: index, pauseKey, pointerId: event.pointerId };
          pendingSeek.current = next; setSeek(next);
          event.currentTarget.setPointerCapture(event.pointerId);
        }}
        onChange={(event) => {
          setSession(null); setError("");
          const nextIndex = Number(event.target.value);
          // Keep pointer scrubbing local; only load the frame at release.
          if (pendingSeek.current) {
            const next = { ...pendingSeek.current, index: nextIndex };
            pendingSeek.current = next; setSeek(next);
          } else onFrame(nextIndex);
        }}
        onPointerUp={(event) => {
          const next = pendingSeek.current;
          if (!next || next.pointerId !== event.pointerId) return;
          cancelSeek();
          if (!disabled && next.from === index && next.pauseKey === pauseKey) onFrame(next.index);
        }}
        onPointerCancel={cancelSeek} onLostPointerCapture={cancelSeek} />
      <output aria-label="Playback frame">{timelineIndex + 1} / {frames.length}</output>
    </div>
    <div className="frame-playback-options">
      <label>Speed <select aria-label="Frame playback speed" value={speed} disabled={disabled} onChange={(event) => setSpeed(event.target.value === "fast" ? "fast" : "normal")}>
        <option value="fast">Fast</option>
        <option value="normal">Normal</option>
      </select></label>
      {playing && prepared !== nextIndex && !frames[nextIndex].error && <span role="status"><LoaderCircle className="spin" aria-hidden="true" /> Preloading next frame…</span>}
    </div>
    {error && <p className="field-note field-note--error" role="alert">{error}</p>}
  </div>;
}
