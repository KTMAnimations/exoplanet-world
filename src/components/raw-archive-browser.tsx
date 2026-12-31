"use client";

import { track } from "@/lib/activity-client";

import { ArchiveSearchField } from "./archive-search-field";
import { ArchiveFrameFilter, defaultFrameRange, frameBounds } from "./archive-frame-filter";
import type { ListingPreloads } from "@/lib/listing-preloads";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { ArrowUpRight, Download, Flag, LoaderCircle } from "lucide-react";
import { ApiResponseError, apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { RAW_ARCHIVES, compareRawArchiveRuns, rawArchiveSpanMinutes, type RawArchiveListing, type RawArchiveProvider, type RawArchiveRun } from "@/lib/raw-archives";
import { archiveNoTransit } from "@/lib/microobservatory";
import { ARCHIVE_PAGE, oldestFirst, autoPickShown, AutoPickAll, AutoPickNote, autoPickAction, autoPickAddable, autoPickLabel } from "./auto-picks";
import type { AutoPicks } from "@/lib/auto-mode";
import type { JobRecord } from "@/lib/jobs";
import { useArchiveTransitTiming } from "@/components/archive-transit-timing";

function conditions(run: RawArchiveRun) {
  const parts = [];
  if (typeof run.airmass_min === "number" && typeof run.airmass_max === "number")
    parts.push(`airmass ${run.airmass_min.toFixed(2)}–${run.airmass_max.toFixed(2)}`);
  if (typeof run.seeing === "number") parts.push(`seeing ${run.seeing.toFixed(1)}″`);
  return parts.join(" · ");
}

//raw frame archive with calibration frames
export function RawArchiveBrowser({ provider, onImported, queueing = false, picks, preloads, active = true }: { provider: RawArchiveProvider; onImported: (job: JobRecord) => void; queueing?: boolean; picks?: AutoPicks; active?: boolean; preloads?: ListingPreloads }) {
  const profile = RAW_ARCHIVES[provider];
  const endpoint = `/api/${provider}`;
  //auto queue imports picked datasets in turn
  const rowPicks = queueing ? picks : undefined;
  const queue = (run: RawArchiveRun) => picks?.add(provider, { runId: run.id, name: run.host ?? run.target, query: run.query, night: run.night, frames: run.frames });
  const press = (run: RawArchiveRun) => {
    const action = autoPickAction(rowPicks, provider, run.id, run.history, Boolean(run.submissions?.length));
    if (action === "queued") return;
    if (action === "add") queue(run);
    else if (action === "remove") rowPicks!.remove(provider, run.id);
    else void importRun(run);
  };
  const [listing, setListing] = useState<RawArchiveListing | null>(null);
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
  const [confirmation, setConfirmation] = useState<RawArchiveRun | null>(null);
  const controller = useRef<AbortController | null>(null);
  const nextRefresh = useRef(0);
  useEffect(() => () => controller.current?.abort(), []);
  useEffect(() => {
    if (!active || busy) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let retried = false;
    let refreshing = false;
    async function refresh(background = false) {
      if (document.hidden || refreshing) return;
      refreshing = true;
      const priority = background ? "low" : "high";
      let refreshDelay = 30_000;
      try {
        const signal = AbortSignal.any([abort.signal, AbortSignal.timeout(30_000)]);
        const response = await (preloads ? preloads.read(endpoint, signal, priority) : fetch(endpoint, { cache: "no-store", signal, priority }));
        const result = await readApiResponse<RawArchiveListing>(response, `Could not load ${profile.label} observations.`);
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
          const check = await fetch(`${endpoint}?checks=1`, { cache: "no-store", priority: "low", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(50_000)]) });
          const checked = await readApiResponse<{ runs: Pick<RawArchiveRun, "id" | "history" | "submissions">[]; submissionCheckError?: string | null }>(check, "Could not check AAVSO submissions.");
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
          } else setError(apiErrorMessage(error, `Could not refresh ${profile.label} observations. Try again.`));
        }
      } finally {
        refreshing = false;
        if (!abort.signal.aborted) timer = setTimeout(() => void refresh(true), refreshDelay);
      }
    }
    const resume = () => {
      if (document.hidden || refreshing) return;
      clearTimeout(timer);
      const remaining = nextRefresh.current - Date.now();
      if (remaining > 0) timer = setTimeout(() => void refresh(true), remaining);
      else void refresh();
    };
    resume();
    document.addEventListener("visibilitychange", resume);
    return () => { document.removeEventListener("visibilitychange", resume); abort.abort(); clearTimeout(timer); };
  }, [busy, active, preloads, endpoint, profile.label]);
  async function importRun(run: RawArchiveRun, confirmImport = false) {
    if (busy) return;
    const abort = new AbortController(); controller.current = abort;
    if (!confirmImport) track("archive");
    setBusy(run.id); setError(""); setRowError(null);
    try {
      const response = await fetch(endpoint, { method: "POST", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.any([abort.signal, AbortSignal.timeout(120_000)]), body: JSON.stringify({ runId: run.id, query: run.query, confirmImport }) });
      if (response.status === 409) {
        const result = await response.json();
        if (result.confirmationRequired) { setConfirmation(run); return; }
        throw new Error(result.error || "Could not start this import.");
      }
      if (response.status === 422) {
        track("archive_error");
        //show archive refusal on its own row
        const result = await response.json().catch(() => null);
        const message = typeof result?.error === "string" ? result.error : "This sequence cannot be imported.";
        setListing(previous => previous && { ...previous, runs: previous.runs.map(item => item.id === run.id ? { ...item, import_error: message } : item) });
        return;
      }
      const result = await readApiResponse<{ job: JobRecord }>(response, `Could not import ${profile.label} data.`);
      setListing(previous => previous && { ...previous, runs: previous.runs.map(item => item.id === run.id && !item.history?.some(entry => entry.id === result.job.id)
        ? { ...item, history: [...(item.history ?? []), { id: result.job.id, submitted: false, overlap: 1, sameFrames: true }] } : item) });
      setConfirmation(null); onImported(result.job);
    } catch (error) {
      if (!abort.signal.aborted) track("archive_error");
      if (!abort.signal.aborted) setRowError({ id: run.id, message: apiErrorMessage(error, "Could not start the import. Check your workspace before retrying.") });
    }
    finally { if (!abort.signal.aborted) setBusy(""); }
  }
  async function flag(run: RawArchiveRun) {
    if (busy) return;
    const abort = new AbortController(); controller.current = abort;
    setBusy("flag:" + run.id); setError("");
    try {
      const response = await fetch(endpoint, { method: "PUT", headers: { "Content-Type": "application/json" },
        signal: AbortSignal.any([abort.signal, AbortSignal.timeout(95_000)]), body: JSON.stringify({ runId: run.id, query: run.query, bad: !run.badData }) });
      await readApiResponse(response, "Could not save your flag.");
      setListing(previous => previous && { ...previous, runs: previous.runs.map(item => item.id === run.id ? { ...item, badData: !run.badData } : item) });
    } catch (error) { if (!abort.signal.aborted) setError(apiErrorMessage(error, "Could not save your flag.")); }
    finally { if (!abort.signal.aborted) setBusy(""); }
  }
  const { minimum, maximum } = frameBounds(range);
  const hostFilter = target.trim().toLowerCase();
  //hide nights with no usable transit
  const runs = useMemo(() => (listing?.runs ?? []).filter(run => run.frames >= minimum && run.frames <= maximum
    && (!instrument || run.camera === instrument) && (!systems || run.host_status === systems)
    && `${run.host ?? ""} ${run.target}`.toLowerCase().includes(hostFilter) && !archiveNoTransit(run))
    .sort((a, b) => compareRawArchiveRuns(a, b, sort)), [listing, minimum, maximum, instrument, systems, hostFilter, sort]);
  //add to queue works down whole list
  const takes = (run: RawArchiveRun) => autoPickAddable(picks, provider, run, run.history, Boolean(run.submissions?.length));
  const addable = runs.filter(takes).slice(0, ARCHIVE_PAGE);
  const shown = autoPickShown(limit, rowPicks ? runs.findIndex(takes) : -1);
  const transitNotes = useArchiveTransitTiming(!active ? [] : runs.slice(0, shown).filter(run => !run.timing || run.timing.label === "Transit timing unavailable"));
  const action = (run: RawArchiveRun) => autoPickAction(rowPicks, provider, run.id, run.history, Boolean(run.submissions?.length));
  return <section className={`archive-browser archive-browser--${provider}`} aria-label={`${profile.name} data browser`} aria-busy={Boolean(busy)}>
    <header className="archive-browser__head"><h2>Choose a {profile.name} observation</h2></header>
    <div className="archive-browser__filters">
      <ArchiveSearchField value={target} onChange={event => { setTarget(event.target.value); setLimit(ARCHIVE_PAGE); }} />
    </div>
    <div className="lco-host-controls">
      <label>Sort by<select value={sort} onChange={event => { setSort(event.target.value); setLimit(ARCHIVE_PAGE); }}><option value="coverage">Best transit coverage</option><option value="newest">Newest observation first</option><option value="name">Host name A–Z</option></select></label>
      <label>Systems<select aria-label="Systems" value={systems} onChange={event => { setSystems(event.target.value); setLimit(ARCHIVE_PAGE); }}><option value="confirmed">Confirmed hosts</option><option value="candidate">Candidate hosts</option><option value="">All hosts</option></select></label>
      <label>Instrument<select aria-label={`${profile.label} instrument`} value={instrument} onChange={event => { setInstrument(event.target.value); setLimit(ARCHIVE_PAGE); }}><option value="">All instruments</option>{Object.entries(profile.instruments).map(([value, name]) => <option key={value} value={value}>{name}</option>)}</select></label>
      <ArchiveFrameFilter range={range} onChange={value => { setRange(value); setLimit(ARCHIVE_PAGE); }} />
    </div>
    {error && <p className="archive-browser__error" role="alert">{error}</p>}
    {confirmation && <div className="archive-browser__error" role="alert"><p>This dataset is already in your workspace. Import again?</p><button className="secondary-button" disabled={Boolean(busy)} onClick={() => setConfirmation(null)}>Cancel</button> <button className="primary-button" disabled={Boolean(busy)} onClick={() => void importRun(confirmation, true)}>Import again</button></div>}
    {!listing && !error && <div className="archive-browser__empty" role="status"><LoaderCircle className="spin" size={16} /><p>Loading observations…</p></div>}
    {listing && <div className="archive-browser__caption"><span role="status">{runs.length.toLocaleString()} cached {runs.length === 1 ? "observation" : "observations"}{listing.updating ? " · Updating index…" : ""}</span>{checkingSubmissions && <span role="status">Checking submissions…</span>}<AutoPickAll count={addable.length} disabled={Boolean(busy)} onAdd={() => { oldestFirst(addable).forEach(queue); setLimit(shown); }} /></div>}
    {submissionError && <p className="archive-browser__error" role="status">{submissionError}</p>}
    {listing?.unavailable_reason && <p className="archive-browser__error" role="status">{listing.unavailable_reason}</p>}
    <ul className="archive-runs" aria-label={`${profile.name} observations`}>{runs.slice(0, shown).map(run => <li className={run.badData ? "archive-run--bad" : undefined} key={run.id}>
      <div className="archive-run__identity"><strong>{run.host ?? run.target}</strong>{(run.status === "candidate" || run.host_status === "candidate") && <small>Candidate</small>}<span>{run.night} · {run.telescope}</span><small>{run.start.slice(11, 16)}–{run.end.slice(11, 16)} UT · {Math.round(rawArchiveSpanMinutes(run))} min{conditions(run) ? ` · ${conditions(run)}` : ""}</small>{run.timing && !transitNotes[run.id]?.length && <small>{run.timing.label}</small>}{transitNotes[run.id]?.map(note => <small key={note.text} className={`archive-run__timing${note.level === "warning" ? " archive-run__timing--warning" : ""}`}>{note.text}</small>)}{run.submissions?.map(item => <a className="archive-run__history" key={item.id} href={item.url} target="_blank" rel="noreferrer">Submitted by you · {item.observedAt}</a>)}{!run.submissions?.length && run.history?.map(item => <Link className="archive-run__history" key={item.id} href={`/observations/${item.id}`}>{item.submitted ? "Submission receipt in your workspace" : "In your workspace"}</Link>)}<AutoPickNote picks={rowPicks} provider={provider} runId={run.id} known={run.history} /></div>
      <div className="archive-run__frames"><strong>{run.frames.toLocaleString()} frames</strong><span>Raw, with bias, dark and flat frames</span><small>{run.exposures?.join(", ") ?? run.exposure}s · {run.filter}</small>{run.import_error && <small className="archive-no-darks">{run.import_error}</small>}{rowError?.id === run.id && <small className="archive-no-darks" role="alert">{rowError.message}</small>}</div>
      <div className="archive-run__actions"><button aria-label={`Import ${run.target}, ${run.filter}, ${run.night}`} className="secondary-button" disabled={Boolean(busy) || Boolean(run.import_error) || run.badData || action(run) === "queued"} title={run.badData ? "Undo your bad-data flag to import this dataset" : undefined} onClick={() => press(run)}>{busy === run.id ? <LoaderCircle className="spin" /> : <Download />}{busy === run.id ? <span role="status">Checking import…</span> : autoPickLabel(action(run), Boolean(rowPicks), Boolean(run.history?.length), queueing)}</button><button className="archive-run__flag" aria-label={`${run.badData ? "Undo bad-data flag for" : "Mark as bad data:"} ${run.target}, ${run.filter}, ${run.night}`} aria-pressed={Boolean(run.badData)} title={run.badData ? "Undo your flag for this dataset" : "Flag only this observing dataset for your account"} disabled={Boolean(busy)} onClick={() => void flag(run)}>{busy === "flag:" + run.id ? <LoaderCircle className="spin" /> : <Flag fill={run.badData ? "currentColor" : "none"} />}</button></div>
    </li>)}</ul>
    {listing && !runs.length && <p className="archive-browser__empty">No cached observations match these filters.</p>}
    {runs.length > shown && <button type="button" className="secondary-button archive-more" onClick={() => setLimit(shown + 2 * ARCHIVE_PAGE)}>Show more</button>}
    <footer className="archive-browser__foot">
      {listing && <div role="status">
        {provider === "noirlab" && <p>{(listing.searched_hosts ?? 0).toLocaleString()} of {(listing.catalogue_hosts ?? 0).toLocaleString()} catalogue hosts searched so far.</p>}
        {provider === "eso" && listing.screened_sequences !== undefined && <p>{listing.screened_sequences.toLocaleString()} of {listing.runs.length.toLocaleString()} sequences checked for calibration frames.</p>}
        {listing.next_search_at && <p>Search resumes {new Date(listing.next_search_at * 1000).toLocaleString()}.</p>}
      </div>}
      <a href={profile.source} target="_blank" rel="noreferrer">Open source archive <ArrowUpRight size={12} /></a>
    </footer>
  </section>;
}
