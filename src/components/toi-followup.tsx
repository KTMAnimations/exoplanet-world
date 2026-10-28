"use client";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { ArrowUpRight, LoaderCircle } from "lucide-react";
import { discoveryApi as api, discoveryErrorText as errorText } from "@/lib/discovery-client";
import { secondLookDepth } from "@/lib/second-look";
import { sectorList } from "@/lib/review-curve";
import { days, durationFit, followupReach, groundSeries, hours, utcTime, type FollowupList, type FollowupTarget, type PeriodCheck } from "@/lib/toi-followup";
import styles from "./discovery.module.css";
import local from "./toi-followup.module.css";

type View = "lost" | "gaps";
const SHOWN = 12;

export function ToiFollowup() {
  const [view, setView] = useState<View>("lost");
  const [reach, setReach] = useState("40cm");
  const [unobserved, setUnobserved] = useState(false);
  const [page, setPage] = useState(1);
  const [list, setList] = useState<FollowupList | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [checks, setChecks] = useState<Record<string, PeriodCheck>>({});
  const latest = useRef(0);
  const load = useCallback(async () => {
    const request = ++latest.current;
    try {
      const next = await api<FollowupList>(`toi-followup?${new URLSearchParams({ view, reach, page: String(page), ...(unobserved ? { unobserved: "true" } : {}) })}`);
      if (request === latest.current) { setList(next); setError(""); }
    } catch (reason) { if (request === latest.current) setError(errorText(reason)); }
  }, [view, reach, page, unobserved]);
  useEffect(() => { const timer = window.setTimeout(() => void load(), 0); return () => window.clearTimeout(timer); }, [load]);
  useEffect(() => {
    if (!open || (checks[open] && checks[open].state !== "building")) return;
    let stopped = false, timer = 0;
    const poll = async () => {
      let state: PeriodCheck;
      try { state = await api<PeriodCheck>(`toi-followup/${open}/periods`); } catch (reason) { state = { state: "failed", error: errorText(reason) }; }
      if (stopped) return;
      setChecks(all => ({ ...all, [open]: state }));
      if (state.state === "building") timer = window.setTimeout(() => void poll(), 3000);
    };
    void poll();
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [open, checks]);
  const choose = (next: () => void) => { next(); setPage(1); setList(null); setOpen(null); };
  return <ToiFollowupView view={view} reach={reach} unobserved={unobserved} page={page} list={list} error={error} open={open} checks={checks}
    onView={value => choose(() => setView(value))} onReach={value => choose(() => setReach(value))} onUnobserved={value => choose(() => setUnobserved(value))}
    onPage={value => { setPage(value); setList(null); }} onRetry={() => void load()} onOpen={toi => setOpen(current => current === toi ? null : toi)} />;
}

type ViewProps = {
  view: View; reach: string; unobserved: boolean; page: number; list: FollowupList | null; error: string; open: string | null; checks: Record<string, PeriodCheck>;
  onView: (view: View) => void; onReach: (reach: string) => void; onUnobserved: (value: boolean) => void; onPage: (page: number) => void; onRetry: () => void; onOpen: (toi: string) => void;
};

/** The follow-up lists, without data loading; rendered directly in tests. */
export function ToiFollowupView({ view, reach, unobserved, page, list, error, open, checks, onView, onReach, onUnobserved, onPage, onRetry, onOpen }: ViewProps) {
  const checked = list ? new Date(list.checked_at * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }) : null;
  return <>
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={onRetry}>Retry</button></p>}
    <div className={`${styles.toolbar} ${local.filters}`}>
      <div className={styles.tabs} aria-label="Follow-up list">
        <button aria-pressed={view === "lost"} onClick={() => onView("lost")}>Timing lost{list && <span className={styles.count}>{list.counts.lost.toLocaleString()}</span>}</button>
        <button aria-pressed={view === "gaps"} onClick={() => onView("gaps")}>Two transits{list && <span className={styles.count}>{list.counts.gaps.toLocaleString()}</span>}</button>
      </div>
      <label className={local.toggle}><input type="checkbox" checked={unobserved} onChange={event => onUnobserved(event.target.checked)} /> No ground light curves</label>
      <label className={local.filter}>Telescope<select value={reach} onChange={event => onReach(event.target.value)}>{followupReach.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
    </div>
    {list && <p className={styles.caption}>{view === "lost" ? "The next transit may come over half a transit-length from its predicted time." : "Listed period over 300 d: usually the gap between two transits, so the true period may be a fraction of it."} {list.matching.toLocaleString()} suit this telescope. NASA TOI table, {checked}; ground light curves are counted from ExoFOP, not used for timing.</p>}
    {!list ? <p className={styles.empty}><LoaderCircle size={18} className="spin" /></p> : !list.items.length ? <p className={styles.empty}>None with these filters.</p> :
      <div className={styles.tableScroll}><table className={`${styles.table} ${local.list}`}>
        <thead><tr><th>TOI</th><th>Depth</th><th>Period</th>{view === "lost" ? <><th>Next transit</th><th>Timing</th></> : <th />}<th /></tr></thead>
        <tbody>{list.items.map(item => <Fragment key={item.toi}>
          <Row item={item} view={view} open={open === item.toi} onOpen={() => onOpen(item.toi)} />
          {view === "gaps" && open === item.toi && <tr className={local.detail}><td colSpan={5}><Periods check={checks[item.toi] ?? { state: "building" }} /></td></tr>}
        </Fragment>)}</tbody>
      </table></div>}
    {list && (page > 1 || list.has_more) && <div className={styles.pagination}><button className="secondary-button" disabled={page === 1} onClick={() => onPage(page - 1)}>Previous</button><span>Page {page}</span><button className="secondary-button" disabled={!list.has_more} onClick={() => onPage(page + 1)}>Next</button></div>}
  </>;
}

function Row({ item, view, open, onOpen }: { item: FollowupTarget; view: View; open: boolean; onOpen: () => void }) {
  const next = item.next?.[0];
  return <tr>
    <td><strong>TOI-{item.toi}</strong><small>{item.disposition === "APC" ? "TESS candidate, possibly not a planet" : "TESS candidate"} · TIC {item.tic}{item.tmag != null ? ` · T ${item.tmag.toFixed(1)}` : ""}</small>{groundSeries(item.ground_series) && <small>{groundSeries(item.ground_series)}</small>}</td>
    <td data-label="Depth">{secondLookDepth(item.depth_ppm)}</td>
    <td data-label="Period">{days(item.period_days)}<small>{hours(item.duration_hours)} transit</small></td>
    {view === "lost" ? <>
      <td data-label="Next">{utcTime(next?.mid_utc ?? null)}<small>BJD {next?.mid_bjd_tdb.toFixed(4) ?? "—"}</small></td>
      <td data-label="Timing">±{hours(item.timing_sigma_hours)}<small>Observe {hours(item.window_hours)}</small></td>
    </> : <td><button className="secondary-button" aria-expanded={open} onClick={onOpen}>{open ? "Hide periods" : "Check periods"}</button></td>}
    <td><div className={styles.rowActions}>
      <a href={`/discover/investigations?${new URLSearchParams({ candidate: `TOI-${item.toi}` })}`}>Investigate</a>
      <a href={item.links.exofop} target="_blank" rel="noreferrer">ExoFOP <ArrowUpRight size={13} /></a>
    </div></td>
  </tr>;
}

export function Periods({ check }: { check: PeriodCheck }) {
  const [all, setAll] = useState(false);
  if (check.state === "building") return <p className={local.status}><LoaderCircle size={14} className="spin" /> Checking TESS light curves…</p>;
  if (check.state === "failed") return <p className={local.status} role="alert">Check failed: {check.error}</p>;
  const total = check.excluded + check.remaining.length;
  const shown = all ? check.remaining : check.remaining.slice(0, SHOWN);
  return <div className={local.periods}>
    <p>{check.excluded.toLocaleString()} of {total.toLocaleString()} periods ruled out by TESS sectors {sectorList(check.sectors)}{check.truncated ? `; periods under ${days(check.shortest_checked_days)} not checked` : ""}.</p>
    {check.catalog_transits.length < 2 && <p className={local.warning}>Only {check.catalog_transits.length} of the two catalog transits {check.catalog_transits.length === 1 ? "is" : "are"} in these light curves.</p>}
    {check.remaining.length > 0 && <table className={styles.table}>
      <thead><tr><th>Possible period</th><th>Dip length for this orbit</th><th>Next transit</th><th>Timing</th></tr></thead>
      <tbody>{shown.map(alias => <tr key={alias.n}>
        <td>{days(alias.period_days)}<small>Transit gap ÷ {alias.n}{alias.transits_seen ? ` · ${alias.transits_seen} more transit${alias.transits_seen === 1 ? "" : "s"} seen` : ""}</small></td>
        <td>{durationFit(alias.duration_ratio)}</td>
        <td>{utcTime(alias.next[0]?.mid_utc ?? null)}<small>BJD {alias.next[0]?.mid_bjd_tdb.toFixed(4) ?? "—"}</small></td>
        <td>±{hours(alias.next[0]?.sigma_hours)}</td>
      </tr>)}</tbody>
    </table>}
    {check.remaining.length > SHOWN && <button className="text-button" onClick={() => setAll(value => !value)}>{all ? "Show fewer" : `Show all ${check.remaining.length}`}</button>}
  </div>;
}
