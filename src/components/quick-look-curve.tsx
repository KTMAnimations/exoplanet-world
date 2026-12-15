"use client";

import { useObservationFetch } from "@/lib/execution-context";

import { useEffect, useId, useMemo, useState } from "react";
import { parseQuickLook, quickLookPlot, REGISTRATION, type QuickLook } from "@/lib/quick-look";
import styles from "./quick-look-curve.module.css";

export function QuickLookPlot({ preview, target }: { preview: QuickLook; target?: string }) {
  const id = useId();
  const plot = useMemo(() => quickLookPlot(preview), [preview]);
  const live = preview.source === REGISTRATION;
  return <svg className={live ? `${styles.plot} ${styles.live}` : styles.plot} viewBox={live ? "0 -24 760 344" : "0 0 760 320"} role="img" aria-labelledby={`${id}-title ${id}-description`}>
    <title id={`${id}-title`}>Quick-look light curve</title>
    <desc id={`${id}-description`}>{preview.source === REGISTRATION ? "Relative stellar flux from EXOTIC’s aperture sums for the frames registered so far, before any fit." : "Relative stellar flux and measurement uncertainties with EXOTIC’s preliminary transit fit."} {live ? `Time is in Julian Date, starting at ${preview.startBjd.toFixed(5)}.` : `Time is in hours from the first measurement, BJD ${preview.startBjd.toFixed(5)}.`} Final values may change.</desc>
    <defs><clipPath id={`${id}-clip`}><rect x="90" y="20" width="656" height="245" /></clipPath></defs>
    {plot.yTicks.map(tick => <g key={tick.position}><line x1="96" x2="740" y1={tick.position} y2={tick.position} className={styles.grid} /><text x="87" y={tick.position + 4} textAnchor="end">{tick.label}</text></g>)}
    {live && <text x="418" y="-2" textAnchor="middle" className={styles.title}>{target ? `${target} Real Time Lightcurve` : "Real Time Lightcurve"}</text>}
    {plot.xTicks.map(tick => <g key={tick.position}>{live && <line x1={tick.position} x2={tick.position} y1="20" y2="265" className={styles.grid} />}<text x={tick.position} y="285" textAnchor="middle">{tick.label}</text></g>)}
    {live && <rect x="96" y="20" width="644" height="245" className={styles.frame} />}
    <g clipPath={`url(#${id}-clip)`}>
      <path d={plot.errors} className={styles.errors} />
      <path d={plot.points} className={styles.points} />
      <path d={plot.model} className={styles.model} />
    </g>
    <text x="418" y="311" textAnchor="middle">{live ? "Time (jd)" : "Hours from first measurement"}</text>
    {plot.offset && <text x="740" y="311" textAnchor="end">{plot.offset}</text>}
    <text transform="translate(15 143) rotate(-90)" textAnchor="middle">{live ? "Normalized Flux" : "Relative flux"}</text>
  </svg>;
}

// `stopped`: the run ended without EXOTIC's final fit; read the saved preview once.
export function QuickLookCurve({ jobId, target, stopped = false }: { jobId: string; target?: string | null; stopped?: boolean }) {
  const fetch = useObservationFetch();
  const [preview, setPreview] = useState<QuickLook | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/quick-look`, { cache: "no-store", signal: controller.signal });
        if (response.ok) {
          const data = parseQuickLook((await response.json()).preview);
          if (controller.signal.aborted) return;
          if (data) {
            setPreview(data);
            // The registration display keeps growing until EXOTIC's preliminary fit replaces it.
            if (data.source !== REGISTRATION || stopped) return;
          } else if (stopped) return;
          if (response.whenUpdated) {
            response.whenUpdated(controller.signal, poll);
            return;
          }
        } else if (stopped || [401, 404].includes(response.status)) return;
      } catch { /* Keep the reduction running if the preview is unavailable. */ }
      if (!controller.signal.aborted) timer = setTimeout(poll, 5000);
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [fetch, jobId, stopped]);
  if (!preview) return null;
  const registering = preview.source === REGISTRATION;
  return <figure className={styles.card}>
    <figcaption><strong>{registering ? "Light curve plotting…" : stopped ? "Preliminary light curve" : "Quick-look light curve"}</strong></figcaption>
    <QuickLookPlot preview={preview} target={target ?? undefined} />
    <p>{registering ? `${preview.frames} of ${preview.total} frames`
      : `${preview.points.length} measurements · ${stopped ? "EXOTIC’s preliminary fit. Its final fit did not finish, so there is no AAVSO report to submit." : "Final values may change."}`}</p>
  </figure>;
}
