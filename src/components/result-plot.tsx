"use client";
/* eslint-disable @next/next/no-img-element */

import { useEffect, useEffectEvent, useRef, useState } from "react";
import { ArrowUpRight } from "lucide-react";
import { useObservationFetch } from "@/lib/execution-context";

//refetch stalled plots directly
const STALL_MS = 20_000;

//caller keys component by url
//thumbnail links full size, onStatus reports plot
export function ResultPlot({ url, label, target, thumbnail = false, onStatus }: {
  url: string; label: string; target: string; thumbnail?: boolean; onStatus?: (status: "loading" | "ready" | "failed") => void;
}) {
  const fetch = useObservationFetch();
  const [image, setImage] = useState<string | null>(url);
  const [status, setStatus] = useState<"loading" | "ready" | "failed">("loading");
  const retried = useRef(false);
  const alive = useRef(true);
  const request = useRef<AbortController | null>(null);
  const replacement = useRef<string | null>(null);
  const name = label.toLowerCase();
  //report each change to latest callback
  const report = useRef(onStatus);
  useEffect(() => { report.current = onStatus; }, [onStatus]);
  useEffect(() => { report.current?.(status); }, [status]);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      request.current?.abort();
      request.current = null;
      //local url belongs to workspace
      if (replacement.current) URL.revokeObjectURL(replacement.current);
    };
  }, []);

  const retry = async () => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setImage(null);
    setStatus("loading");
    const timer = window.setTimeout(() => controller.abort(), 15_000);
    try {
      const response = await fetch(url, { cache: "no-store", signal: controller.signal, priority: "high" });
      if (!response.ok) throw new Error("Plot unavailable");
      const bytes = await response.blob();
      if (!alive.current || request.current !== controller) return;
      if (controller.signal.aborted) throw new Error("Plot load timed out");
      //fresh url retries decoding same bytes
      const next = URL.createObjectURL(bytes);
      if (replacement.current) URL.revokeObjectURL(replacement.current);
      replacement.current = next;
      setImage(next);
    } catch {
      if (alive.current && request.current === controller) setStatus("failed");
    } finally {
      window.clearTimeout(timer);
      if (request.current === controller) request.current = null;
    }
  };

  const stalled = useEffectEvent(() => {
    if (retried.current) return;
    retried.current = true;
    void retry();
  });
  //timer counts from load start
  useEffect(() => {
    if (status !== "loading") return;
    const timer = window.setTimeout(stalled, STALL_MS);
    return () => window.clearTimeout(timer);
  }, [status]);

  //hidden image has lowest priority
  const picture = image && <img key={image} src={image} alt={`EXOTIC ${name} for ${target}`} hidden={status !== "ready"} fetchPriority="high"
    onLoad={() => setStatus("ready")} onError={() => {
      if (!retried.current) {
        retried.current = true;
        void retry();
      } else {
        setImage(null);
        setStatus("failed");
      }
    }} />;
  return <>
    {thumbnail && picture ? <a href={url} target="_blank" rel="noreferrer" title={`Open full-size ${name}`} hidden={status !== "ready"}>
      {picture}<span aria-hidden="true">{label} <ArrowUpRight size={12} /></span></a> : picture}
    {status !== "ready" && <div className="plot-missing" role="status">{status === "failed"
      ? <>Could not load {name}. <button type="button" className="text-button" onClick={() => { void retry(); }}>Retry plot</button></>
      : `Loading ${name}…`}</div>}
    {!thumbnail && <a className="text-button" href={url} target="_blank" rel="noreferrer">Open full-size {name} <ArrowUpRight size={14} /></a>}
  </>;
}
