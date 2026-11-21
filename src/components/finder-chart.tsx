"use client";

import { useContext, useEffect, useState } from "react";
import { preload } from "react-dom";
import { ExecutionContext } from "@/lib/execution-context";
import Image from "next/image";
import { ArrowUpRight, LoaderCircle, RotateCcw } from "lucide-react";
import { catalogHost } from "@/lib/reference-aids";
import { FinderChartServiceError, finderChartImageUrl, finderChartBackupUrl, finderChartOpenUrl, finderChartPageUrl, mastFinderUrl, nextFinderOpenUrl, nextFinderUrl, readFinderChartPayload, type FinderChart as Chart } from "@/lib/finder-chart";
import { apiErrorMessage } from "@/lib/api-response";
import styles from "./finder-chart.module.css";

type ChartProps = { jobId: string; planetName: string; orientation?: string | null; field?: string | null; nominal?: boolean; active?: boolean };

export function FinderChart({ jobId, planetName, orientation, field, nominal, active = true }: ChartProps) {
  const host = catalogHost(planetName);
  return <aside data-review-ui className={styles.panel} aria-label="Finder chart">
    <ChartContent key={`${jobId}:${planetName.trim()}`} jobId={jobId} host={host} planetName={planetName.trim()} orientation={orientation} field={field} nominal={nominal} active={active} />
  </aside>;
}

function ChartContent({ jobId, host, planetName, orientation, field, nominal, active }: ChartProps & { host: string | null }) {
  const browser = useContext(ExecutionContext) === "browser";
  const [chart, setChart] = useState<Chart | null>(null);
  const [metadataError, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [loadedImage, setLoadedImage] = useState("");
  const [atlasUrl, setAtlasUrl] = useState("");
  const [mastUrl, setMastUrl] = useState("");
  const [failedImage, setFailedImage] = useState({src: "", failures: 0, version: ""});
  const base = chart?.image_url ?? finderChartImageUrl(planetName);
  const chartURL = orientation ? `${base}${base.includes("?") ? "&" : "?"}${new URLSearchParams({orientation, ...(field ? {field} : {})})}` : base;
  // A user blinking through LT exposures can pass several different pointings
  // in a second. Fetch the cutout for the frame they settle on.
  const [settledURL, setSettledURL] = useState("");
  useEffect(() => {
    if (!field || !active) return;
    const timer = setTimeout(() => setSettledURL(chartURL), 250);
    return () => clearTimeout(timer);
  }, [active, field, chartURL]);
  const showImage = active && (!field || settledURL === chartURL);
  const imageFailures = failedImage.src === chartURL ? failedImage.failures : 0;
  const imageVersion = failedImage.src === chartURL ? failedImage.version : "";
  const error = metadataError || (imageFailures > 2 ? "Finder chart image unavailable. Try again." : "");

  useEffect(() => {
    if (showImage && host && !chart) preload(chartURL, { as: "image", fetchPriority: "low" });
  }, [showImage, host, chart, chartURL]);

  useEffect(() => {
    if (!active || !host || chart) return;
    const abort = new AbortController();
    let failures = 0;
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      let retryable = true;
      try {
        const params = new URLSearchParams({ planet_name: planetName });
        if (browser) params.set("format", "metadata");
        const endpoint = browser ? "/api/finder-chart" : `/api/jobs/${jobId}/chart`;
        const response = await fetch(`${endpoint}?${params}`, {
          cache: browser ? "default" : "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(40_000)]),
        });
        retryable = response.ok || response.status === 408 || response.status === 429 || response.status >= 500;
        const payload = await readFinderChartPayload(response);
        if (abort.signal.aborted) return;
        setAtlasUrl(payload.atlas_url ?? "");
        setMastUrl(payload.mast_url ?? "");
        if (!response.ok) throw new Error(payload.error ?? `Could not load the finder chart (HTTP ${response.status}).`);
        retryable = false;
        if (payload.host !== host || !payload.image_url) throw new Error("The target changed. Reload its finder chart.");
        if (!abort.signal.aborted) { setChart(payload); setError(""); }
      } catch (reason) {
        if (abort.signal.aborted) return;
        if (retryable && failures < 2) {
          timer = setTimeout(load, ++failures * 1000);
          return;
        }
        setError(reason instanceof TypeError ? new FinderChartServiceError("aavso").message : apiErrorMessage(reason, new FinderChartServiceError("aavso").message));
      }
    };
    timer = setTimeout(load, 400);
    return () => { abort.abort(); clearTimeout(timer); };
  }, [active, jobId, host, planetName, attempt, chart, browser]);

  useEffect(() => {
    if (!active || !imageFailures || imageFailures > 2) return;
    // A survey or catalog outage can fail the drawn image even after its
    // metadata succeeds. Avoid reusing that failed response from the cache.
    const timer = setTimeout(() => setFailedImage(current => current.src === chartURL
      ? {...current, version: `${Date.now()}-${imageFailures}`} : current), imageFailures * 1000);
    return () => clearTimeout(timer);
  }, [active, chartURL, imageFailures]);

  const retry = () => { setChart(null); setLoadedImage(""); setError(""); setAtlasUrl(""); setMastUrl(""); setFailedImage({src: "", failures: 0, version: ""}); setAttempt((value) => value + 1); };
  const url = host ? browser ? finderChartPageUrl(host) : finderChartOpenUrl(jobId, planetName) : "https://apps.aavso.org/vsp/";
  const nextFinder = host ? browser ? nextFinderUrl(host) : nextFinderOpenUrl(jobId, planetName) : "";
  const imageSrc = chart ? chartURL + (imageVersion ? `${chartURL.includes("?") ? "&" : "?"}chart_retry=${imageVersion}` : "") : "";
  const imageLoaded = !!chart && loadedImage === imageSrc;
  return <>
    <div className={styles.heading}><strong>Finder chart{host && <span> · {host}</span>}</strong><a href={url} target="_blank" rel="noreferrer" className="text-button" aria-label="Open finder chart in AAVSO">Open <ArrowUpRight size={13} /></a></div>
    {chart && !error && showImage ? <div className={styles.imageStage} aria-busy={!imageLoaded}>
      <a className={`${styles.image}${imageLoaded ? "" : ` ${styles.imagePending}`}`} href={imageSrc} target="_blank" rel="noreferrer" aria-label={`Enlarge finder chart for ${host}`} aria-hidden={!imageLoaded} tabIndex={imageLoaded ? 0 : -1}>
        <Image key={imageSrc} src={imageSrc} alt={`Finder chart for ${host}; crosshairs mark the target and numbered labels identify AAVSO comparison stars`} width={900} height={900} unoptimized loading="eager"
          onLoad={() => setLoadedImage(imageSrc)} onError={() => setFailedImage({src:chartURL, failures:imageFailures + 1, version:imageVersion})} />
      </a>
      {!imageLoaded && <div className={`${styles.status} ${styles.imageLoading}`} role="status"><LoaderCircle className="spin" /><span>Loading finder chart</span></div>}
    </div> : <div className={styles.status} role="status">
      {!host ? <p>Confirm the planet name to load its finder chart.</p> : error ? <><p>{error}</p><button className="secondary-button" onClick={retry}><RotateCcw /> Retry chart</button></> : <><LoaderCircle className="spin" /><span>Loading finder chart</span></>}
    </div>}
    {chart && !error && showImage && imageLoaded && <p className={styles.caption}>DSS2 Red · AAVSO {chart.chart_id} · {field ? `${nominal ? "Approximate telescope pointing" : "Image field"} · ${Number(field.split(",")[2]).toFixed(1)}′ × ${Number(field.split("|", 1)[0].split(",")[3]).toFixed(1)}′` : orientation ? "Image orientation · 56.4′ field" : "Standard orientation (N ↓, E ←)"}</p>}
    {host && <div className={styles.backup}>
      {(!imageLoaded || !!error) && <>
        <a href={mastUrl || mastFinderUrl(host)} target="_blank" rel="noreferrer" className="text-button">Open MAST sky viewer <ArrowUpRight size={13} /></a>
        <a href={atlasUrl || (browser ? "https://skyview.gsfc.nasa.gov/" : finderChartBackupUrl(jobId, planetName))} target="_blank" rel="noreferrer" className="text-button">Open NASA SkyView <ArrowUpRight size={13} /></a>
      </>}
      <a href={nextFinder} target="_blank" rel="noreferrer" className="text-button">Open NextFinder <ArrowUpRight size={13} /></a>
    </div>}
  </>;
}
