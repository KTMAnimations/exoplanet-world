"use client";

import { useEffect, useState } from "react";
import Image from "next/image";
import { ArrowUpRight, LoaderCircle, RotateCcw } from "lucide-react";
import { catalogHost } from "@/lib/reference-aids";
import { ALADIN_SKY_ATLAS_URL, FinderChartServiceError, finderChartPageUrl, readFinderChartPayload, type FinderChart as Chart } from "@/lib/finder-chart";
import { apiErrorMessage } from "@/lib/api-response";
import styles from "./finder-chart.module.css";

export function FinderChart({ jobId, planetName }: { jobId: string; planetName: string }) {
  const host = catalogHost(planetName);
  return <aside data-review-ui className={styles.panel} aria-label="AAVSO finder chart">
    <ChartContent key={`${jobId}:${planetName.trim()}`} jobId={jobId} host={host} planetName={planetName.trim()} />
  </aside>;
}

function ChartContent({ jobId, host, planetName }: { jobId: string; host: string | null; planetName: string }) {
  const [chart, setChart] = useState<Chart | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [loadedImage, setLoadedImage] = useState("");
  const [atlasUrl, setAtlasUrl] = useState("");

  useEffect(() => {
    if (!host) return;
    const abort = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const params = new URLSearchParams({ planet_name: planetName });
        const response = await fetch(`/api/jobs/${jobId}/chart?${params}`, { cache: "no-store", signal: abort.signal });
        const payload = await readFinderChartPayload(response);
        if (abort.signal.aborted) return;
        setAtlasUrl(payload.atlas_url ?? "");
        if (!response.ok) throw new Error(payload.error ?? `Could not load the finder chart (HTTP ${response.status}).`);
        if (payload.host !== host || !payload.image_url) throw new Error("The target changed. Reload its finder chart.");
        if (!abort.signal.aborted) { setChart(payload); setError(""); }
      } catch (reason) {
        if (!abort.signal.aborted) setError(reason instanceof TypeError ? new FinderChartServiceError("aavso").message : apiErrorMessage(reason, new FinderChartServiceError("aavso").message));
      }
    }, 400);
    return () => { abort.abort(); clearTimeout(timer); };
  }, [jobId, host, planetName, attempt]);

  const retry = () => { setChart(null); setLoadedImage(""); setError(""); setAtlasUrl(""); setAttempt((value) => value + 1); };
  const url = chart?.chart_url ?? (host ? finderChartPageUrl(host) : "https://apps.aavso.org/vsp/");
  const imageLoaded = !!chart && loadedImage === chart.image_url;
  return <>
    <div className={styles.heading}><strong>Finder chart{host && <span> · {host}</span>}</strong><a href={url} target="_blank" rel="noreferrer" className="text-button" aria-label="Open finder chart in AAVSO">Open <ArrowUpRight size={13} /></a></div>
    {chart && !error ? <div className={styles.imageStage} aria-busy={!imageLoaded}>
      <a className={`${styles.image}${imageLoaded ? "" : ` ${styles.imagePending}`}`} href={chart.image_url} target="_blank" rel="noreferrer" aria-label={`Enlarge AAVSO finder chart for ${host}`} aria-hidden={!imageLoaded} tabIndex={imageLoaded ? 0 : -1}>
        <Image src={chart.image_url} alt={`AAVSO finder chart for ${host}; crosshairs mark the target and numbered labels identify comparison stars`} width={1230} height={1530} unoptimized loading="eager"
          onLoad={() => setLoadedImage(chart.image_url)} onError={() => setError(new FinderChartServiceError("aavso").message)} />
      </a>
      {!imageLoaded && <div className={`${styles.status} ${styles.imageLoading}`} role="status"><LoaderCircle className="spin" /><span>Loading finder chart</span></div>}
    </div> : <div className={styles.status} role="status">
      {!host ? <p>Confirm the planet name to load its finder chart.</p> : error ? <><p>{error}</p><button className="secondary-button" onClick={retry}><RotateCcw /> Retry chart</button>
        <div className={styles.backup}>
          <a href={atlasUrl || ALADIN_SKY_ATLAS_URL} target="_blank" rel="noreferrer" className="text-button">Open Aladin sky atlas <ArrowUpRight size={13} /></a>
          <p>{!atlasUrl && <>Search for {host}. </>}Survey images for identifying the field. AAVSO comparison-star labels and magnitudes are not included; orientation may differ.</p>
        </div>
      </> : <><LoaderCircle className="spin" /><span>Loading finder chart</span></>}
    </div>}
    {chart && !error && imageLoaded && <p className={styles.caption}>AAVSO · {chart.chart_id} · N ↓ · E ←</p>}
  </>;
}
