"use client";

import { useEffect, useMemo, useState } from "react";
import { ArrowRight, LoaderCircle, RefreshCw, Search } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import type { LcoQuery, LcoRecentListing } from "@/lib/lco";

export function LcoRecentTargets({ onChoose, disabled }: { onChoose: (query: LcoQuery) => void; disabled: boolean }) {
  const [listing, setListing] = useState<LcoRecentListing | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [count, setCount] = useState(12);
  const [attempt, setAttempt] = useState(0);
  const [sort, setSort] = useState("newest");
  const [status, setStatus] = useState("all");
  const [filter, setFilter] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load(force = false) {
      try {
        const response = await fetch("/api/lco/recent" + (force ? "?refresh=true" : ""), { signal: controller.signal, cache: "no-store" });
        if ([401, 403].includes(response.status)) window.dispatchEvent(new Event("discovery-locked"));
        const payload = await readApiResponse<LcoRecentListing>(response, "Could not load LCO hosts");
        if (controller.signal.aborted) return;
        setListing(payload);
        setError("");
        timer = setTimeout(() => void load(), payload.refreshing ? 5000 : 300000);
      } catch (error) {
        if (!controller.signal.aborted) {
          setError(apiErrorMessage(error, "Could not load LCO hosts"));
          timer = setTimeout(() => void load(), 300000);
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void load(attempt > 0);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [attempt]);
  const targets = useMemo(() => {
    const key = filter.toLowerCase().replace(/[^a-z0-9]/g, "");
    const rows = (listing?.targets ?? []).filter(target =>
      (status === "all" || target.status === status) && target.target.toLowerCase().replace(/[^a-z0-9]/g, "").includes(key));
    return rows.sort((a, b) => (sort === "newest" ? b.observed_at.localeCompare(a.observed_at) : 0) || a.target.localeCompare(b.target, undefined, { numeric: true }));
  }, [listing, filter, sort, status]);
  const reload = () => { setLoading(true); setError(""); setAttempt(value => value + 1); };
  return <div aria-label="LCO exoplanet hosts" aria-busy={loading}>
    <div className="archive-browser__caption"><span>Exoplanet hosts with public data</span><button type="button" className="archive-refresh" aria-label="Refresh LCO host index" disabled={loading || disabled} onClick={reload}><RefreshCw size={16} className={loading ? "spin" : undefined} /></button></div>
    {loading && !listing && <div className="archive-browser__empty" role="status"><LoaderCircle className="spin" /><p>Loading the LCO host index…</p></div>}
    {error && <p className="archive-browser__error" role="alert">{error} Search is still available above.</p>}
    {listing?.stale && <p className="archive-browser__error" role="status">{listing.notice || "LCO is unavailable. Showing saved matches."}</p>}
    {listing && <>
      <div className="lco-host-controls">
        <label className="archive-search"><Search size={15} /><input aria-label="Filter indexed hosts" placeholder="Filter these hosts" value={filter} onChange={event => { setFilter(event.target.value); setCount(12); }} /></label>
        <label>Sort by<select aria-label="Sort LCO hosts" value={sort} onChange={event => { setSort(event.target.value); setCount(12); }}><option value="newest">Newest observation first</option><option value="name">Host name A–Z</option></select></label>
        <label>Systems<select aria-label="Filter LCO host status" value={status} onChange={event => { setStatus(event.target.value); setCount(12); }}><option value="all">Confirmed + candidates</option><option value="confirmed">Confirmed hosts</option><option value="candidate">TESS candidates</option></select></label>
      </div>
      <p className="lco-host-index-status" role="status">{targets.length.toLocaleString()} matching hosts{listing.refreshing && " · Checking archive…"}{listing.fetched_at && <> · Index updated <time dateTime={listing.fetched_at}>{new Date(listing.fetched_at).toLocaleString()}</time></>}</p>
      <ul className="archive-runs" aria-label="Exoplanet hosts with public LCO data">{targets.slice(0, count).map(target => <li key={target.target}>
        <div className="archive-run__identity"><strong>{target.target}<span className={"lco-host-badge" + (target.status === "candidate" ? " lco-host-badge--candidate" : "")}>{target.status === "candidate" ? "TESS candidate" : "Confirmed"}</span></strong><span>{target.telescope}</span><small>{target.filter} · {target.camera}</small></div>
        <div className="archive-run__frames"><span>Observed night</span><strong><time dateTime={target.night}>{target.night}</time></strong></div>
        <div className="archive-run__actions"><button type="button" className="secondary-button" disabled={disabled} onClick={() => onChoose(target.query)} aria-label={"View observations of " + target.target}>View observations <ArrowRight size={14} /></button></div>
      </li>)}</ul>
      {!targets.length && <p className="archive-browser__empty">{filter || status !== "all" ? "No indexed hosts match these filters." : listing.refreshing ? "Checking for public observations. Matches appear here as they are verified." : "No matches have been indexed yet. Search by name above."}</p>}
      {targets.length > count && <button type="button" className="text-button archive-more" onClick={() => setCount(value => value + 24)}>Show more hosts ({targets.length - count} remaining)</button>}
      <p className="lco-host-index-status">{listing.partial && listing.total_hosts != null && <>{(listing.checked_hosts ?? 0).toLocaleString()} of {listing.total_hosts.toLocaleString()} catalogue hosts searched so far. {listing.request_budget_remaining === 0 ? "Automatic checks resume as LCO’s request allowance renews." : "More hosts are being checked in the background."} </>}Search by name above to look up a host immediately; successful searches also add it to this list.</p>
      <p className="lco-host-index-status">Public imaging does not guarantee a transit. TESS candidates are unconfirmed; false positives and false alarms are excluded.{listing.catalog_updated_at && <> NASA catalogue updated <time dateTime={listing.catalog_updated_at}>{listing.catalog_updated_at}</time>.</>}</p>
    </>}
  </div>;
}
