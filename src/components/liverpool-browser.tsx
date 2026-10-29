"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ArrowUpRight, Download, Flag, LoaderCircle, Search } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import type { ArchiveRun } from "@/lib/microobservatory";
import type { LiverpoolQuery } from "@/lib/liverpool";
import type { JobRecord } from "@/lib/jobs";

type Listing = { runs: ArchiveRun[]; truncated: boolean };
export function LiverpoolBrowser({ onImported }: { onImported: (job: JobRecord) => void }) {
  const [search, setSearch] = useState<LiverpoolQuery>({ target: "", night: "", instrument: "IO:O" });
  const [listing, setListing] = useState<Listing | null>(null);
  const [searched, setSearched] = useState<LiverpoolQuery | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [confirmation, setConfirmation] = useState<ArchiveRun | null>(null);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  async function find() {
    if (busy) return;
    const abort = new AbortController(); controller.current = abort;
    setBusy("search"); setError(""); setListing(null); setConfirmation(null);
    try {
      const response = await fetch(`/api/liverpool?${new URLSearchParams(search)}`, { cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(95_000)]) });
      if ([401, 403].includes(response.status)) window.dispatchEvent(new Event("discovery-locked"));
      const result = await readApiResponse<Listing>(response, "Could not search Liverpool.");
      setListing(result); setSearched({ ...search });
    } catch (error) { if (!abort.signal.aborted) setError(apiErrorMessage(error, "Liverpool search timed out. Try again.")); }
    finally { if (!abort.signal.aborted) setBusy(""); }
  }
  async function importRun(run: ArchiveRun, confirmImport = false) {
    if (busy || !searched) return;
    const abort = new AbortController(); controller.current = abort;
    setBusy(run.id); setError("");
    try {
      const response = await fetch("/api/liverpool", { method: "POST", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.any([abort.signal, AbortSignal.timeout(120_000)]), body: JSON.stringify({ runId: run.id, query: searched, confirmImport }) });
      if ([401, 403].includes(response.status)) window.dispatchEvent(new Event("discovery-locked"));
      if (response.status === 409) {
        const result = await response.json();
        if (result.confirmationRequired) { setConfirmation(run); return; }
        throw new Error(result.error || "Could not start this import.");
      }
      const result = await readApiResponse<{ job: JobRecord }>(response, "Could not import Liverpool data.");
      setConfirmation(null); onImported(result.job);
    } catch (error) { if (!abort.signal.aborted) setError(apiErrorMessage(error, "Could not start the import. Check your workspace before retrying.")); }
    finally { if (!abort.signal.aborted) setBusy(""); }
  }
  async function flag(run: ArchiveRun) {
    if (busy || !searched) return;
    setBusy("flag:" + run.id); setError("");
    try {
      const response = await fetch("/api/liverpool", { method: "PUT", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.timeout(95_000), body: JSON.stringify({ runId: run.id, query: searched, bad: !run.badData }) });
      if ([401, 403].includes(response.status)) window.dispatchEvent(new Event("discovery-locked"));
      await readApiResponse(response, "Could not save your flag.");
      setListing(previous => previous && { ...previous, runs: previous.runs.map(item => item.id === run.id ? { ...item, badData: !run.badData } : item) });
    } catch (error) { setError(apiErrorMessage(error, "Could not save your flag.")); }
    finally { setBusy(""); }
  }
  return <section className="archive-browser archive-browser--liverpool" aria-label="Liverpool data browser" aria-busy={Boolean(busy)}>
    <form className="archive-browser__filters" onSubmit={event => { event.preventDefault(); void find(); }}>
      <label className="archive-search"><Search size={16} /><span className="sr-only">Planet or host star</span><input required maxLength={80} value={search.target} placeholder="Planet or host star" onChange={event => setSearch({ ...search, target: event.target.value })} /></label>
      <label><span className="sr-only">Instrument</span><select aria-label="Liverpool instrument" value={search.instrument} onChange={event => setSearch({ ...search, instrument: event.target.value as LiverpoolQuery["instrument"] })}><option>IO:O</option><option>RISE</option></select></label>
      <label>Night<input type="date" required min="2004-01-01" max="2100-12-31" value={search.night} onChange={event => setSearch({ ...search, night: event.target.value })} /></label>
      <button className="secondary-button" disabled={Boolean(busy)}>{busy === "search" ? <LoaderCircle className="spin" /> : <Search />}Find data</button>
    </form>
    {error && <p className="form-error" role="alert">{error}</p>}
    {confirmation && <div role="alert"><p>This dataset is already in your workspace. Import again?</p><button className="secondary-button" disabled={Boolean(busy)} onClick={() => setConfirmation(null)}>Cancel</button> <button className="primary-button" disabled={Boolean(busy)} onClick={() => void importRun(confirmation, true)}>Import again</button></div>}
    {listing?.truncated && <p role="status">Too many frames to verify this night. Import is unavailable.</p>}
    <ul className="archive-runs" aria-label="Liverpool observations">{listing?.runs.map(run => <li className={run.badData ? "archive-run--flagged" : undefined} key={run.id}>
      <div className="archive-run__identity"><strong>{run.target}</strong><span>{run.night} · {run.camera}</span><small>{run.start.slice(11, 16)}–{run.end.slice(11, 16)} UT</small>{run.submissions?.map(item => <a className="archive-run__history" key={item.id} href={item.url} target="_blank" rel="noreferrer">Submitted by you · {item.observedAt}</a>)}{!run.submissions?.length && run.history?.map(item => <Link className="archive-run__history" key={item.id} href={`/observations/${item.id}`}>In your workspace</Link>)}</div>
      <div className="archive-run__frames"><strong>{run.frames.toLocaleString()} frames</strong><span>Liverpool calibrated</span><small>{run.exposure}s · {run.filter}</small>{run.import_error && <small className="archive-no-darks">{run.import_error}</small>}</div>
      <div className="archive-run__actions"><button aria-label={`Import ${run.target}, ${run.filter}, ${run.night}`} className="secondary-button" disabled={Boolean(busy) || Boolean(run.import_error) || run.badData} onClick={() => void importRun(run)}>{busy === run.id ? <LoaderCircle className="spin" /> : <Download />}{run.history?.length ? "Import again" : "Import"}</button><button className="archive-run__flag" aria-label={`${run.badData ? "Undo bad-data flag for" : "Mark as bad data:"} ${run.target}, ${run.filter}, ${run.night}`} aria-pressed={Boolean(run.badData)} disabled={Boolean(busy)} onClick={() => void flag(run)}>{busy === "flag:" + run.id ? <LoaderCircle className="spin" /> : <Flag fill={run.badData ? "currentColor" : "none"} />}</button></div>
    </li>)}</ul>
    {listing && !listing.runs.length && <p className="archive-browser__empty">No public calibrated images match this search.</p>}
    <footer className="archive-browser__foot"><a href="https://telescope.livjm.ac.uk/cgi-bin/lt_search" target="_blank" rel="noreferrer">Open source archive <ArrowUpRight size={12} /></a></footer>
  </section>;
}
