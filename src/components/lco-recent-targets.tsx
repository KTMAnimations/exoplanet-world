"use client";

import { useEffect, useState } from "react";
import { ArrowRight, LoaderCircle, RefreshCw } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import type { LcoQuery, LcoRecentListing } from "@/lib/lco";

export function LcoRecentTargets({ onChoose, disabled }: { onChoose: (query: LcoQuery) => void; disabled: boolean }) {
  const [listing, setListing] = useState<LcoRecentListing | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [count, setCount] = useState(6);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    void fetch("/api/lco/recent", { signal: controller.signal, cache: "no-store" }).then(response => {
      if ([401, 403].includes(response.status)) window.dispatchEvent(new Event("discovery-locked"));
      return readApiResponse<LcoRecentListing>(response, "Could not load recent LCO hosts");
    }).then(payload => { if (!controller.signal.aborted) setListing(payload); })
      .catch(error => { if (!controller.signal.aborted) setError(apiErrorMessage(error, "Could not load recent LCO hosts")); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [attempt]);
  const reload = () => { setLoading(true); setError(""); setAttempt(value => value + 1); };
  return <div aria-label="LCO exoplanet hosts" aria-busy={loading}>
    <div className="archive-browser__caption"><span>Exoplanet hosts with public data</span><button type="button" className="archive-refresh" aria-label="Reload LCO hosts" disabled={loading || disabled} onClick={reload}><RefreshCw size={16} className={loading ? "spin" : undefined} /></button></div>
    {loading && !listing && <div className="archive-browser__empty" role="status"><LoaderCircle className="spin" /><p>Finding recent LCO hosts…</p></div>}
    {error && <p className="archive-browser__error" role="alert">{error} Search is still available above.</p>}
    {listing?.stale && <p className="archive-browser__error" role="status">LCO is unavailable. Showing saved matches.</p>}
    {listing && <>
      <ul className="archive-runs" aria-label="Exoplanet hosts with public LCO data">{listing.targets.slice(0, count).map(target => <li key={target.target}>
        <div className="archive-run__identity"><strong>{target.target}</strong><span>{target.telescope}</span><small>{target.filter} · {target.camera}</small></div>
        <div className="archive-run__frames"><span>Observed night</span><strong><time dateTime={target.night}>{target.night}</time></strong></div>
        <div className="archive-run__actions"><button type="button" className="secondary-button" disabled={disabled || loading} onClick={() => onChoose(target.query)} aria-label={`View observations of ${target.target}`}>View observations <ArrowRight size={14} /></button></div>
      </li>)}</ul>
      {!listing.targets.length && <p className="archive-browser__empty">No recent matches found. Search for a planet or host above.</p>}
      {listing.targets.length > count && <button type="button" className="text-button archive-more" onClick={() => setCount(value => value + 12)}>Show more hosts</button>}
      {listing.targets.length > 0 && <p className="archive-browser__caption">Observations may not cover a transit. Search by name for other hosts.</p>}
    </>}
  </div>;
}
