"use client";

import { useEffect, useState } from "react";

/** Elapsed waiting time, never an estimate of scientific work completed. */
export function ActivityElapsed({ label = "Time in this step", startedAt, className = "single-task__note" }: { label?: string; startedAt?: number; className?: string }) {
  const [mountedAt] = useState(() => Date.now());
  const [now, setNow] = useState(mountedAt);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.floor((now - (startedAt ?? mountedAt)) / 1000));
  return <small className={className} role="timer" aria-live="off">{label} · {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}</small>;
}
