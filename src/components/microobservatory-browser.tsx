"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowUpRight, Download, LoaderCircle, RefreshCw, Search, Telescope } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import type { ArchiveListing, ArchiveRun } from "@/lib/microobservatory";
import type { JobRecord } from "@/lib/jobs";
import Link from "next/link";

function timeRange(run: ArchiveRun) {
  const format = (value: string) => new Date(value).toLocaleTimeString([], { timeZone: "UTC", hour: "2-digit", minute: "2-digit", hour12: false });
  return `${format(run.start)}–${format(run.end)} UT`;
}

async function fetchListing(signal?: AbortSignal) {
  const response = await fetch("/api/microobservatory", { signal, cache: "no-store" });
  return readApiResponse<ArchiveListing>(response, "Could not load the archive");
}

export function MicroObservatoryBrowser({ onImported, onCheckout, onHaveData }: {
  onImported: (job: JobRecord) => void; onCheckout: () => void; onHaveData: () => void;
}) {
  const [listing, setListing] = useState<ArchiveListing | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [night, setNight] = useState("");
  const [count, setCount] = useState(6);
  const [importing, setImporting] = useState<string | null>(null);
  const busy = useRef(false);
  const reload = () => {
    setLoading(true);
    setError("");
    void fetchListing().then(setListing).catch(error => setError(apiErrorMessage(error, "Could not load the archive"))).finally(() => setLoading(false));
  };
  useEffect(() => {
    const controller = new AbortController();
    void fetchListing(controller.signal).then(payload => { if (!controller.signal.aborted) setListing(payload); })
      .catch(error => { if (!controller.signal.aborted) setError(apiErrorMessage(error, "Could not load the archive")); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, []);
  const nights = useMemo(() => [...new Set(listing?.runs.map(run => run.night) ?? [])].sort().reverse(), [listing]);
  const matches = useMemo(() => listing?.runs.filter(run => (!night || run.night === night)
    && `${run.target} ${run.telescope}`.toLowerCase().includes(search.toLowerCase().trim())) ?? [], [listing, night, search]);
  const importRun = async (run: ArchiveRun) => {
    if (busy.current) return;
    busy.current = true;
    setImporting(run.id);
    setError("");
    try {
      const response = await fetch("/api/microobservatory", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ runId: run.id }) });
      const payload = await readApiResponse<{ job: JobRecord }>(response, "Could not import this observation");
      onImported(payload.job);
    } catch (error) { setError(apiErrorMessage(error, "Could not import this observation")); }
    finally { busy.current = false; setImporting(null); }
  };
  return <section className="archive-browser" aria-label="MicroObservatory data browser" aria-busy={loading}>
    <header className="archive-browser__head"><span className="micro-label"><Telescope size={15} /> PUBLIC OBSERVATIONS</span><h2>Choose a recent night</h2><p>Import original MicroObservatory FITS and the available matching darks directly into your workspace.</p></header>
    <div className="archive-alternatives"><button className="text-button" disabled={importing !== null} onClick={onHaveData}>Upload a ZIP or report</button><a className="text-button" href="https://epw.ipac.caltech.edu/checkout/" target="_blank" rel="noreferrer" aria-disabled={importing !== null} onClick={event => { if (importing) event.preventDefault(); else onCheckout(); }}>Request data from NASA <ArrowUpRight size={13} /></a></div>
    <div className="archive-browser__filters">
      <label className="archive-search"><Search size={16} /><span className="sr-only">Search target or telescope</span><input type="search" value={search} placeholder="Search target or telescope" onChange={event => { setSearch(event.target.value); setCount(6); }} /></label>
      <label><span className="sr-only">Observing night</span><select value={night} onChange={event => { setNight(event.target.value); setCount(6); }}><option value="">All recent nights</option>{nights.map(night => <option key={night} value={night}>{night}</option>)}</select></label>
      <button className="archive-refresh" title="Reload archive listing" aria-label="Reload archive listing" disabled={loading || importing !== null} onClick={reload}><RefreshCw size={16} className={loading ? "spin" : undefined} /></button>
    </div>
    {error && <div className="archive-browser__error" role="alert"><p>{error}</p><button className="text-button" disabled={loading || importing !== null} onClick={reload}>Retry loading</button></div>}
    {loading && !listing ? <div className="archive-browser__empty" role="status"><LoaderCircle className="spin" /><p>Loading recent observations…</p></div> : listing && <>
      <div className="archive-browser__caption"><span>{matches.length} observation{matches.length === 1 ? "" : "s"}</span><span>Local night · times in UT</span></div>
      <ul className="archive-runs" aria-label="Available observations">{matches.slice(0, count).map(run => <li key={run.id}>
        <div className="archive-run__identity"><strong>{run.target}</strong><span>{run.night} <span aria-hidden="true">·</span> {run.telescope}</span><small>{timeRange(run)}</small>{run.history?.map(item => <Link className="archive-run__history" key={item.id} href={`/observations/${item.id}`}>{item.submitted ? "Already submitted by you" : "Already in your workspace"} · {item.sameFrames ? "same frames" : `${item.overlap} overlapping frames`}</Link>)}</div>
        <div className="archive-run__frames"><strong>{run.frames} frames</strong><span className={run.darks ? "" : "archive-no-darks"}>{run.darks ? `${run.darks} matching darks` : "No matching darks"}</span><small>{run.exposure}s · {run.filter} · {run.camera}</small></div>
        <button className="secondary-button" aria-label={`Import ${run.target}, night ${run.night}${run.history?.length ? " again" : ""}`} disabled={importing !== null || run.frames + run.darks > 599} onClick={() => void importRun(run)}>{importing === run.id ? <LoaderCircle className="spin" /> : <Download />}{importing === run.id ? "Starting…" : run.history?.length ? "Import again" : "Import"}</button>
      </li>)}</ul>
      {!matches.length && <p className="archive-browser__empty">{listing.runs.length ? "No observations match these filters." : "No recent observations are available. Try again later or request data from NASA."}</p>}
      {matches.length > count && <button className="text-button archive-more" onClick={() => setCount(count + 12)}>Show more observations</button>}
    </>}
    <footer className="archive-browser__foot"><p>Images stay in the public archive for about four weeks. A night includes all currently listed frames with the same camera, exposure and filter. Coverage and image quality vary; review every import before reduction. Dark compatibility is checked during review.</p><a href="https://waps.cfa.harvard.edu/microobservatory/MOImageDirectory/ImageDirectory.php?SortBy=Date&SortPos=DESC&SearchFor=ExoPlanets&Type=Object&SortRange=30" target="_blank" rel="noreferrer">Open source directory <ArrowUpRight size={12} /></a>{listing && <small>Listing checked {new Date(listing.fetched_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} · cached for 5 min</small>}</footer>

  </section>;
}
