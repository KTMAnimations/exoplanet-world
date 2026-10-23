"use client";

import { useEffect, useState } from "react";

/** Elapsed waiting time, never an estimate of scientific work completed. */
export function ActivityElapsed({ label = "Time in this step" }: { label?: string }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const started = performance.now();
    const timer = setInterval(() => setSeconds(Math.floor((performance.now() - started) / 1000)), 1000);
    return () => clearInterval(timer);
  }, []);
  return <small className="single-task__note" role="timer" aria-live="off">{label} · {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}</small>;
}
