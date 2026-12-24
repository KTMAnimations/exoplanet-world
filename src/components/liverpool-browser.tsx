"use client";

import { track } from "@/lib/activity-client";

import { ArchiveSearchField } from "./archive-search-field";
import { ArchiveFrameFilter, defaultFrameRange, frameBounds } from "./archive-frame-filter";
import type { ListingPreloads } from "@/lib/listing-preloads";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ArrowLeft, ArrowUpRight, Download, Flag, LoaderCircle, Search } from "lucide-react";
import { ApiResponseError, apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { compareLiverpoolRuns, liverpoolSpanMinutes } from "@/lib/liverpool";
import { archiveNoTransit } from "@/lib/microobservatory";
import type { LiverpoolQuery, LiverpoolRun, LiverpoolListing } from "@/lib/liverpool";
import { ARCHIVE_PAGE, autoPickShown, AutoPickAll, AutoPickNote, autoPickAction, autoPickAddable, autoPickLabel } from "./auto-picks";
import type { AutoPicks } from "@/lib/auto-mode";
import type { JobRecord } from "@/lib/jobs";
import { useArchiveTransitTiming } from "@/components/archive-transit-timing";

export function LiverpoolBrowser({ onImported, queueing = false, picks, preloads, active = true }: { onImported: (job: JobRecord) => void; queueing?: boolean; picks?: AutoPicks; active?: boolean; preloads?: ListingPreloads }) {
  // Auto mode: the queue imports a picked dataset when its turn comes, so picking never waits on the server.
  // A row joins the queue only in auto mode; with it off, rows import as usual and only "Add N to queue" queues.
  const rowPicks = queueing ? picks : undefined;
  const queue = (run: LiverpoolRun) => picks?.add("liverpool", { runId: run.id, name: run.host ?? run.target, query: run.query, night: run.night, frames: run.frames });
  const press = (run: LiverpoolRun) => {
    const action = autoPickAction(rowPicks, "liverpool", run.id, run.history, Boolean(run.submissions?.length));
    if (action === "queued") return;
    if (action === "add") queue(run);
    else if (action === "remove") rowPicks!.remove("liverpool", run.id);
    else void importRun(run);
  };
  const [search, setSearch] = useState<LiverpoolQuery>({ target: "", night: "", instrument: "IO:O" });
  const [listing, setListing] = useState<LiverpoolListing | null>(null);
  const [mode, setMode] = useState<"recent" | "manual">("recent");
  const [target, setTarget] = useState("");
  const [instrument, setInstrument] = useState("");
  const [systems, setSystems] = useState("confirmed");
  const [range, setRange] = useState(defaultFrameRange);
  const [sort, setSort] = useState("coverage");
  const [limit, setLimit] = useState(ARCHIVE_PAGE);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [rowError, setRowError] = useState<{ id: string; message: string } | null>(null);
  const [checkingSubmissions, setCheckingSubmissions] = useState(false);
  const [submissionError, setSubmissionError] = useState("");
  const [confirmation, setConfirmation] = useState<LiverpoolRun | null>(null);
  const controller = useRef<AbortController | null>(null);
  const nextRefresh = useRef(0);
  useEffect(() => () => controller.current?.abort(), []);
  useEffect(() => {
    if (!active || mode !== "recent" || busy) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let retried = false;
    async function refresh() {
      let refreshDelay = 30_000;
      try {
        const signal = AbortSignal.any([abort.signal, AbortSignal.timeout(30_000)]);
        const response = await (preloads ? preloads.read("/api/liverpool", signal) : fetch("/api/liverpool", { cache: "no-store", signal }));
        const result = await readApiResponse<LiverpoolListing>(response, "Could not load Liverpool observations.");
        if (abort.signal.aborted) return;
        retried = false;
        setListing(previous => {
          if (!previous || !result.historyPending) return result;
          const verified = new Map(previous.runs.map(run => [run.id, run.submissions]));
          return { ...result, runs: result.runs.map(run => ({ ...run, submissions: verified.get(run.id) ?? run.submissions })) };
        });
        setError(""); setCheckingSubmissions(Boolean(result.historyPending)); setSubmissionError("");
        if (!result.historyPending) { nextRefresh.current = Date.now() + 30_000; return; }
        try {
          const check = await fetch("/api/liverpool?checks=1", { cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(50_000)]) });
          const checked = await readApiResponse<{ runs: Pick<LiverpoolRun, "id" | "history" | "submissions">[]; submissionCheckError?: string | null }>(check, "Could not check AAVSO submissions.");
          if (!abort.signal.aborted) {
            const statuses = new Map(checked.runs.map(run => [run.id, run]));
            setListing(previous => previous && { ...previous, runs: previous.runs.map(run => ({ ...run, ...statuses.get(run.id) })) });
            setSubmissionError(checked.submissionCheckError ?? "");
            if (!checked.submissionCheckError) nextRefresh.current = Date.now() + 30_000;
          }
        } catch (error) {
          if (!abort.signal.aborted) setSubmissionError(apiErrorMessage(error, "Could not check AAVSO submissions."));
        } finally {
          if (!abort.signal.aborted) setCheckingSubmissions(false);
        }
      } catch (error) {
        if (!abort.signal.aborted) {
          const transient = error instanceof ApiResponseError ? error.status >= 500
            : error instanceof Error && (error.name === "TypeError" || error.name === "TimeoutError");
          if (transient && !retried) {
            retried = true;
            refreshDelay = 2000;
          } else setError(apiErrorMessage(error, "Could not refresh Liverpool observations. Try again."));
        }
      } finally {
        if (!abort.signal.aborted) timer = setTimeout(() => void refresh(), refreshDelay);
      }
    }
    const remaining = nextRefresh.current - Date.now();
    if (remaining > 0) timer = setTimeout(() => void refresh(), remaining);
    else void refresh();
    return () => { abort.abort(); clearTimeout(timer); };
  }, [mode, busy, active, preloads]);
  function changeMode() {
    controller.current?.abort();
    nextRefresh.current = 0;
    setMode(previous => previous === "recent" ? "manual" : "recent");
    setListing(null); setError(""); setConfirmation(null); setLimit(ARCHIVE_PAGE); setSubmissionError(""); setCheckingSubmissions(false);
  }
  async function find() {
    if (busy) return;
    const abort = new AbortController(); controller.current = abort;
    setBusy("search"); setError(""); setListing(null); setConfirmation(null);
    try {
      const response = await fetch(`/api/liverpool?${new URLSearchParams(search)}`, { cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(95_000)]) });
      const result = await readApiResponse<LiverpoolListing>(response, "Could not search Liverpool.");
      setListing(result);
    } catch (error) { if (!abort.signal.aborted) setError(apiErrorMessage(error, "Liverpool search timed out. Try again.")); }
    finally { if (!abort.signal.aborted) setBusy(""); }
  }
  async function importRun(run: LiverpoolRun, confirmImport = false) {
    if (busy) return;
    const abort = new AbortController(); controller.current = abort;
    if (!confirmImport) track("archive");
    setBusy(run.id); setError(""); setRowError(null);
    try {
      const response = await fetch("/api/liverpool", { method: "POST", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.any([abort.signal, AbortSignal.timeout(120_000)]), body: JSON.stringify({ runId: run.id, query: run.query, confirmImport }) });
      if (response.status === 409) {
        const result = await response.json();
        if (result.confirmationRequired) { setConfirmation(run); return; }
        throw new Error(result.error || "Could not start this import.");
      }
      if (response.status === 422) {
        track("archive_error");
        // The archive refused this sequence: say why on its own row, where Import is.
        const result = await response.json().catch(() => null);
        const message = typeof result?.error === "string" ? result.error : "This sequence cannot be imported.";
        setListing(previous => previous && { ...previous, runs: previous.runs.map(item => item.id === run.id ? { ...item, import_error: message } : item) });
        return;
      }
      const result = await readApiResponse<{ job: JobRecord }>(response, "Could not import Liverpool data.");
      // The run is in the workspace now, whether its page opens or it joins the auto queue.
      setListing(previous => previous && { ...previous, runs: previous.runs.map(item => item.id === run.id && !item.history?.some(entry => entry.id === result.job.id)
        ? { ...item, history: [...(item.history ?? []), { id: result.job.id, submitted: false, overlap: 1, sameFrames: true }] } : item) });
      setConfirmation(null); onImported(result.job);
    } catch (error) {
      if (!abort.signal.aborted) track("archive_error");
      // Say it beside the Import button that was pressed, not at the top of a long list.
      if (!abort.signal.aborted) setRowError({ id: run.id, message: apiErrorMessage(error, "Could not start the import. Check your workspace before retrying.") });
    }
    finally { if (!abort.signal.aborted) setBusy(""); }
  }
  async function flag(run: LiverpoolRun) {
    if (busy) return;
    const abort = new AbortController(); controller.current = abort;
    setBusy("flag:" + run.id); setError("");
    try {
      const response = await fetch("/api/liverpool", { method: "PUT", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.any([abort.signal, AbortSignal.timeout(95_000)]), body: JSON.stringify({ runId: run.id, query: run.query, bad: !run.badData }) });
      await readApiResponse(response, "Could not save your flag.");
      setListing(previous => previous && { ...previous, runs: previous.runs.map(item => item.id === run.id ? { ...item, badData: !run.badData } : item) });
    } catch (error) { if (!abort.signal.aborted) setError(apiErrorMessage(error, "Could not save your flag.")); }
    finally { if (!abort.signal.aborted) setBusy(""); }
  }
  const { minimum, maximum } = frameBounds(range);
  const hostFilter = target.trim().toLowerCase();
  const matching = (listing?.runs ?? []).filter(run => {
    if (run.frames < minimum || run.frames > maximum) return false;
    return mode === "manual" || ((!instrument || run.camera === instrument) && (!systems || run.host_status === systems)
      && `${run.host ?? ""} ${run.target}`.toLowerCase().includes(hostFilter));
  });
  // The cached list suggests nights to reduce, so it leaves out nights it finds no usable transit in.
  // A night someone searched for by name and date is always shown.
  const runs = (mode === "recent" ? matching.filter(run => !archiveNoTransit(run)) : matching)
    .sort((a, b) => compareLiverpoolRuns(a, b, mode === "recent" ? sort : "coverage"));
  // "Add N to queue" works down the whole list, a page at a time, whether or not those rows are on screen yet.
  const takes = (run: LiverpoolRun) => autoPickAddable(picks, "liverpool", run, run.history, Boolean(run.submissions?.length));
  const addable = runs.filter(takes).slice(0, ARCHIVE_PAGE);
  const shown = autoPickShown(limit, rowPicks ? runs.findIndex(takes) : -1);
  const transitNotes = useArchiveTransitTiming(runs.slice(0, shown).filter(run => !run.timing || run.timing.label === "Transit timing unavailable"));
  return <section className="archive-browser archive-browser--liverpool" aria-label="Liverpool data browser" aria-busy={Boolean(busy)}>
    <header className="archive-browser__head">
      {mode === "manual" && <button type="button" className="text-button archive-back" disabled={Boolean(busy)} onClick={changeMode}><ArrowLeft size={16} />Browse cached</button>}
      <h2>Choose a Liverpool observation</h2>
    </header>
    {mode === "recent" ? <div className="archive-browser__filters">
      <ArchiveSearchField value={target} onChange={event => { setTarget(event.target.value); setLimit(ARCHIVE_PAGE); }} />
      <button type="button" className="secondary-button archive-find" disabled={Boolean(busy)} onClick={changeMode}>Search by night</button>
    </div> : <form className="archive-browser__filters" onSubmit={event => { event.preventDefault(); void find(); }}>
      <ArchiveSearchField required maxLength={80} value={search.target} onChange={event => setSearch({ ...search, target: event.target.value })} />
      <button className="secondary-button archive-find" disabled={Boolean(busy)}>{busy === "search" ? <LoaderCircle className="spin" /> : <Search />}Find data</button>
      <div className="archive-lco-dates">
        <label>Night<input type="date" required min="2004-01-01" max="2100-12-31" value={search.night} onChange={event => setSearch({ ...search, night: event.target.value })} /></label>
        <label>Instrument<select aria-label="Liverpool instrument" value={search.instrument} onChange={event => setSearch({ ...search, instrument: event.target.value as LiverpoolQuery["instrument"] })}><option>IO:O</option><option>RISE</option></select></label>
      </div>
    </form>}
    <div className="lco-host-controls">
      {mode === "recent" && <>
        <label>Sort by<select value={sort} onChange={event => { setSort(event.target.value); setLimit(ARCHIVE_PAGE); }}><option value="coverage">Best transit coverage</option><option value="newest">Newest observation first</option><option value="name">Host name A–Z</option></select></label>
        <label>Systems<select aria-label="Systems" value={systems} onChange={event => { setSystems(event.target.value); setLimit(ARCHIVE_PAGE); }}><option value="confirmed">Confirmed hosts</option><option value="candidate">Candidate hosts</option><option value="">All hosts</option></select></label>
        <label>Instrument<select aria-label="Liverpool instrument" value={instrument} onChange={event => { setInstrument(event.target.value); setLimit(ARCHIVE_PAGE); }}><option value="">All instruments</option><option>IO:O</option><option>RISE</option></select></label>
      </>}
      <ArchiveFrameFilter range={range} onChange={value => { setRange(value); setLimit(ARCHIVE_PAGE); }} />
    </div>
    {error && <p className="archive-browser__error" role="alert">{error}</p>}
    {confirmation && <div className="archive-browser__error" role="alert"><p>This dataset is already in your workspace. Import again?</p><button className="secondary-button" disabled={Boolean(busy)} onClick={() => setConfirmation(null)}>Cancel</button> <button className="primary-button" disabled={Boolean(busy)} onClick={() => void importRun(confirmation, true)}>Import again</button></div>}
    {mode === "recent" && !listing && !error && <div className="archive-browser__empty" role="status"><LoaderCircle className="spin" size={16} /><p>Loading observations…</p></div>}
    {mode === "recent" && listing && <div className="archive-browser__caption"><span role="status">{runs.length.toLocaleString()} cached {runs.length === 1 ? "observation" : "observations"}{listing.updating ? " · Updating index…" : ""}</span>{checkingSubmissions && <span role="status">Checking submissions…</span>}<AutoPickAll count={addable.length} disabled={Boolean(busy)} onAdd={() => { addable.forEach(queue); setLimit(shown); }} /></div>}
    {submissionError && <p className="archive-browser__error" role="status">{submissionError}</p>}
    {listing?.unavailable_reason && <p className="archive-browser__error" role="status">{listing.unavailable_reason}</p>}
    {listing?.truncated && <p className="archive-browser__error" role="status">Too many frames to verify this night. Import is unavailable.</p>}
    <ul className="archive-runs" aria-label="Liverpool observations">{runs.slice(0, shown).map(run => <li className={run.badData ? "archive-run--bad" : undefined} key={run.id}>
      <div className="archive-run__identity"><strong>{run.host ?? run.target}</strong>{(run.status === "candidate" || run.host_status === "candidate") && <small>Candidate</small>}<span>{run.night} · {run.camera}</span><small>{run.start.slice(11, 16)}–{run.end.slice(11, 16)} UT · {Math.round(liverpoolSpanMinutes(run))} min</small>{run.timing && !transitNotes[run.id]?.length && <small>{run.timing.label}</small>}{transitNotes[run.id]?.map(note => <small key={note.text} className={`archive-run__timing${note.level === "warning" ? " archive-run__timing--warning" : ""}`}>{note.text}</small>)}{run.submissions?.map(item => <a className="archive-run__history" key={item.id} href={item.url} target="_blank" rel="noreferrer">Submitted by you · {item.observedAt}</a>)}{!run.submissions?.length && run.history?.map(item => <Link className="archive-run__history" key={item.id} href={`/observations/${item.id}`}>{item.submitted ? "Submission receipt in your workspace" : "In your workspace"}</Link>)}<AutoPickNote picks={rowPicks} provider="liverpool" runId={run.id} known={run.history} /></div>
      <div className="archive-run__frames"><strong>{run.frames.toLocaleString()} frames</strong><span>Liverpool calibrated</span><small>{run.exposure}s · {run.filter}</small>{run.import_error && <small className="archive-no-darks">{run.import_error}</small>}{rowError?.id === run.id && <small className="archive-no-darks" role="alert">{rowError.message}</small>}</div>
      <div className="archive-run__actions"><button aria-label={`Import ${run.target}, ${run.filter}, ${run.night}`} className="secondary-button" disabled={Boolean(busy) || Boolean(run.import_error) || run.badData || autoPickAction(rowPicks, "liverpool", run.id, run.history, Boolean(run.submissions?.length)) === "queued"} title={run.badData ? "Undo your bad-data flag to import this dataset" : undefined} onClick={() => press(run)}>{busy === run.id ? <LoaderCircle className="spin" /> : <Download />}{busy === run.id ? <span role="status">Checking import…</span> : autoPickLabel(autoPickAction(rowPicks, "liverpool", run.id, run.history, Boolean(run.submissions?.length)), Boolean(rowPicks), Boolean(run.history?.length), queueing)}</button><button className="archive-run__flag" aria-label={`${run.badData ? "Undo bad-data flag for" : "Mark as bad data:"} ${run.target}, ${run.filter}, ${run.night}`} aria-pressed={Boolean(run.badData)} title={run.badData ? "Undo your flag for this dataset" : "Flag only this observing dataset for your account"} disabled={Boolean(busy)} onClick={() => void flag(run)}>{busy === "flag:" + run.id ? <LoaderCircle className="spin" /> : <Flag fill={run.badData ? "currentColor" : "none"} />}</button></div>
    </li>)}</ul>
    {listing && !runs.length && <p className="archive-browser__empty">{mode === "recent" ? "No cached observations match these filters." : listing.runs.length ? "No observations match the frame limits." : "No public calibrated images match this search."}</p>}
    {runs.length > shown && <button type="button" className="secondary-button archive-more" onClick={() => setLimit(shown + 2 * ARCHIVE_PAGE)}>Show more</button>}
    <footer className="archive-browser__foot">
      {mode === "recent" && listing && <div role="status">
        <p>{(listing.searched_hosts ?? 0).toLocaleString()} of {(listing.catalogue_hosts ?? 0).toLocaleString()} catalogue hosts searched so far.</p>
        {listing.next_search_at && <p>Search resumes {new Date(listing.next_search_at * 1000).toLocaleString()}.</p>}
        {listing.catalogue_date && <p>NASA catalogue updated {listing.catalogue_date}.</p>}
      </div>}
      <a href="https://telescope.ljmu.ac.uk/cgi-bin/lt_search" target="_blank" rel="noreferrer">Open source archive <ArrowUpRight size={12} /></a>
    </footer>
  </section>;
}
