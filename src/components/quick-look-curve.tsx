"use client";

import { useObservationFetch } from "@/lib/execution-context";

import { useEffect, useId, useMemo, useState } from "react";
import { parseQuickLook, quickLookPlot, REGISTRATION, type QuickLook } from "@/lib/quick-look";
import styles from "./quick-look-curve.module.css";

export function QuickLookPlot({ preview }: { preview: QuickLook }) {
  const id = useId();
  const plot = useMemo(() => quickLookPlot(preview), [preview]);
  return <svg className={styles.plot} viewBox="0 0 760 320" role="img" aria-labelledby={`${id}-title ${id}-description`}>
    <title id={`${id}-title`}>Quick-look light curve</title>
    <desc id={`${id}-description`}>{preview.source === REGISTRATION ? "Relative stellar flux from EXOTIC’s aperture sums for the frames registered so far, before any fit." : "Relative stellar flux and measurement uncertainties with EXOTIC’s preliminary transit fit."} Time is in hours from the first measurement, BJD {preview.startBjd.toFixed(5)}. Final values may change.</desc>
    <defs><clipPath id={`${id}-clip`}><rect x="96" y="20" width="644" height="245" /></clipPath></defs>
    {plot.yTicks.map(tick => <g key={tick.position}><line x1="96" x2="740" y1={tick.position} y2={tick.position} className={styles.grid} /><text x="87" y={tick.position + 4} textAnchor="end">{tick.label}</text></g>)}
    {plot.xTicks.map(tick => <text key={tick.position} x={tick.position} y="285" textAnchor="middle">{tick.label}</text>)}
    <g clipPath={`url(#${id}-clip)`}>
      <path d={plot.errors} className={styles.errors} />
      <path d={plot.points} className={styles.points} />
      <path d={plot.model} className={styles.model} />
    </g>
    <text x="418" y="311" textAnchor="middle">Hours from first measurement</text>
    <text transform="translate(15 143) rotate(-90)" textAnchor="middle">Relative flux</text>
  </svg>;
}

// `stopped`: the run ended without EXOTIC's final fit; read the saved preview once.
export function QuickLookCurve({ jobId, stopped = false }: { jobId: string; stopped?: boolean }) {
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
    <figcaption><strong>{registering ? "Light curve so far" : stopped ? "Preliminary light curve" : "Quick-look light curve"}</strong></figcaption>
    <QuickLookPlot preview={preview} />
    <p>{registering ? `${preview.frames} of ${preview.total} frames · Target ÷ the steadiest comparison star so far, from EXOTIC’s aperture sums. EXOTIC chooses its own comparison star and aperture later, so the final curve can be cleaner.`
      : `${preview.points.length} measurements · ${stopped ? "EXOTIC’s preliminary fit. Its final fit did not finish, so there is no AAVSO report to submit." : "Final values may change."}`}</p>
  </figure>;
}
