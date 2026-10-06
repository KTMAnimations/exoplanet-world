"use client";

import { useEffect, useState } from "react";
import Image from "next/image";
import { ArrowUpRight, LoaderCircle, RotateCcw } from "lucide-react";
import { catalogHost } from "@/lib/reference-aids";
import { finderChartPageUrl, type FinderChart as Chart } from "@/lib/finder-chart";
import { readApiResponse } from "@/lib/api-response";
import styles from "./finder-chart.module.css";

export function FinderChart({ jobId, planetName }: { jobId: string; planetName: string }) {
  const host = catalogHost(planetName);
  return <aside className={styles.panel} aria-label="AAVSO finder chart">
    <ChartContent key={`${jobId}:${host ?? ""}`} jobId={jobId} host={host} planetName={planetName.trim()} />
  </aside>;
}

function ChartContent({ jobId, host, planetName }: { jobId: string; host: string | null; planetName: string }) {
  const [chart, setChart] = useState<Chart | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!host) return;
    const abort = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const params = new URLSearchParams({ planet_name: planetName });
        const response = await fetch(`/api/jobs/${jobId}/chart?${params}`, { cache: "no-store", signal: abort.signal });
        const payload = await readApiResponse<Chart>(response, "Could not load the finder chart");
        if (payload.host !== host || !payload.image_url) throw new Error("The target changed. Reload its finder chart.");
        if (!abort.signal.aborted) { setChart(payload); setError(""); }
      } catch (reason) {
        if (!abort.signal.aborted) setError(reason instanceof Error ? reason.message : "Could not load the finder chart.");
      }
    }, 400);
    return () => { abort.abort(); clearTimeout(timer); };
  }, [jobId, host, planetName, attempt]);

  const retry = () => { setChart(null); setError(""); setAttempt((value) => value + 1); };
  const url = chart?.chart_url ?? (host ? finderChartPageUrl(host) : "https://apps.aavso.org/vsp/");
  return <>
    <div className={styles.heading}><strong>Finder chart{host && <span> · {host}</span>}</strong><a href={url} target="_blank" rel="noreferrer" className="text-button" aria-label="Open finder chart in AAVSO">Open <ArrowUpRight size={13} /></a></div>
    {chart && !error ? <a className={styles.image} href={chart.image_url} target="_blank" rel="noreferrer" aria-label={`Enlarge AAVSO finder chart for ${host}`}>
      <Image src={chart.image_url} alt={`AAVSO finder chart for ${host}; crosshairs mark the target and numbered labels identify comparison stars`} width={1230} height={1530} unoptimized onError={() => setError("The chart image could not load. Retry or open AAVSO.")} />
    </a> : <div className={styles.status} role="status">
      {!host ? <p>Confirm the planet name to load its finder chart.</p> : error ? <><p>{error}</p><button className="secondary-button" onClick={retry}><RotateCcw /> Retry chart</button></> : <><LoaderCircle className="spin" /><span>Loading finder chart</span></>}
    </div>}
    {chart && !error && <p className={styles.caption}>AAVSO · {chart.chart_id} · N ↓ · E ←</p>}
  </>;
}
