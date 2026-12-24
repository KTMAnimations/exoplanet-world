"use client";

import { track } from "@/lib/activity-client";

import { lcoBandLabel, lcoSessions } from "@/lib/lco-sessions";
import { ArchiveSearchField } from "./archive-search-field";
import { ArchiveFrameFilter, defaultFrameRange, frameBounds } from "./archive-frame-filter";
import { LcoSessionList } from "./lco-session-list";
import type { ListingPreloads } from "@/lib/listing-preloads";

import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, ArrowUpRight, Download, Flag, LoaderCircle, RefreshCw, Search } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { archivePriority, type ArchiveListing, type ArchiveRun } from "@/lib/microobservatory";
import type { JobRecord } from "@/lib/jobs";
import type { AutoPicks } from "@/lib/auto-mode";
import { ARCHIVE_PAGE, autoPickShown, AutoPickAll, AutoPickNote, autoPickAction, autoPickAddable, autoPickLabel } from "./auto-picks";
import Link from "next/link";
import { ArchiveImportConfirmation } from "@/components/archive-import-confirmation";
import type { AavsoObservation } from "@/lib/aavso-observations";
import type { LcoQuery } from "@/lib/lco";
import { LcoRecentTargets } from "@/components/lco-recent-targets";
import { useArchiveTransitTiming } from "@/components/archive-transit-timing";

function timeRange(run: ArchiveRun) {
  const format = (value: string) => new Date(value).toLocaleTimeString([], { timeZone: "UTC", hour: "2-digit", minute: "2-digit", hour12: false });
  return `${format(run.start)}–${format(run.end)} UT`;
}

async function fetchListing(signal?: AbortSignal, search?: LcoQuery, checks = false, live = false) {
  const response = await fetch(search ? `/api/lco?${new URLSearchParams({ ...search, ...(!search.request_id ? { grouping: "night" } : {}), ...(checks ? { checks: "1" } : {}), ...(live ? {live:"1"} : {}) })}` : checks ? "/api/microobservatory?checks=1" : "/api/microobservatory", { signal, cache: "no-store" });
  return readApiResponse<ArchiveListing>(response, "Could not load the archive");
}

export function MicroObservatoryBrowser({ onImported, queueing = false, picks, provider = "microobservatory", onChooseLco, preloads, active = true }: {
  onImported: (job: JobRecord) => void;
  /** Auto mode: an import joins the queue. */
  queueing?: boolean;
  /** Auto mode: the queue's own list of datasets to import. Picking one does not wait on the server. */
  picks?: AutoPicks;
  provider?: "microobservatory" | "lco";
  onChooseLco?: () => void;
  active?: boolean; preloads?: ListingPreloads;
}) {
  const isLco = provider === "lco";
  const endpoint = isLco ? "/api/lco" : "/api/microobservatory";
  const [listing, setListing] = useState<ArchiveListing | null>(null);
  const [loading, setLoading] = useState(!isLco);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [night, setNight] = useState("");
  const [count, setCount] = useState(ARCHIVE_PAGE);
  const [importing, setImporting] = useState<string | null>(null);
  const [flagging, setFlagging] = useState<string | null>(null);
  const [refining, setRefining] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<{run:ArchiveRun;matches:AavsoObservation[];checkError?:string|null}|null>(null);
  const busy = useRef(false);
  const listingRequest = useRef<AbortController | null>(null);
  const listingLoadedAt = useRef(0);
  useEffect(() => () => listingRequest.current?.abort(), []);
  const reload = (live = false) => {
    if (loading || busy.current || isLco && !search.trim()) return;
    const previous = listing?.query;
    if (isLco && !live && listing?.cached && previous && Date.now() - listingLoadedAt.current < 300_000
      && previous.target.toLowerCase() === search.trim().toLowerCase() && previous.start === start && previous.end === end
      && !["request_id","camera","filter","site","telescope_id"].some(key => previous[key as keyof LcoQuery])
      && (!previous.page || previous.page === "0")) { setError(""); setNight(""); setCount(ARCHIVE_PAGE); return; }
    setLoading(true);
    setError("");
    if (isLco) { setNight(""); setCount(ARCHIVE_PAGE); }
    const controller = new AbortController();
    listingRequest.current = controller;
    void fetchListing(controller.signal, isLco ? { target: search.trim(), start, end, page: "0" } : undefined, false, live)
      .then(payload => { if (!controller.signal.aborted) { listingLoadedAt.current = Date.now(); setListing(payload); } })
      .catch(error => { if (!controller.signal.aborted) setError(apiErrorMessage(error, "Could not load the archive")); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
  };
  useEffect(() => {
    if (isLco) return;
    const controller = new AbortController();
    const initial = preloads ? preloads.read("/api/microobservatory", controller.signal).then(response => readApiResponse<ArchiveListing>(response, "Could not load the archive")) : fetchListing(controller.signal);
    void initial.then(payload => { if (!controller.signal.aborted) { listingLoadedAt.current = Date.now(); setListing(payload); } })
      .catch(error => { if (!controller.signal.aborted) setError(apiErrorMessage(error, "Could not load the archive")); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [isLco, preloads]);
  const historyQuery = listing?.historyPending ? listing.query : undefined;
  const microHistoryPending = !isLco && Boolean(listing?.historyPending);
  useEffect(() => {
    if (!historyQuery && !microHistoryPending) return;
    const controller = new AbortController();
    void fetchListing(controller.signal, historyQuery, true).then(checked => {
      if (controller.signal.aborted) return;
      const byId = new Map(checked.runs.map(run => [run.id, run]));
      setListing(current => current?.historyPending && current.query === historyQuery ? { ...current, historyPending: false, submissionCheckError: checked.submissionCheckError,
        runs: current.runs.map(run => { const checkedRun = byId.get(run.id); return checkedRun
          ? { ...run, history: checkedRun.history, submissions: checkedRun.submissions } : run; }) } : current);
    }).catch(() => {
      if (!controller.signal.aborted) setListing(current => current?.historyPending && current.query === historyQuery
        ? { ...current, historyPending: false, submissionCheckError: "Could not check your previous observations. Import will check again." } : current);
    });
    return () => controller.abort();
  }, [microHistoryPending, historyQuery]);
  const nights = useMemo(() => [...new Set(listing?.runs.map(run => run.night) ?? [])].sort().reverse(), [listing]);
  const [range, setRange] = useState(defaultFrameRange);
  const { minimum, maximum } = frameBounds(range);
  const matches = useMemo(() => (listing?.runs ?? []).filter(run => {
    if (night && run.night !== night) return false;
    if (!isLco) return `${run.target} ${run.telescope}`.toLowerCase().includes(search.toLowerCase().trim());
    // A partial LCO page gives only a lower bound until the full sequence is loaded.
    return minimum <= maximum && run.frames <= maximum && (run.incomplete || run.frames >= minimum);
  }).sort((a,b) => archivePriority(a) - archivePriority(b)), [listing, night, search, isLco, minimum, maximum]);
  const sessions = useMemo(() => isLco ? lcoSessions(matches) : [], [matches, isLco]);
  const [expanded, setExpanded] = useState(new Set<string>());
  // Declared after the other state so their order is unchanged.
  const [rowError, setRowError] = useState<{ id: string; message: string } | null>(null);
  const takes = (run: ArchiveRun) => !(isLco && run.refine_query) && (isLco || run.frames + run.darks <= 599)
    && autoPickAddable(picks, provider, run, run.history, Boolean(run.submissions?.length));
  // A row joins the queue only in auto mode; with it off, rows import as usual and only "Add N to queue" queues.
  const rowPicks = queueing ? picks : undefined;
  const shown = autoPickShown(count, !rowPicks ? -1 : isLco ? sessions.findIndex(group => (expanded.has(group.key) ? group.runs : [group.runs[0]]).some(takes)) : matches.findIndex(takes));
  const visibleRuns = isLco ? sessions.slice(0, shown).flatMap(group => expanded.has(group.key) ? group.runs : [group.runs[0]]) : matches.slice(0, shown);
  const transitNotes = useArchiveTransitTiming(visibleRuns.filter(run => !run.timing || run.timing.label === "Transit timing unavailable"));
  const updateFlag = (runId: string, bad: boolean) => setListing(current => current && ({ ...current,
    runs: current.runs.map(run => run.id === runId ? { ...run, badData: bad } : run) }));
  const changePage = async (query: LcoQuery, live = false) => {
    if (busy.current || loading) return;
    busy.current = true; setLoading(true); setError("");
    const controller = new AbortController();
    listingRequest.current = controller;
    try {
      const next = await fetchListing(controller.signal, query, false, live);
      if (controller.signal.aborted) return;
      listingLoadedAt.current = Date.now(); setListing(next); setNight(""); setCount(ARCHIVE_PAGE);
    }
    catch (error) { if (!controller.signal.aborted) setError(apiErrorMessage(error, "Could not load the archive page")); }
    finally { if (!controller.signal.aborted) { busy.current = false; setLoading(false); } }
  };
  const chooseRecentTarget = (query: LcoQuery) => {
    if (busy.current || loading) return;
    setSearch(query.target); setStart(query.start); setEnd(query.end);
    void changePage(query);
  };
  const showRecentTargets = (resetSearch = true) => {
    if (importing !== null || flagging !== null) return;
    listingRequest.current?.abort();
    listingRequest.current = null;
    busy.current = false;
    setLoading(false); setRefining(null); setConfirmation(null);
    setListing(null); setError(""); setNight(""); setCount(ARCHIVE_PAGE);
    if (resetSearch) { setSearch(""); setStart(""); setEnd(""); }
  };
  const refineRun = async (run: ArchiveRun) => {
    if (busy.current || loading || !run.refine_query) return;
    busy.current = true;
    setRefining(run.id);
    setLoading(true);
    setError("");
    const controller = new AbortController();
    listingRequest.current = controller;
    try {
      const next = await fetchListing(controller.signal, run.refine_query, true, true);
      if (controller.signal.aborted) return;
      const replacements = next.runs.filter(item => item.night === run.night && item.target === run.target
        && item.telescope === run.telescope && item.camera === run.camera && item.filter === run.filter
        && item.exposure === run.exposure && item.dataset_scope === run.dataset_scope)
        .map(item => ({ ...item, query: item.query ?? next.query ?? run.refine_query }));
      if (!replacements.length) throw new Error("This sequence is no longer available. Search again to refresh the observations.");
      setListing(current => current && ({ ...current, runs: current.runs.flatMap(item => item.id === run.id
        ? replacements : replacements.some(replacement => replacement.id === item.id) ? [] : [item]) }));
    } catch (error) { if (!controller.signal.aborted) setError(apiErrorMessage(error, "Could not load the full sequence. Try again.")); }
    finally { if (!controller.signal.aborted) { busy.current = false; setLoading(false); setRefining(null); } }
  };
  const flagRun = async (run: ArchiveRun) => {
    if (busy.current) return;
    busy.current = true;
    setFlagging(run.id);
    setError("");
    try {
      const response = await fetch(`${endpoint}/flags`, { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ runId: run.id, bad: !run.badData, ...(isLco ? { query: run.query ?? listing?.query } : {}) }) });
      const payload = await readApiResponse<{ bad: boolean }>(response, "Could not update your dataset flag");
      updateFlag(run.id, payload.bad);
      return payload.bad;
    } catch (error) { setError(apiErrorMessage(error, "Could not update your dataset flag")); }
    finally { busy.current = false; setFlagging(null); }
  };
  // Runs imported on this visit, by the observation each became.
  const [imported, setImported] = useState<Record<string, string>>({});
  const [indexControls, setIndexControls] = useState<HTMLElement | null>(null);
  const importRun = async (run: ArchiveRun, confirmImport = false) => {
    if (busy.current) return;
    busy.current = true;
    if (!confirmImport) track("archive");
    setImporting(run.id);
    setError(""); setRowError(null);
    try {
      const response = await fetch(endpoint, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ runId: run.id, confirmImport, ...(isLco ? { query: run.query ?? listing?.query } : {}) }) });
      if (response.status===409) {
        const data=await response.clone().json().catch(()=>null);
        if (data?.badData) updateFlag(run.id, true);
        if (data?.confirmationRequired) {setConfirmation({run: { ...run, history: data.history ?? run.history }, matches: data.matches ?? [], checkError: data.submissionCheckError});return;}
      }
      const payload = await readApiResponse<{ job: JobRecord }>(response, "Could not import this observation");
      // The run is in the workspace now, whether its page opens or it joins the auto queue.
      const added = { id: payload.job.id, submitted: false, overlap: 1, sameFrames: true };
      setListing(current => current && { ...current, runs: current.runs.map(item => item.id === run.id && !item.history?.some(entry => entry.id === added.id) ? { ...item, history: [...(item.history ?? []), added] } : item) });
      setImported(current => ({ ...current, [run.id]: payload.job.id }));
      onImported(payload.job);
    } catch (error) { track("archive_error"); setRowError({ id: run.id, message: apiErrorMessage(error, "Could not import this observation") }); } // Shown beside the pressed Import button.
    finally { busy.current = false; setImporting(null); }
  };
  // Auto mode: the queue imports a picked dataset when its turn comes.
  const press = (run: ArchiveRun) => {
    const action = autoPickAction(rowPicks, provider, run.id, run.history, Boolean(run.submissions?.length));
    if (action === "queued") return;
    if (action === "add") queue(run);
    else if (action === "remove") rowPicks!.remove(provider, run.id);
    else void importRun(run);
  };
  const queue = (run: ArchiveRun) => picks?.add(provider, { runId: run.id, name: run.target, night: run.night, frames: run.frames, ...(isLco ? { query: run.query ?? listing?.query } : {}) });
  // "Add N to queue" works down the whole list, a page at a time, whether or not those rows are on screen yet.
  const queueable = isLco ? sessions.flatMap(group => expanded.has(group.key) ? group.runs : [group.runs[0]]) : matches;
  const addable = queueable.filter(takes).slice(0, ARCHIVE_PAGE);
  const renderRun = (run: ArchiveRun, grouped: boolean) => <li key={run.id} className={run.badData ? "archive-run--bad" : undefined}>
        <div className="archive-run__identity"><strong>{grouped ? lcoBandLabel(run.filter) : run.target}{isLco && run.status === "candidate" && <span className="lco-host-badge lco-host-badge--candidate">TESS candidate</span>}</strong><span>{run.night} <span aria-hidden="true">·</span> {run.telescope}</span><small>{timeRange(run)}</small>{run.timing && !transitNotes[run.id]?.length && <small>{run.timing.label}</small>}{transitNotes[run.id]?.map(note => <small key={note.text} className={`archive-run__timing${note.level === "warning" ? " archive-run__timing--warning" : ""}`}>{note.text}</small>)}{run.submissions?.map(item=><a className="archive-run__history" key={item.id} href={item.url} target="_blank" rel="noreferrer">Submitted by you · {item.observedAt}</a>)}{!run.submissions?.length && run.history?.map(item => <Link className="archive-run__history" key={item.id} href={`/observations/${item.id}`}>{item.submitted ? "Submission receipt in your workspace" : "In your workspace"}</Link>)}</div>
        <div className="archive-run__frames"><strong>{run.frames} frames{isLco && run.incomplete ? " found" : ""}</strong><span className={!run.calibrated && !run.darks ? "archive-no-darks" : undefined}>{run.calibrated ? "LCO calibrated" : run.darks ? `${run.darks} matching darks` : "No matching darks"}</span><small>{run.exposure}s · {run.filter} · {run.camera}</small>{rowError?.id === run.id && <small className="archive-no-darks" role="alert">{rowError.message}</small>}<AutoPickNote picks={rowPicks} provider={provider} runId={run.id} known={run.history} />{run.import_error && <small className="archive-no-darks">{isLco && run.refine_query ? "Partial sequence" : run.import_error}</small>}</div>
        <div className="archive-run__actions">
          {isLco && run.refine_query ? <button className="secondary-button" aria-label={`Load full sequence for ${run.target}, night ${run.night}`} disabled={loading || importing !== null || flagging !== null || run.badData} onClick={() => void refineRun(run)}>{refining === run.id ? <LoaderCircle className="spin" /> : <Search />}{refining === run.id ? "Loading…" : "Load full sequence"}</button>
            : <button className="secondary-button" aria-label={`Import ${run.target}, night ${run.night}${isLco ? `, ${run.filter}, ${run.camera}, ${run.exposure}s` : ""}${(run.history?.length || run.submissions?.length) ? " again" : ""}`} disabled={loading || importing !== null || flagging !== null || run.badData || Boolean(run.import_error) || (!isLco && run.frames + run.darks > 599) || autoPickAction(rowPicks, provider, run.id, run.history, Boolean(run.submissions?.length)) === "queued"} title={run.badData ? "Undo your bad-data flag to import this dataset" : undefined} onClick={() => press(run)}>{importing === run.id ? <LoaderCircle className="spin" /> : <Download />}{importing === run.id ? <span role="status">Checking import…</span> : autoPickLabel(autoPickAction(rowPicks, provider, run.id, run.history, Boolean(run.submissions?.length)), Boolean(rowPicks), Boolean(run.history?.length || run.submissions?.length), queueing)}</button>}
          <button className="archive-run__flag" aria-label={`${run.badData ? "Undo bad-data flag for" : "Mark as bad data:"} ${run.target}, night ${run.night}`} aria-pressed={Boolean(run.badData)} title={run.badData ? "Undo your flag for this dataset" : "Flag only this observing dataset for your account"} disabled={loading || importing !== null || flagging !== null} onClick={() => void flagRun(run)}>{flagging === run.id ? <LoaderCircle className="spin" /> : <Flag fill={run.badData ? "currentColor" : "none"} />}</button>
        </div>
      </li>;
  if (!isLco && listing?.available === false) return <section className="archive-browser" aria-label="MicroObservatory data browser" aria-busy={loading}>
    <header className="archive-browser__head"><h2>MicroObservatory is temporarily unavailable</h2><p>{listing.unavailable_reason ?? "The source image directory could not be reached. Check again later, or choose another data source."}</p></header>
    <div className="archive-unavailable-actions">
      {onChooseLco && <button type="button" className="secondary-button" onClick={onChooseLco}>Browse LCO data</button>}
      <Link className="secondary-button" href="/observations/new">Use a ZIP or report</Link>
      <button type="button" className="text-button" disabled={loading} onClick={() => reload()}>{loading ? "Checking…" : "Check again"}</button>
    </div>
    {error && <p className="archive-browser__error" role="alert">{error}</p>}
    <footer className="archive-browser__foot"><a href="https://waps.cfa.harvard.edu/microobservatory/" target="_blank" rel="noreferrer">Check MicroObservatory status <ArrowUpRight size={12} /></a></footer>
  </section>;
  return <section className="archive-browser" aria-label={isLco ? "LCO data browser" : "MicroObservatory data browser"} aria-busy={loading}>
    <header className="archive-browser__head">{isLco && (listing || loading || error) && <button type="button" className="text-button archive-back" disabled={importing !== null || flagging !== null} onClick={() => showRecentTargets()}><ArrowLeft size={16} aria-hidden="true" />Back to datasets</button>}<h2>{isLco ? "Choose an LCO observation" : "Choose a recent night"}</h2><p>{isLco ? "Choose an observing dataset below, or search by planet or host name." : "Import original MicroObservatory FITS and the available matching darks directly into your workspace."}</p></header>
    <form className="archive-browser__filters" onSubmit={event => { event.preventDefault(); if (isLco) reload(); }}>
      <ArchiveSearchField label={isLco ? undefined : "Search target or telescope"} placeholder={isLco ? undefined : "Search target or telescope"}
        required={isLco} maxLength={isLco ? 80 : undefined} value={search} onChange={event => { setSearch(event.target.value); setCount(ARCHIVE_PAGE); if (isLco && !event.target.value.trim()) showRecentTargets(false); }} />
      {(!isLco || nights.length > 1) && <label><span className="sr-only">Observing night</span><select aria-label="Observing night" value={night} onChange={event => { setNight(event.target.value); setCount(ARCHIVE_PAGE); }}><option value="">{isLco ? "All observing nights" : "All recent nights"}</option>{nights.map(night => <option key={night} value={night}>{night}</option>)}</select></label>}
      {isLco ? <button type="submit" className="secondary-button archive-find" disabled={loading || importing !== null || flagging !== null || !search.trim()}>{loading ? <LoaderCircle className="spin" /> : <Search />}Find data</button> : <button type="button" className="archive-refresh" title="Reload archive listing" aria-label="Reload archive listing" disabled={loading || importing !== null || flagging !== null} onClick={() => reload()}><RefreshCw size={16} className={loading ? "spin" : undefined} /></button>}
    </form>
    {/* One row of filters under the one search box. The index below adds its own to it; the night range belongs to Find data. */}
    {isLco && <div className="lco-host-controls">
      <div className="archive-filter-slot" ref={setIndexControls} />
      {listing && <ArchiveFrameFilter range={range} onChange={value => { setRange(value); setCount(ARCHIVE_PAGE); }} />}
      <>
        <label className="archive-date-bound">From night<input type="date" aria-label="LCO first observing night" value={start} min="2000-01-01" max={end || "2100-12-31"} onChange={event => setStart(event.target.value)} /></label>
        <label className="archive-date-bound">To night<input type="date" aria-label="LCO last observing night" value={end} min={start || "2000-01-01"} max="2100-12-31" onChange={event => setEnd(event.target.value)} /></label>
      </>
    </div>}
    {error && <div className="archive-browser__error" role="alert"><p>{error}</p><button className="text-button" disabled={loading || importing !== null || flagging !== null} onClick={() => reload()}>Reload archive</button></div>}
    {isLco && listing?.cached && <div className="archive-browser__caption"><span>Cached results</span><button type="button" className="text-button" disabled={loading || importing !== null || flagging !== null} onClick={() => reload(true)}>Search LCO archive</button></div>}
    {listing?.submissionCheckError && <p className="archive-browser__error" role="status">{listing.submissionCheckError}</p>}
    {listing?.truncated && <p className="archive-browser__error" role="status">More observations match this search.</p>}
    {loading && !listing ? <div className="archive-browser__empty" role="status"><LoaderCircle className="spin" /><p>Loading recent observations…</p></div> : listing && <>
      <div className="archive-browser__caption"><span>{matches.length} observation{matches.length === 1 ? "" : "s"}{listing.query ? ` · ${listing.query.target}` : ""}</span>{listing.historyPending && <span role="status">Checking your previous observations…</span>}<AutoPickAll count={addable.length} disabled={loading || importing !== null || flagging !== null} onAdd={() => { addable.forEach(queue); setCount(shown); }} /></div>
      {isLco ? <LcoSessionList sessions={sessions.slice(0, shown)} expanded={expanded} setExpanded={setExpanded} renderRun={renderRun} />
        : <ul className="archive-runs" aria-label="Available observations">{visibleRuns.map(run => renderRun(run, false))}</ul>}
      {!matches.length && <p className="archive-browser__empty">{listing.runs.length ? isLco && (listing.next_query || listing.previous_query) ? "No observations on this page match these filters." : "No observations match these filters." : isLco ? listing.cached ? "No cached observations match. Search the LCO archive for more data." : "No public sequences found. Try another planet name or date range." : "No recent observations are available. Try again later or request data from NASA."}</p>}
      {(isLco ? sessions.length : matches.length) > shown && <button type="button" className="text-button archive-more" onClick={() => setCount(shown + 12)}>{isLco ? "Show more sessions" : "Show more observations"}</button>}
      {listing.previous_query && <button className="text-button archive-more" disabled={loading || importing !== null || flagging !== null} onClick={() => void changePage(listing.previous_query!, listing.cached === false)}>Newer observations</button>}
      {listing.next_query && <button className="text-button archive-more" disabled={loading || importing !== null || flagging !== null} onClick={() => void changePage(listing.next_query!, listing.cached === false)}>{loading ? "Loading…" : "Older observations"}</button>}
    </>}
    {isLco && !listing && <LcoRecentTargets query={search} controls={indexControls} queueing={queueing} picks={picks} imported={imported} range={range} onRangeChange={setRange} preloads={preloads} active={active} onChoose={chooseRecentTarget} onImport={press} onQueue={runs => runs.forEach(queue)} importError={rowError}
      onFlag={flagRun} importing={importing} flagging={flagging}
      disabled={loading || importing !== null || flagging !== null} />}
    <footer className="archive-browser__foot"><a href={isLco ? "https://archive.lco.global/" : "https://waps.cfa.harvard.edu/microobservatory/MOImageDirectory/ImageDirectory.php?SortBy=Date&SortPos=DESC&SearchFor=ExoPlanets&Type=Object&SortRange=30"} target="_blank" rel="noreferrer">Open source directory <ArrowUpRight size={12} /></a>{listing?.fetched_at && <small>Listing checked {new Date(listing.fetched_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</small>}</footer>
    {confirmation && <ArchiveImportConfirmation run={confirmation.run} matches={confirmation.matches} checkError={confirmation.checkError} onClose={()=>setConfirmation(null)} onContinue={()=>{setConfirmation(null);void importRun(confirmation.run,true);}} />}

  </section>;
}
