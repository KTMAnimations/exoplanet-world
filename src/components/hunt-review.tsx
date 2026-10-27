"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, ArrowUpRight, Check, LoaderCircle, Play, Undo2 } from "lucide-react";
import { discoveryApi as api, discoveryErrorText as errorText } from "@/lib/discovery-client";
import { secondLookDepth } from "@/lib/second-look";
import { days, durationFit, utcTime } from "@/lib/toi-followup";
import { bins, dipName, dipRange, huntFlags, huntKind, huntReasons, maskedText, sectorPlot,
  type HuntCampaign, type HuntDetail, type HuntDip, type HuntGroup, type HuntStatus } from "@/lib/hunt";
import { FieldGuide, FieldGuideButton, useFieldGuide } from "./field-guide";
import { reviewParam, rememberReview } from "@/lib/review-url";
import { Fold, showResults, useCanvas } from "./second-look-review";
import styles from "./discovery.module.css";
import local from "./second-look.module.css";
import followup from "./toi-followup.module.css";

type Review = "open" | "kept" | "dismissed";
type Action = "keep" | "dismiss" | "reset";
const reviews: [Review, string][] = [["open", "To review"], ["kept", "Kept"], ["dismissed", "Dismissed"]];
const campaigns: HuntCampaign[] = ["systems", "binaries"];
const reasons = Object.entries(huntReasons);
const flagText = (flags: string[]) => flags.map(flag => huntFlags[flag] ?? flag).join(" · ");

export function Hunt() {
  const [status, setStatus] = useState<HuntStatus | null>(null);
  const [campaign, setCampaign] = useState<HuntCampaign>("systems");
  const [review, setReview] = useState<Review>("open");
  const [hidden, setHidden] = useState(false);
  const [page, setPage] = useState(1);
  const [items, setItems] = useState<HuntDip[] | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [reviewing, setReviewing] = useState<number | null>(null);
  const latest = useRef(0);
  const loadStatus = useCallback(async () => {
    try { setStatus(await api<HuntStatus>("hunt")); } catch (reason) { setError(errorText(reason)); }
  }, []);
  const loadPage = useCallback(async () => {
    const request = ++latest.current;
    const query = new URLSearchParams({ campaign, review, page: String(page), ...(hidden ? { hidden: "true" } : {}) });
    try {
      const next = await api<{ items: HuntDip[]; has_more: boolean }>(`hunt/dips?${query}`);
      if (request === latest.current) { setItems(next.items); setHasMore(next.has_more); setError(""); }
    } catch (reason) { if (request === latest.current) setError(errorText(reason)); }
  }, [campaign, review, page, hidden]);
  useEffect(() => { const timer = window.setTimeout(() => { void loadStatus(); }, 0); return () => window.clearTimeout(timer); }, [loadStatus]);
  useEffect(() => { const timer = window.setTimeout(() => { void loadPage(); }, 0); return () => window.clearTimeout(timer); }, [loadPage]);
  // A reload during review reopens the same dip; the queue continues after it.
  useEffect(() => {
    const id = reviewParam();
    if (!id) return;
    api<HuntDip>(`hunt/dips/${id}`).then(dip => { setCampaign(dip.campaign); setItems([dip]); setHasMore(true); setReviewing(0); })
      .catch(() => rememberReview(null));
  }, []);
  const decide = async (dip: HuntDip, action: Action, reason?: string) => {
    setBusy(dip.id);
    try {
      const updated = await api<HuntDetail>(`hunt/dips/${dip.id}`, "POST", { action, ...(reason ? { reason } : {}) });
      setItems(current => current?.map(item => item.id === dip.id ? { ...item, decision: updated.decision } : item) ?? null);
      void loadStatus();
    } catch (reason) { setError(errorText(reason)); } finally { setBusy(null); }
  };
  const choose = (next: () => void) => { next(); setPage(1); setItems(null); };
  if (reviewing != null && items) return <HuntReview initial={items} start={reviewing} hasMore={hasMore} campaign={campaign} hidden={hidden}
    onExit={() => { setReviewing(null); setItems(null); void loadPage(); void loadStatus(); }} />;
  return <HuntView status={status} campaign={campaign} review={review} hidden={hidden} items={items} hasMore={hasMore} page={page} error={error} busy={busy}
    onCampaign={value => choose(() => setCampaign(value))} onReview={value => choose(() => setReview(value))} onHidden={value => choose(() => setHidden(value))}
    onPage={value => { setPage(value); setItems(null); }} onRetry={() => { void loadStatus(); void loadPage(); }}
    onDecide={(dip, action, reason) => void decide(dip, action, reason)} onStart={index => { setReviewing(index); showResults(); }} />;
}

type ViewProps = {
  status: HuntStatus | null; campaign: HuntCampaign; review: Review; hidden: boolean; items: HuntDip[] | null; hasMore: boolean; page: number;
  error: string; busy: string | null; onCampaign: (campaign: HuntCampaign) => void; onReview: (review: Review) => void; onHidden: (hidden: boolean) => void;
  onPage: (page: number) => void; onRetry: () => void; onDecide: (dip: HuntDip, action: Action, reason?: string) => void; onStart: (index: number) => void;
};

/** The dip queue, without data loading; rendered directly in tests. */
export function HuntView({ status, campaign, review, hidden, items, hasMore, page, error, busy, onCampaign, onReview, onHidden, onPage, onRetry, onDecide, onStart }: ViewProps) {
  const progress = status?.campaigns[campaign];
  return <>
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={onRetry}>Retry</button></p>}
    <div className={`${styles.toolbar} ${local.filters}`}>
      <div className={styles.tabs} aria-label="Stars searched">{campaigns.map(value => <button key={value} aria-pressed={campaign === value} onClick={() => onCampaign(value)}>
        {status?.campaigns[value].label ?? (value === "systems" ? "Known systems" : "Eclipsing binaries")}{status && <span className={styles.count}>{status.campaigns[value].review.toLocaleString()}</span>}</button>)}</div>
      <div className={styles.tabs} aria-label="Review state">{reviews.map(([value, label]) => <button key={value} aria-pressed={review === value} onClick={() => onReview(value)}>{label}</button>)}</div>
      <label className={local.toggle}><input type="checkbox" checked={hidden} onChange={event => onHidden(event.target.checked)} /> Hidden</label>
      {review === "open" && !!items?.length && <button className={`primary-button ${local.start}`} onClick={() => onStart(0)}><Play size={14} /> Start review</button>}
    </div>
    {progress && <p className={styles.caption}>{progress.searched.toLocaleString()} of {progress.targets?.toLocaleString() ?? "—"} stars searched{status?.running?.campaign === campaign ? ` · searching TIC ${status.running.tic}` : ""}.
      {campaign === "systems" ? " Known transits masked." : " Eclipses and the binary's light curve shape removed."}</p>}
    {!items ? <p className={styles.empty}><LoaderCircle size={18} className="spin" /></p> : !items.length ? <p className={styles.empty}>{review === "open" ? "None yet." : "None."}</p> :
      <div className={styles.tableScroll}><table className={`${styles.table} ${local.queue}`}><thead><tr><th>Dip</th><th>Depth</th><th>Duration</th><th>Notes</th><th /></tr></thead>
        <tbody>{items.map((item, index) => <tr key={item.id}>
          <td>{review === "open" ? <button className={local.name} onClick={() => onStart(index)}>{dipName(item)}</button> : <strong>{dipName(item)}</strong>}<small>SNR {item.snr.toFixed(1)}{item.tmag != null ? ` · T ${item.tmag.toFixed(1)}` : ""}</small></td>
          <td data-label="Depth">{secondLookDepth(item.depth_ppm)}</td>
          <td data-label="Duration">{item.duration_hours} h</td>
          <td className={local.tags}>{huntKind(item)}{item.flags.length > 0 && <small>{flagText(item.flags)}</small>}</td>
          <td><div className={styles.rowActions}>
            {item.decision ? <><span className={styles.caption}>{item.decision.decision === "keep" ? "Kept" : `Dismissed: ${huntReasons[item.decision.reason ?? "other"]}`}</span>
              <button className="text-button" disabled={busy === item.id} onClick={() => onDecide(item, "reset")}><Undo2 size={14} /> Undo</button></>
              : <button className="secondary-button" disabled={busy === item.id} onClick={() => onDecide(item, "keep")}><Check size={14} /> Keep</button>}
            <a href={item.links.exofop} target="_blank" rel="noreferrer">ExoFOP <ArrowUpRight size={13} /></a>
          </div></td>
        </tr>)}</tbody></table></div>}
    {(page > 1 || hasMore) && <div className={styles.pagination}><button className="secondary-button" disabled={page === 1} onClick={() => onPage(page - 1)}>Previous</button><span>Page {page}</span><button className="secondary-button" disabled={!hasMore} onClick={() => onPage(page + 1)}>Next</button></div>}
  </>;
}

/** One dip per screen; the cursor fetches more without skipping any. */
export function HuntReview({ initial, start, hasMore, campaign, hidden, onExit }: {
  initial: HuntDip[]; start: number; hasMore: boolean; campaign: HuntCampaign; hidden: boolean; onExit: () => void;
}) {
  const [guideOpen, toggleGuide] = useFieldGuide();
  const [queue, setQueue] = useState(initial);
  const [index, setIndex] = useState(start);
  const [more, setMore] = useState(hasMore);
  const [details, setDetails] = useState<Record<string, HuntDetail | { error: string }>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [dismissing, setDismissing] = useState(false);
  const fetching = useRef(false);
  const known = useRef(details);
  useEffect(() => { known.current = details; }, [details]);
  const current = queue[index] ?? null;
  const following = queue[index + 1] ?? null;
  useEffect(() => { rememberReview(current?.id ?? null); }, [current?.id]);
  useEffect(() => () => rememberReview(null), []);
  useEffect(() => {
    if (!more || fetching.current || !queue.length || index < queue.length - 3) return;
    fetching.current = true;
    const query = new URLSearchParams({ campaign, review: "open", after: queue[queue.length - 1].id, ...(hidden ? { hidden: "true" } : {}) });
    api<{ items: HuntDip[]; has_more: boolean }>(`hunt/dips?${query}`).then(page => {
      setQueue(list => [...list, ...page.items.filter(item => !list.some(seen => seen.id === item.id))]);
      setMore(page.has_more);
    }).catch(reason => setError(errorText(reason))).finally(() => { fetching.current = false; });
  }, [index, queue, more, campaign, hidden]);
  useEffect(() => {
    let stopped = false;
    for (const id of [current?.id, following?.id]) {
      if (!id || known.current[id]) continue;
      api<HuntDetail>(`hunt/dips/${id}`).then(detail => { if (!stopped) setDetails(all => ({ ...all, [id]: detail })); })
        .catch(reason => { if (!stopped) setDetails(all => ({ ...all, [id]: { error: errorText(reason) } })); });
    }
    return () => { stopped = true; };
  }, [current?.id, following?.id]);
  const decide = useCallback(async (action: Action, reason?: string) => {
    if (!current || busy) return;
    setBusy(true); setDismissing(false); setError("");
    try {
      const updated = await api<HuntDetail>(`hunt/dips/${current.id}`, "POST", { action, ...(reason ? { reason } : {}) });
      setQueue(list => list.map(item => item.id === updated.id ? { ...item, decision: updated.decision } : item));
      setDetails(all => ({ ...all, [updated.id]: updated }));
      if (action !== "reset") setIndex(position => position + 1);
    } catch (reason) { setError(errorText(reason)); } finally { setBusy(false); }
  }, [current, busy]);
  const step = useCallback((delta: number) => { setDismissing(false); setIndex(position => Math.max(0, Math.min(queue.length, position + delta))); }, [queue.length]);
  useEffect(() => {
    const press = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey || event.repeat || busy) return;  // keys wait for a saving decision
      if (event.target instanceof Element && event.target.closest("input, select, textarea, [contenteditable=true]")) return;
      const key = event.key.toLowerCase();
      const open = current && !current.decision;
      if (dismissing && /^[1-9]$/.test(key) && Number(key) <= reasons.length) { event.preventDefault(); void decide("dismiss", reasons[Number(key) - 1][0]); }
      else if (dismissing && key === "escape") { event.preventDefault(); setDismissing(false); }
      else if (key === "k" && open) { event.preventDefault(); void decide("keep"); }
      else if (key === "d" && open) { event.preventDefault(); setDismissing(value => !value); }
      else if (key === "u" && current?.decision) { event.preventDefault(); void decide("reset"); }
      else if (key === "arrowright" || key === "s") { event.preventDefault(); step(1); }
      else if (key === "arrowleft") { event.preventDefault(); step(-1); }
    };
    window.addEventListener("keydown", press);
    return () => window.removeEventListener("keydown", press);
  }, [current, dismissing, decide, step, busy]);
  const detail = current ? details[current.id] ?? null : null;
  return <div className={local.review}>
    <div className={local.reviewHead}>
      <button className="text-button" onClick={onExit}><ArrowLeft size={14} /> List</button>
      <FieldGuideButton open={guideOpen} onToggle={toggleGuide} />
      <span>{Math.min(index + 1, queue.length)} of {queue.length}{more ? "+" : ""}</span>
    </div>
    {guideOpen && <FieldGuide screen="dips" />}
    {error && <p className={styles.error} role="alert">{error}</p>}
    {current ? <DipReview dip={current} detail={detail} busy={busy} dismissing={dismissing} first={index === 0}
      onDecide={(action, reason) => void decide(action, reason)} onDismissing={setDismissing} onStep={step} />
      : <p className={styles.empty}>{more ? <LoaderCircle size={18} className="spin" /> : <>All dips here are reviewed. <button className="text-button" onClick={onExit}>Back to list</button></>}</p>}
  </div>;
}

type DipProps = {
  dip: HuntDip; detail: HuntDetail | { error: string } | null; busy: boolean; dismissing: boolean; first: boolean;
  onDecide: (action: Action, reason?: string) => void; onDismissing: (open: boolean) => void; onStep: (delta: number) => void;
};

/** One dip's evidence and decision, without data loading; rendered directly in tests. */
export function DipReview({ dip, detail, busy, dismissing, first, onDecide, onDismissing, onStep }: DipProps) {
  const ready = detail && !("error" in detail) ? detail : null;
  const facts = [secondLookDepth(dip.depth_ppm), `${dip.duration_hours} h`, `SNR ${dip.snr.toFixed(1)}`,
    ready?.sector != null ? `S${ready.sector}` : null, dip.tmag != null ? `T ${dip.tmag.toFixed(1)}` : null].filter(Boolean).join(" · ");
  return <>
    <div className={local.reviewTitle}>
      <div>
        <h3>{dipName(dip)}</h3>
        <p className={local.facts}>{huntKind(dip)}: {facts}</p>
        {dip.flags.length > 0 && <p className={local.reviewTags}>{flagText(dip.flags)}</p>}
        {ready && <p className={local.reviewTags}>{maskedText(ready)}</p>}
      </div>
      <a href={dip.links.exofop} target="_blank" rel="noreferrer">ExoFOP <ArrowUpRight size={13} /></a>
    </div>
    <div className={local.actions}>
      {dip.decision ? <>
        <span>{dip.decision.decision === "keep" ? "Kept" : `Dismissed: ${huntReasons[dip.decision.reason ?? "other"] ?? "Other"}`}</span>
        <button className="text-button" disabled={busy} onClick={() => onDecide("reset")}><Undo2 size={14} /> Undo<kbd>U</kbd></button>
      </> : dismissing ? <div className={local.reasons} role="group" aria-label="Dismiss reason">
        {reasons.map(([value, label], index) => <button key={value} className="secondary-button" disabled={busy} onClick={() => onDecide("dismiss", value)}>{label}<kbd>{index + 1}</kbd></button>)}
        <button className="text-button" onClick={() => onDismissing(false)}>Cancel</button>
      </div> : <>
        <button className="primary-button" disabled={busy} onClick={() => onDecide("keep")}>{busy ? <LoaderCircle className="spin" size={14} /> : <Check size={14} />} Keep<kbd>K</kbd></button>
        <button className="secondary-button" disabled={busy} onClick={() => onDismissing(true)}>Dismiss<kbd>D</kbd></button>
      </>}
      <span className={local.steps}>
        <button className="text-button" disabled={first} onClick={() => onStep(-1)}>Back<kbd>←</kbd></button>
        <button className="text-button" onClick={() => onStep(1)}>Skip<kbd>→</kbd></button>
      </span>
    </div>
    {!detail ? <div className={local.placeholder} role="status"><LoaderCircle size={16} className="spin" /> Loading the light curve…</div>
      : "error" in detail ? <div className={local.placeholder} role="alert">Light curve unavailable: {detail.error}</div>
      : !detail.cutout ? <div className={local.placeholder}>Light curves are kept only for the first six unflagged dips on a star.</div>
      : <DipPlots detail={detail} />}
    {ready && ready.groups.map((group, index) => <GroupPeriods key={index} group={group} />)}
    {ready && ready.others.length > 0 && <details className={styles.methods}><summary>Other dips on this star ({ready.others.length})</summary>
      <ul className={followup.others}>{ready.others.map(other => <li key={other.id}>BTJD {other.mid_btjd.toFixed(3)} · {secondLookDepth(other.depth_ppm)} · {other.duration_hours} h · SNR {other.snr.toFixed(1)}{other.flags.length ? ` · ${flagText(other.flags)}` : ""}</li>)}</ul>
    </details>}
  </>;
}

function DipPlots({ detail }: { detail: HuntDetail }) {
  const cutout = detail.cutout!;
  const half = Math.max(...cutout.dip.map(point => Math.abs(point[0])), detail.duration_hours);
  const range = useMemo(() => dipRange(cutout.dip, detail.depth_ppm), [cutout.dip, detail.depth_ppm]);
  const raw = useMemo(() => [{ bins: bins(cutout.raw.map(([h, f]) => [h, f])) }, { bins: bins(cutout.raw.map(([h, , r]) => [h, r])) }], [cutout.raw]);
  const rawRange = useMemo(() => dipRange(cutout.raw.map(([h, f]) => [h, f] as [number, number]), detail.depth_ppm), [cutout.raw, detail.depth_ppm]);
  const series = useMemo(() => [{ bins: bins(cutout.dip) }], [cutout.dip]);
  const group = detail.groups.find(item => item.fold?.length);
  const folded = useMemo(() => group ? [{ bins: bins(group.fold) }] : [], [group]);
  const foldHalf = group ? Math.max(...group.fold.map(point => Math.abs(point[0])), group.duration_hours) : 0;
  return <div className={`${local.plots} ${group ? "" : local.single}`}>
    <Fold className={local.transit} title="Dip" note={detail.sap_ratio != null ? `SAP depth ${Math.round(detail.sap_ratio * 100)}% of PDCSAP` : ""}
      series={series} half={half} hours={detail.duration_hours} range={range} label="Hours from mid-dip" />
    {group && <Fold title={`Folded at ${days(group.best_period_days)}`} note={`${group.members.length} dips`}
      series={folded} half={foldHalf} hours={group.duration_hours} range={range} label="Hours from mid-dip" />}
    <Fold title={<><span className={local.oddKey}>PDCSAP</span> · <span className={local.evenKey}>SAP</span></>} note="Not detrended"
      series={raw} half={24} hours={detail.duration_hours} range={rawRange} label="Hours from mid-dip" />
    <SectorFigure detail={detail} />
  </div>;
}

function SectorFigure({ detail }: { detail: HuntDetail }) {
  const [ref, frame] = useCanvas();
  const plot = useMemo(() => frame && detail.cutout?.sector.length ? sectorPlot(detail.cutout.sector, detail.mid_btjd, { ...frame, bottom: 30 }) : null, [frame, detail]);
  return <figure className={`${local.plot} ${local.timeline}`}>
    <figcaption><strong>Sector {detail.sector}</strong><span>Not detrended · dip marked</span></figcaption>
    <div ref={ref} className={local.canvas}>{frame && plot && <svg width={frame.width} height={frame.height} role="img" aria-label={`Sector ${detail.sector} light curve with the dip marked; flux in ${plot.unit}`}>
      {plot.yTicks.map(tick => <g key={tick.position}><line className={local.grid} x1={frame.left} x2={frame.width - frame.right} y1={tick.position} y2={tick.position} /><text x={frame.left - 8} y={tick.position + 4} textAnchor="end">{tick.label}</text></g>)}
      {plot.xTicks.map(tick => <text key={tick.position} x={tick.position} y={frame.height - 4} textAnchor="middle">{tick.label}</text>)}
      <path className={local.binned} d={plot.points} />
      <path className={local.marks} d={plot.mark} />
      <text transform={`translate(12 ${(frame.top + frame.height - 30) / 2}) rotate(-90)`} textAnchor="middle">{plot.unit}</text>
    </svg>}</div>
  </figure>;
}

/** Periods still allowed for dips that could be one planet, with the next predicted transits. */
export function GroupPeriods({ group }: { group: HuntGroup }) {
  const [all, setAll] = useState(false);
  const shown = all ? group.periods : group.periods.slice(0, 8);
  const total = group.excluded + group.periods.length;
  const title = group.kind === "train"
    ? `${group.best_transits} dips fit ${days(group.best_period_days)}`
    : `Two dips ${days(group.gap_days)} apart: ${group.periods.length.toLocaleString()} of ${total.toLocaleString()} periods remain`;
  return <section className={followup.periods} aria-label="Possible periods">
    <p><strong>{title}</strong>{group.truncated ? ` · periods under ${days(group.shortest_checked_days)} not checked` : ""}{group.known?.length ? ` · matches ${group.known.map(name => group.known_ratio?.[name] ? `${name}, catalogued at ${group.known_ratio[name]} × this period` : name).join(", ")}` : ""}</p>
    <div className={styles.tableScroll}><table className={styles.table}>
      <thead><tr><th>Period</th><th>Dips seen</th><th>Duration fit</th><th>Next transit</th></tr></thead>
      <tbody>{shown.map(period => <tr key={period.n}>
        <td>{days(period.period_days)}<small>Gap ÷ {period.n}</small></td>
        <td>{period.transits_seen}</td>
        <td>{durationFit(period.duration_ratio ?? null)}</td>
        <td>{utcTime(period.next?.[0]?.mid_utc ?? null)}<small>BJD {period.next?.[0]?.mid_bjd_tdb.toFixed(4) ?? "—"}</small></td>
      </tr>)}</tbody>
    </table></div>
    {group.periods.length > 8 && <button className="text-button" onClick={() => setAll(value => !value)}>{all ? "Show fewer" : `Show all ${group.periods.length}`}</button>}
  </section>;
}
