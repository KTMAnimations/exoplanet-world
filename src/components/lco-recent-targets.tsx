"use client";

import { lcoBandLabel, lcoSessions } from "@/lib/lco-sessions";
import { ArchiveFrameFilter, frameBounds, type ArchiveFrameRange } from "./archive-frame-filter";
import { LcoSessionList } from "./lco-session-list";
import type { ListingPreloads } from "@/lib/listing-preloads";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ArrowRight, Download, Flag, LoaderCircle, RefreshCw } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import type { ArchiveRun } from "@/lib/microobservatory";
import type { AutoPicks } from "@/lib/auto-mode";
import { ARCHIVE_PAGE, AutoPickAll, AutoPickNote, autoPickAction, autoPickAddable, autoPickLabel } from "./auto-picks";
import type { LcoQuery, LcoRecentListing } from "@/lib/lco";

export function LcoRecentTargets({ query = "", controls, queueing = false, picks, imported, onChoose, onImport, onQueue, onFlag, importing, importError, flagging, disabled, range, onRangeChange, preloads, active = true }: {
  /** The browser's one search box: what is typed there filters this index by host, night or telescope. */
  query?: string;
  /** Where this index's sort and filter controls are shown: the browser's one filter row. Left out, they are shown here. */
  controls?: HTMLElement | null;
  range: ArchiveFrameRange; onRangeChange: (value: ArchiveFrameRange) => void;
  importError?: { id: string; message: string } | null;
  onChoose: (query: LcoQuery) => void;
  onImport: (run: ArchiveRun) => void;
  /** Auto mode: puts these datasets in the queue. */
  onQueue?: (runs: ArchiveRun[]) => void;
  queueing?: boolean;
  picks?: AutoPicks;
  /** Runs imported on this visit, by the observation each became. */
  imported?: Record<string, string>;
  onFlag: (run: ArchiveRun) => Promise<boolean | undefined>;
  importing: string | null; flagging: string | null; disabled: boolean;
  active?: boolean; preloads?: ListingPreloads;
}) {
  const [listing, setListing] = useState<LcoRecentListing | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const filter = query.trim();
  // A new search starts from the first page again.
  const [paging, setPaging] = useState({ filter, count: 12 });
  const count = paging.filter === filter ? paging.count : 12;
  const setCount = (next: number | ((value: number) => number)) => setPaging({ filter, count: typeof next === "function" ? next(count) : next });
  const [attempt, setAttempt] = useState(0);
  const [sort, setSort] = useState("coverage");
  const [status, setStatus] = useState("confirmed");
  const [view, setView] = useState("sessions");
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [history, setHistory] = useState<Record<string, Pick<ArchiveRun, "history" | "submissions">>>({});
  const [historyFailure, setHistoryFailure] = useState<{ ids: string[]; message: string } | null>(null);
  const [submissionError, setSubmissionError] = useState("");
  // The request the list on screen answered, so a change of page is acted on once its rows have arrived.
  const [loadedQuery, setLoadedQuery] = useState("");
  const checking = useRef(new Set<string>());
  const generation = useRef(0);
  const refreshedAttempt = useRef(0);
  const loaded = useRef(false);
  const lastListing = useRef({ query: "", nextRefresh: 0 });
  const { minimum, maximum } = frameBounds(range);
  const requestQuery = new URLSearchParams({ limit: String(count), view, status, search: filter,
    sort: view === "hosts" && sort === "coverage" ? "newest" : sort, minimum_frames: String(minimum),
    ...(view === "sessions" && Number.isFinite(maximum) ? { maximum_frames: String(maximum) } : {}) }).toString();
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load(force = false, maintenance = false) {
      try {
        const cached = !force && !maintenance && (loaded.current || !!filter);
        const url = `/api/lco/recent?${requestQuery}${force ? "&refresh=true" : cached ? "&cached=true" : ""}`;
        const response = await (preloads && !force && !maintenance ? preloads.read(url, controller.signal) : fetch(url, { signal: controller.signal, cache: "no-store" }));
        const payload = await readApiResponse<LcoRecentListing>(response, "Could not load LCO hosts");
        if (controller.signal.aborted) return;
        loaded.current = true;
        setListing(payload);
        setLoadedQuery(requestQuery);
        setHistoryFailure(null);  // a failed history check is tried again with each new index
        setError("");
        const interval = payload.refreshing ? 5000 : 300000;
        lastListing.current = { query: requestQuery, nextRefresh: Date.now() + interval };
        timer = setTimeout(() => void load(false, true), interval);
      } catch (error) {
        if (!controller.signal.aborted) {
          setError(apiErrorMessage(error, "Could not load LCO hosts"));
          timer = setTimeout(() => void load(false, true), 300000);
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    const start = () => {
      const force = attempt > refreshedAttempt.current;
      refreshedAttempt.current = attempt;
      setLoading(true); void load(force, lastListing.current.query === requestQuery);
    };
    const remaining = lastListing.current.nextRefresh - Date.now();
    if (lastListing.current.query === requestQuery && remaining > 0 && attempt === refreshedAttempt.current) {
      setLoading(false);
      timer = setTimeout(() => void load(false, true), remaining);
    } else if (filter) timer = setTimeout(start, 180); else start();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [attempt, requestQuery, active, filter, preloads]);
  const targets = useMemo(() => {
    const key = filter.toLowerCase().replace(/[^a-z0-9]/g, "");
    const rows = (listing?.targets ?? []).filter(target =>
      (status === "all" || target.status === status) && target.target.toLowerCase().replace(/[^a-z0-9]/g, "").includes(key));
    return rows.sort((a, b) => (sort !== "name" ? b.observed_at.localeCompare(a.observed_at) : 0) || a.target.localeCompare(b.target, undefined, { numeric: true }));
  }, [listing, filter, sort, status]);
  const datasets = useMemo(() => {
    const key = filter.toLowerCase().replace(/[^a-z0-9]/g, "");
    return (listing?.runs ?? []).filter(run => run.query && run.frames >= minimum && run.frames <= maximum && !run.incomplete && !run.import_error
      && (status === "all" || run.status === status)
      && [run.host, run.target, run.night, run.telescope].join(" ").toLowerCase().replace(/[^a-z0-9]/g, "").includes(key))
      .map(run => history[run.id] ? { ...run, ...history[run.id] } : run);
  }, [listing, filter, status, minimum, maximum, history]);
  const sessions = useMemo(() => lcoSessions(datasets, sort), [datasets, sort]);
  const sessionTotal = listing?.matching_sessions ?? sessions.length;
  const datasetTotal = listing?.matching_datasets ?? datasets.length;
  const hostTotal = listing?.matching_hosts ?? new Set(datasets.map(run => run.host ?? run.target)).size;
  const targetTotal = listing?.matching_targets ?? targets.length;
  const unchecked = view === "sessions" ? sessions.slice(0, count).flatMap(group => expanded.has(group.key) ? group.runs : [group.runs[0]]).filter(run => !history[run.id]).map(run => run.id) : [];
  const uncheckedIds = unchecked.join(",");
  const historyError = (historyFailure && unchecked.some(id => historyFailure.ids.includes(id)) ? historyFailure.message : "") || (!unchecked.length ? submissionError : "");
  const checkingHistory = unchecked.length > 0 && !historyError;
  useEffect(() => {
    // While LCO is being checked the index reloads every few seconds and new datasets shift the
    // visible ones. A check already under way is kept, not restarted: restarting it on each reload
    // meant a slow check after Show more never finished, so "Submitted by you" never appeared.
    const failed = new Set(historyFailure?.ids);
    const ids = uncheckedIds ? uncheckedIds.split(",").filter(id => !checking.current.has(id) && !failed.has(id)) : [];
    if (!active || !ids.length) return;
    const current = generation.current;
    for (let offset = 0; offset < ids.length; offset += 48) {
      const batch = ids.slice(offset, offset + 48);
      batch.forEach(id => checking.current.add(id));
      void fetch(`/api/lco/recent?${new URLSearchParams({ checks: "1", ids: batch.join(",") })}`, { cache: "no-store" })
        .then(response => readApiResponse<{ runs: (Pick<ArchiveRun, "id" | "history" | "submissions">)[]; submissionCheckError?: string }>(response, "Could not check previous observations"))
        .then(result => {
          if (current !== generation.current) return;
          // A dataset the server's index no longer lists counts as checked, so it is not asked again.
          const found = new Map(result.runs.map(run => [run.id, run]));
          setHistory(saved => ({ ...saved, ...Object.fromEntries(batch.map(id => [id, found.get(id) ?? { history: [], submissions: [] }])) }));
          setSubmissionError(result.submissionCheckError ?? "");
        })
        .catch(() => {
          if (current === generation.current) setHistoryFailure(saved => ({ ids: [...(saved?.ids ?? []), ...batch], message: "Could not check previous observations. Import will check again." }));
        })
        .finally(() => batch.forEach(id => checking.current.delete(id)));
    }
  }, [uncheckedIds, historyFailure, active]);
  const flagDataset = async (run: ArchiveRun) => {
    const bad = await onFlag(run);
    if (typeof bad === "boolean") setListing(current => current && ({ ...current,
      runs: current.runs?.map(item => item.id === run.id ? { ...item, badData: bad } : item) }));
  };
  const past = (run: ArchiveRun) => {
    const known = history[run.id]?.history ?? run.history, job = imported?.[run.id];
    return job && !known?.some(item => item.id === job) ? [...(known ?? []), { id: job, submitted: false, overlap: 1, sameFrames: true }] : known;
  };
  const onScreen = view === "sessions" && onQueue ? sessions.slice(0, count).flatMap(group => expanded.has(group.key) ? group.runs : [group.runs[0]]) : [];
  const queueable = onScreen.filter(run => autoPickAddable(picks, "lco", run, past(run), Boolean(history[run.id]?.submissions?.length)));
  const addable = queueable.slice(0, ARCHIVE_PAGE);
  // A row joins the queue only in auto mode; with it off, rows import as usual and only "Add N to queue" queues.
  const rowPicks = queueing ? picks : undefined;
  // "Add N to queue" works down the list, and the list holds only the sessions on screen. When none of them is
  // left to add and some are queued or in the workspace, the next page is shown without a press. It stops at a
  // page of nights with nothing to import, which is where a list sorted by transit coverage ends.
  const spent = onScreen.slice(-ARCHIVE_PAGE).some(run => !run.badData && !run.import_error && (run.timing?.rank ?? 0) < 4
    && autoPickAction(picks, "lco", run.id, past(run), Boolean(history[run.id]?.submissions?.length)) !== "add");
  const advance = queueing && spent && !queueable.length && !loading && loadedQuery === requestQuery && sessionTotal > count;
  useEffect(() => {
    if (!advance) return;
    const timer = setTimeout(() => setPaging({ filter, count: count + ARCHIVE_PAGE }), 0);
    return () => clearTimeout(timer);
  }, [advance, filter, count]);
  const shown = (row: ReactNode) => controls ? createPortal(row, controls) : <div className="lco-host-controls">{row}</div>;
  const reload = () => { generation.current += 1; checking.current.clear(); setHistory({}); setHistoryFailure(null); setSubmissionError(""); setLoading(true); setError(""); setAttempt(value => value + 1); };
  return <div aria-label="LCO exoplanet hosts" aria-busy={loading}>
    <div className="archive-browser__caption"><span>Importable LCO observations</span><AutoPickAll count={addable.length} disabled={disabled} onAdd={() => onQueue?.(addable)} /><button type="button" className="archive-refresh" aria-label="Refresh LCO host index" disabled={loading || disabled} onClick={reload}><RefreshCw size={16} className={loading ? "spin" : undefined} /></button></div>
    {loading && !listing && <div className="archive-browser__empty" role="status"><LoaderCircle className="spin" /><p>Loading the LCO host index…</p></div>}
    {error && <p className="archive-browser__error" role="alert">{error} Search is still available above.</p>}
    {view === "sessions" && checkingHistory && <p className="lco-host-index-status" role="status">Checking your previous observations…</p>}
    {view === "sessions" && historyError && <p className="archive-browser__error" role="status">{historyError}</p>}
    {listing?.stale && <p className="archive-browser__error" role="status">{listing.notice || "LCO is unavailable. Showing saved matches."}</p>}
    {listing && <>
      <div className="lco-index-view" aria-label="LCO browse view">
        <button type="button" className="text-button" aria-pressed={view === "sessions"} onClick={() => { setView("sessions"); setCount(12); }}>Observing sessions</button>
        <button type="button" className="text-button" aria-pressed={view === "hosts"} onClick={() => { setView("hosts"); setCount(12); }}>Browse hosts</button>
      </div>
      {controls !== null && shown(<>
        <label>Sort by<select aria-label="Sort LCO hosts" value={sort} onChange={event => { setSort(event.target.value); setCount(12); }}><option value="coverage">{view === "sessions" ? "Best transit coverage" : "Default (newest)"}</option><option value="newest">Newest observation first</option><option value="name">Host name A–Z</option></select></label>
        <label>Systems<select aria-label="Filter LCO host status" value={status} onChange={event => { setStatus(event.target.value); setCount(12); }}><option value="all">Confirmed + candidates</option><option value="confirmed">Confirmed hosts</option><option value="candidate">TESS candidates</option></select></label>
        {view === "sessions" && <ArchiveFrameFilter range={range} onChange={value => { onRangeChange(value); setCount(12); }} />}
      </>)}
      <p className="lco-host-index-status" role="status">{view === "sessions" ? sessionTotal.toLocaleString() + (sessionTotal === 1 ? " session · " : " sessions · ") + datasetTotal.toLocaleString() + (datasetTotal === 1 ? " dataset across " : " datasets across ") + hostTotal.toLocaleString() + (hostTotal === 1 ? " host" : " hosts") : targetTotal.toLocaleString() + " hosts with public data"}{listing.refreshing && " · Checking archive…"}{listing.fetched_at && <> · Index updated <time dateTime={listing.fetched_at}>{new Date(listing.fetched_at).toLocaleString()}</time></>}</p>
      {view === "sessions" ? <>
        <LcoSessionList sessions={sessions.slice(0, count)} expanded={expanded} setExpanded={setExpanded} renderRun={(run, grouped) => <li key={run.id} className={run.badData ? "archive-run--bad" : undefined}>
          <div className="archive-run__identity"><strong>{grouped ? lcoBandLabel(run.filter) : run.host ?? run.target}{run.status === "candidate" && <span className="lco-host-badge lco-host-badge--candidate">TESS candidate</span>}</strong>{!grouped && <span>{run.night} · {run.site} · {run.telescope}</span>}<small>{new Date(run.start).toLocaleTimeString([], { timeZone: "UTC", hour: "2-digit", minute: "2-digit", hour12: false })}–{new Date(run.end).toLocaleTimeString([], { timeZone: "UTC", hour: "2-digit", minute: "2-digit", hour12: false })} UT</small>{run.timing && <small>{run.timing.label}</small>}{(history[run.id]?.submissions ?? run.submissions)?.map(item => <a className="archive-run__history" key={item.id} href={item.url} target="_blank" rel="noreferrer">Submitted by you · {item.observedAt}</a>)}{!(history[run.id]?.submissions ?? run.submissions)?.length && past(run)?.map(item => <Link className="archive-run__history" key={item.id} href={`/observations/${item.id}`}>{item.submitted ? "Submission receipt in your workspace" : "In your workspace"}</Link>)}</div>
          <div className="archive-run__frames"><strong>{run.frames.toLocaleString()} frames</strong><span>LCO calibrated</span><small>{run.exposure}s · {run.filter} · {run.camera}{(run.request_ids?.length ?? 0) > 1 && <> · {run.request_ids!.length} requests</>}</small>{importError?.id === run.id && <small className="archive-no-darks" role="alert">{importError.message}</small>}<AutoPickNote picks={rowPicks} provider="lco" runId={run.id} known={past(run)} /></div>
          <div className="archive-run__actions">
            <button type="button" className="secondary-button" disabled={disabled || run.badData || autoPickAction(rowPicks, "lco", run.id, past(run), Boolean(history[run.id]?.submissions?.length)) === "queued"} onClick={() => onImport(run)} aria-label={"Import " + run.target + ", night " + run.night + ", " + run.camera + ", " + run.filter + ", " + run.exposure + "s" + ((past(run)?.length || history[run.id]?.submissions?.length) ? " again" : "")}>{importing === run.id ? <LoaderCircle className="spin" /> : <Download size={14} />}{importing === run.id ? <span role="status">Checking import…</span> : autoPickLabel(autoPickAction(rowPicks, "lco", run.id, past(run), Boolean(history[run.id]?.submissions?.length)), Boolean(rowPicks), Boolean(past(run)?.length || history[run.id]?.submissions?.length), queueing)}</button>
            <button type="button" className="archive-run__flag" disabled={disabled} aria-pressed={Boolean(run.badData)} aria-label={(run.badData ? "Undo bad-data flag for " : "Mark dataset as bad: ") + run.target + ", night " + run.night + ", " + run.camera + ", " + run.filter + ", " + run.exposure + "s"} title={run.badData ? "Undo your flag for this dataset" : "Flag only this observing dataset for your account"} onClick={() => void flagDataset(run)}>{flagging === run.id ? <LoaderCircle className="spin" /> : <Flag size={14} fill={run.badData ? "currentColor" : "none"} />}</button>
          </div>
        </li>} />
        {!datasets.length && <p className="archive-browser__empty">{filter || status !== "all" || minimum > 5 || Number.isFinite(maximum) ? "No verified datasets match these filters." : listing.refreshing || listing.pending_sequences ? "Checking observing runs and counting their full sequences. Importable datasets appear here when verified." : "No verified datasets yet. Search by name above, or browse hosts."}</p>}
        {sessionTotal > count && <button type="button" className="text-button archive-more" disabled={loading} onClick={() => setCount(value => value + 24)}>Show more sessions ({sessionTotal - count} remaining)</button>}
        <p className="lco-host-index-status">Within a session, comparable transit coverage is ordered by passband and frame count. Standard red filters appear first.</p>
        <p className="lco-host-index-status">Only complete, public calibrated sequences with at least five frames appear here. {Boolean(listing.pending_sequences) && <>{listing.pending_sequences} observing runs still being checked. </>}{Boolean(listing.excluded_sequences) && <>{listing.excluded_sequences} runs excluded for too few frames. </>}</p>
      </> : <>
      <ul className="archive-runs" aria-label="Exoplanet hosts with public LCO data">{targets.slice(0, count).map(target => <li key={target.target}>
        <div className="archive-run__identity"><strong>{target.target}{target.status === "candidate" && <span className="lco-host-badge lco-host-badge--candidate">TESS candidate</span>}</strong><span>{target.telescope}</span><small>{target.filter} · {target.camera}</small></div>
        <div className="archive-run__frames"><span>Observed night</span><strong><time dateTime={target.night}>{target.night}</time></strong></div>
        <div className="archive-run__actions"><button type="button" className="secondary-button" disabled={disabled} onClick={() => onChoose(target.query)} aria-label={"View observations of " + target.target}>View observations <ArrowRight size={14} /></button></div>
      </li>)}</ul>
      {!targets.length && <p className="archive-browser__empty">{filter || status !== "all" ? "No indexed hosts match these filters." : listing.refreshing ? "Checking for public observations. Matches appear here as they are verified." : "No matches have been indexed yet. Search by name above."}</p>}
      {targetTotal > count && <button type="button" className="text-button archive-more" disabled={loading} onClick={() => setCount(value => value + 24)}>Show more hosts ({targetTotal - count} remaining)</button>}
      </>}
      {listing.partial && listing.total_hosts != null && <p className="lco-host-index-status">{(listing.checked_hosts ?? 0).toLocaleString()} of {listing.total_hosts.toLocaleString()} catalogue hosts searched so far.{listing.request_budget_remaining === 0 && " Automatic checks resume as LCO’s request allowance renews."}</p>}
      {listing.catalog_updated_at && <p className="lco-host-index-status">NASA catalogue updated <time dateTime={listing.catalog_updated_at}>{listing.catalog_updated_at}</time>.</p>}
    </>}
  </div>;
}
