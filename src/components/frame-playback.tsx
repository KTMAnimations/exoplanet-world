"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { LoaderCircle, Pause, Play } from "lucide-react";
import type { FramePreview } from "@/lib/frames";
import type { ObservationReview } from "@/lib/reduction-selection";
import { allFramePreloadIndices } from "@/lib/frame-preview-cache";
import { apiErrorMessage } from "@/lib/api-response";
import styles from "./playback-speed.module.css";

export function FramePlayback({ frames, frameIndices, index, ready, disabled, pauseKey, preloadable, loadFrame, onAdvance, onFrame, onPlayingChange, onPreloadSettled }: {
  frames: ObservationReview["frames"]; index: number; ready: boolean; disabled: boolean; pauseKey: number;
  frameIndices?: number[];
  preloadable?: Record<string, unknown>;
  loadFrame: (index: number) => Promise<FramePreview>;
  onAdvance: (index: number, preview: FramePreview | null) => void; onFrame: (index: number) => void;
  onPlayingChange?: (playing: boolean) => void;
  onPreloadSettled?: (settled: boolean) => void;
}) {
  const [session, setSession] = useState<number | null>(null);
  const [speed, setSpeed] = useState<"fast" | "normal">("normal");
  const buffer = useMemo(() => ({ loader: loadFrame, frames: new Set<number>(), pending: new Set<number>(), failed: new Set<number>() }), [loadFrame]);
  const [, refreshBuffer] = useState(0);
  const [preloadAttempt, setPreloadAttempt] = useState(0);
  const [error, setError] = useState("");
  const preloading = useRef(0);
  const pump = useRef<() => void>(() => {});
  const indices = useMemo(() => frameIndices ?? frames.map((_, i) => i), [frameIndices, frames]);
  const position = indices.indexOf(index);
  // Excluded frames can still be inspected explicitly from the review list.
  const anchor = position >= 0 ? position : indices.findLastIndex(i => i < index);
  const nextIndex = indices[anchor + 1] ?? indices[0];
  const lastIndex = indices.at(-1);
  const playing = session === pauseKey && !disabled;
  // Normal shows eight frames a second; Fast shows each frame as soon as it is ready.
  const frameDelay = speed === "fast" ? 0 : 125;
  const loadableIndices = indices.filter(i => !frames[i].error);
  const loadedCount = loadableIndices.filter(i => buffer.frames.has(i)).length;
  const failedCount = loadableIndices.filter(i => buffer.failed.has(i)).length;
  const allReady = loadedCount === loadableIndices.length;
  const settled = ready && !disabled && (indices.length < 2 || loadedCount + failedCount === loadableIndices.length);
  useEffect(() => {
    onPreloadSettled?.(settled);
    return () => onPreloadSettled?.(false);
  }, [settled, onPreloadSettled]);

  useEffect(() => {
    onPlayingChange?.(playing);
    return () => onPlayingChange?.(false);
  }, [playing, onPlayingChange]);

  useEffect(() => {
    if (!ready || disabled || indices.length < 2 || position >= 0 && frames[index]?.error) return;
    let cancelled = false;
    if (buffer.frames.size === frames.length) return;
    const queue = allFramePreloadIndices(anchor, indices.length).map(i => indices[i])
      .filter(i => !buffer.frames.has(i) && !buffer.pending.has(i) && !buffer.failed.has(i) && !frames[i].error && (!preloadable || preloadable[frames[i].path]));
    const preload = () => {
      while (!cancelled && preloading.current < 2 && queue.length) {
        const next = queue.shift()!;
        buffer.pending.add(next);
        preloading.current++;
        void loadFrame(next).then(() => {
          buffer.frames.add(next);
        }).catch(reason => {
          // Playback retries a missing preview when it reaches that frame.
          if (reason?.name !== "AbortError") buffer.failed.add(next);
        }).finally(() => {
          buffer.pending.delete(next);
          preloading.current--;
          refreshBuffer(value => value + 1);
          pump.current();
        });
      }
    };
    // Keep background work bounded so the selected frame has network capacity.
    pump.current = preload; preload();
    return () => { cancelled = true; pump.current = () => {}; };
  }, [ready, disabled, frames, indices, position, anchor, index, preloadable, loadFrame, buffer, preloadAttempt]);

  useEffect(() => {
    if (!playing || !ready || nextIndex === undefined || indices.length < 2) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      if (frames[nextIndex].error) {
        setSession(null); onAdvance(nextIndex, null);
        setError(`Playback paused at frame ${nextIndex + 1}: ${frames[nextIndex].error}`);
        return;
      }
      void loadFrame(nextIndex).then((preview) => {
        if (cancelled) return;
        buffer.failed.delete(nextIndex); buffer.frames.add(nextIndex);
        if (nextIndex === lastIndex) setSession(null);
        onAdvance(nextIndex, preview);
      }).catch((reason) => {
        if (!cancelled) { setSession(null); setError(`Playback paused. ${apiErrorMessage(reason, `Could not preload frame ${nextIndex + 1}`)}`); }
      });
    }, index === lastIndex ? 0 : frameDelay);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [playing, ready, index, nextIndex, lastIndex, indices, frameDelay, frames, loadFrame, onAdvance, buffer]);

  useEffect(() => {
    const pauseWhenHidden = () => {
      if (document.hidden) { setSession(null); }
    };
    document.addEventListener("visibilitychange", pauseWhenHidden);
    return () => document.removeEventListener("visibilitychange", pauseWhenHidden);
  }, []);

  useEffect(() => {
    if (!disabled) return;
    let cancelled = false;
    void Promise.resolve().then(() => {
      if (!cancelled) { setSession(null); }
    });
    return () => { cancelled = true; };
  }, [disabled]);

  return <div className="frame-playback" aria-label="Frame playback controls">
    <div className="frame-playback-timeline">
      <button className="secondary-button" aria-label={playing ? "Pause frame playback" : "Play frames"} aria-pressed={playing}
        disabled={disabled || !ready || indices.length < 2 || position >= 0 && Boolean(frames[index]?.error)}
        onClick={() => {
          setError("");
          if (!playing) { buffer.failed.clear(); setPreloadAttempt(value => value + 1); }
          setSession(playing ? null : pauseKey);
        }}>
        {playing ? <Pause aria-hidden="true" /> : <Play aria-hidden="true" />}{playing ? "Pause" : "Play"}
      </button>
      <input type="range" aria-label="Frame review timeline" aria-valuetext={position >= 0 ? `Frame ${index + 1}, ${position + 1} of ${indices.length} selected` : `Frame ${index + 1} excluded; ${indices.length} selected`}
        min={0} max={Math.max(0, indices.length - 1)} step={1} value={Math.max(0, position)} disabled={disabled || indices.length < 2}
        onPointerDown={() => { setSession(null); setError(""); }}
        onChange={(event) => {
          setSession(null); setError("");
          const next = indices[Number(event.target.value)];
          if (next !== undefined) onFrame(next);
        }} />
      <output aria-label="Playback frame">{position >= 0 ? `${position + 1} / ${indices.length}` : `Frame ${index + 1} excluded`}</output>
    </div>
    <div className="frame-playback-options">
      <div className={styles.buttons} role="group" aria-label="Frame playback speed">
        {(["normal", "fast"] as const).map(value => <button type="button" key={value} className="text-button" disabled={disabled}
          aria-pressed={speed === value} onClick={() => setSpeed(value)}>{value === "normal" ? "Normal" : "Fast"}</button>)}
      </div>
      {playing && nextIndex !== undefined && !frames[nextIndex].error && !buffer.frames.has(nextIndex)
        ? <span role="status"><LoaderCircle className="spin" aria-hidden="true" /> Buffering frame {nextIndex + 1}</span>
        : failedCount > 0 && loadedCount + failedCount === loadableIndices.length ? <span role="status">{loadedCount} / {loadableIndices.length} frames buffered</span>
        : !allReady && <span role="status"><LoaderCircle className="spin" aria-hidden="true" /> Preloading frames {loadedCount} / {loadableIndices.length}</span>}
    </div>
    {error && <p className="field-note field-note--error" role="alert">{error}</p>}
  </div>;
}
