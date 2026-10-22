"use client";

import { useEffect, useState } from "react";
import { readApiResponse } from "@/lib/api-response";
import { aavsoRecordId } from "@/lib/gallery";
import { CITISENS_RESULTS_URL, type CitisensLookup } from "@/lib/citisens";

export function useCitisens(receipts: (string | undefined)[]) {
  const key = [...new Set(receipts.map(aavsoRecordId).filter((id): id is string => id !== null))].sort().slice(0, 200).join(",");
  const [result, setResult] = useState<{ key: string; snapshot: CitisensLookup | null }>({ key: "", snapshot: null });
  useEffect(() => {
    if (!key) return;
    const controller = new AbortController();
    const load = () => {
      void fetch(`/api/citisens?${new URLSearchParams({ records: key })}`, { cache: "no-store", signal: controller.signal })
        .then(response => readApiResponse<CitisensLookup>(response, "Could not check CITISENS"))
        .then(snapshot => { if (!controller.signal.aborted) setResult({ key, snapshot }); })
        .catch(() => { if (!controller.signal.aborted) setResult(current => current.key === key ? current : { key, snapshot: null }); });
    };
    load();
    const timer = window.setInterval(load, 24 * 60 * 60 * 1000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [key]);
  return { snapshot: result.key === key ? result.snapshot : null, loading: Boolean(key) && result.key !== key };
}

export function CitisensSource({ snapshot, loading }: { snapshot: CitisensLookup | null; loading: boolean }) {
  return <p className="citisens-source">{loading ? "Checking CITISENS results…" : snapshot ? <>
    <a href={CITISENS_RESULTS_URL} target="_blank" rel="noreferrer">CITISENS published set</a>
    {" · "}<time dateTime={snapshot.publishedAt}>{new Date(snapshot.publishedAt).toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" })}</time>
    <span>New submissions may not appear in this set yet.</span>
  </> : "CITISENS results are temporarily unavailable."}</p>;
}

export function CitisensStatus({ receiptUrl, snapshot, link = true }: { receiptUrl?: string; snapshot?: CitisensLookup | null; link?: boolean }) {
  const id = aavsoRecordId(receiptUrl);
  if (!id || !snapshot) return null;
  const match = snapshot.matches[id];
  const label = match?.includedInEphemeris ? "Used in transit predictions" : match ? "Processed by CITISENS" : "Not in published set";
  const title = match ? `CITISENS processed this observation on ${match.processedAt.slice(0, 10)}. ${match.includedInEphemeris ? "Included in" : "Not included in"} this Exoplanet Watch ephemeris calculation.`
    : "No match in this published CITISENS set. Processing status is unknown.";
  const className = `citisens-status citisens-status--${match?.includedInEphemeris ? "included" : match ? "processed" : "unknown"}`;
  return link && match ? <a className={className} title={title} href={match.url} target="_blank" rel="noreferrer">{label} ↗</a>
    : <span className={className} title={title}>{label}</span>;
}
