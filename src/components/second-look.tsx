"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ArrowUpRight, LoaderCircle, RefreshCw, Search, Undo2 } from "lucide-react";
import { discoveryApi as api, discoveryErrorText as errorText } from "@/lib/discovery-client";
import { secondLookDepth, secondLookReasons, secondLookValidation, type SecondLookSignal, type SecondLookStatus } from "@/lib/second-look";
import styles from "./discovery.module.css";
import local from "./second-look.module.css";

type Review = "open" | "investigated" | "dismissed";
const reviews: [Review, string][] = [["open", "To review"], ["investigated", "Investigated"], ["dismissed", "Dismissed"]];
const statisticLabels: [string, string, (value: number) => string][] = [
  ["tce_bin_oedp_stat", "Odd/even depth statistic", value => value.toFixed(2)],
  ["tce_ws_maxmes", "Secondary eclipse MES", value => value.toFixed(1)],
  ["tce_albedo_stat", "Secondary albedo statistic", value => `${value.toFixed(1)}σ`],
  ["tce_dicco_msky", "Centroid offset", value => `${value.toFixed(1)}″`],
  ["tce_dicco_msky_err", "Centroid offset uncertainty", value => value < 0 ? "Not measured" : `${value.toFixed(1)}″`],
  ["tce_cap_stat", "Core aperture statistic", value => value.toFixed(1)],
  ["tce_hap_stat", "Halo aperture statistic", value => value.toFixed(1)],
  ["boot_fap", "Bootstrap false-alarm probability", value => value < 0 ? "Not computed" : value === 0 ? "0" : value.toExponential(1)],
  ["tce_impact", "Impact parameter", value => value.toFixed(2)],
  ["tce_sradius", "Stellar radius (SPOC)", value => `${value.toFixed(2)} R☉`],
];

export function SecondLook() {
  const [status, setStatus] = useState<SecondLookStatus | null>(null);
  const [items, setItems] = useState<SecondLookSignal[] | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [page, setPage] = useState(1);
  const [review, setReview] = useState<Review>("open");
  const [tag, setTag] = useState("");
  const [hidden, setHidden] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [open, setOpen] = useState<SecondLookSignal | null>(null);
  const latest = useRef(0);
  // A reload keeps the previous complete index usable, so the queue stays visible.
  const ready = Boolean(status?.counts) && status?.state !== "empty";

  const loadStatus = useCallback(async () => {
    try { setStatus(await api<SecondLookStatus>("second-look")); setError(""); } catch (reason) { setError(errorText(reason)); }
  }, []);
  const loadPage = useCallback(async () => {
    const request = ++latest.current;
    const query = new URLSearchParams({ page: String(page), review, ...(tag ? { tag } : {}), ...(hidden ? { hidden: "true" } : {}) });
    try {
      const next = await api<{ items: SecondLookSignal[]; has_more: boolean }>(`second-look/signals?${query}`);
      if (request === latest.current) { setItems(next.items); setHasMore(next.has_more); setError(""); }
    } catch (reason) { if (request === latest.current) setError(errorText(reason)); }
  }, [page, review, tag, hidden]);
  useEffect(() => {
    const initial = window.setTimeout(() => void loadStatus(), 0);
    // Only a load in progress changes the status; finished states are stable.
    const timer = window.setInterval(() => { if (!document.hidden && status?.state === "loading") void loadStatus(); }, 4000);
    return () => { window.clearTimeout(initial); window.clearInterval(timer); };
  }, [loadStatus, status?.state]);
  useEffect(() => {
    if (!ready) return;
    const initial = window.setTimeout(() => void loadPage(), 0);
    return () => window.clearTimeout(initial);
  }, [ready, loadPage]);

  const refresh = async () => {
    setBusy("refresh");
    try { setStatus(await api<SecondLookStatus>("second-look", "POST", { action: "refresh" })); } catch (reason) { setError(errorText(reason)); } finally { setBusy(null); }
  };
  const decide = async (signal: SecondLookSignal, action: "investigate" | "dismiss" | "reset", reason?: string) => {
    setBusy(signal.id);
    try {
      const updated = await api<SecondLookSignal>(`second-look/signals/${signal.id}`, "POST", { action, ...(reason ? { reason } : {}) });
      setItems(current => current?.map(item => item.id === signal.id ? updated : item) ?? null);
      if (open?.id === signal.id) setOpen(current => current && { ...current, ...updated });
      void loadStatus();
    } catch (reason) { setError(errorText(reason)); } finally { setBusy(null); }
  };
  const inspect = async (signal: SecondLookSignal) => {
    if (open?.id === signal.id) { setOpen(null); return; }
    setOpen(signal);
    try { setOpen(await api<SecondLookSignal>(`second-look/signals/${signal.id}`)); } catch (reason) { setError(errorText(reason)); }
  };
  const choose = (next: () => void) => { next(); setPage(1); setOpen(null); };
  return <SecondLookView status={status} items={items} hasMore={hasMore} page={page} review={review} tag={tag} hidden={hidden}
    error={error} busy={busy} open={open} onRefresh={() => void refresh()} onRetry={() => { void loadStatus(); void loadPage(); }}
    onReview={value => choose(() => setReview(value))} onTag={value => choose(() => setTag(value))}
    onHidden={value => choose(() => setHidden(value))} onPage={setPage}
    onInspect={item => void inspect(item)} onDecide={(item, action, reason) => void decide(item, action, reason)} />;
}

type Action = "investigate" | "dismiss" | "reset";
type ViewProps = {
  status: SecondLookStatus | null; items: SecondLookSignal[] | null; hasMore: boolean; page: number; review: Review; tag: string;
  hidden: boolean; error: string; busy: string | null; open: SecondLookSignal | null; onRefresh: () => void; onRetry: () => void;
  onReview: (review: Review) => void; onTag: (tag: string) => void; onHidden: (hidden: boolean) => void; onPage: (page: number) => void;
  onInspect: (item: SecondLookSignal) => void; onDecide: (item: SecondLookSignal, action: Action, reason?: string) => void;
};

/** The Second look queue, without data loading; rendered directly in tests. */
export function SecondLookView({ status, items, hasMore, page, review, tag, hidden, error, busy, open, onRefresh, onRetry, onReview, onTag, onHidden, onPage, onInspect, onDecide }: ViewProps) {
  const ready = Boolean(status?.counts) && status?.state !== "empty";
  const loading = status?.state === "loading";
  const rules = new Map(status?.rules.map(rule => [rule.id, rule]) ?? []);
  const validation = status ? secondLookValidation(status) : null;
  const counts = status?.counts;
  return <>
    <section className={styles.surveyCard} aria-live="polite" aria-label="SPOC second look status">
      <div className={styles.surveyCardHead}>
        <span className="micro-label">SPOC second look</span>
        <span className={styles.surveyState} data-state={status?.state === "loading" ? "working" : status?.state === "failed" ? "waiting" : "idle"}><i aria-hidden="true" />{!status ? "Loading" : status.state === "loading" ? "Loading lists" : status.state === "ready" ? "Ready" : status.state === "failed" ? "Unavailable" : "Not loaded"}</span>
      </div>
      <div className={styles.surveyCardBody}>
        <div>
          <h3>{counts ? `${counts.rejected.toLocaleString()} SPOC signals that never became TOIs` : "Signals SPOC detected that never became TOIs"}</h3>
          <p>SPOC&apos;s pipeline detected each of these, but the TESS team did not make it a TOI. Most were rejected correctly; a few may be planets the triage missed. Triage reads SPOC&apos;s own validation statistics: hidden signals are clear binaries or artifacts, and tags show why the rest may have been rejected.</p>
          {validation && <p className={local.validation}>On TOIs with known outcomes, hiding removed {validation.planetsHidden} of {validation.planets} confirmed planets ({(100 * validation.planetsHidden / validation.planets).toFixed(1)}%) and {validation.falsePositivesHidden} of {validation.falsePositives} false positives ({(100 * validation.falsePositivesHidden / validation.falsePositives).toFixed(0)}%).</p>}
          {status?.state === "loading" && <div className="run-progress"><div className="run-progress__label"><span>Downloading SPOC&apos;s lists and NASA&apos;s TOI catalog</span></div><span className="run-meter run-meter--indeterminate"><i /></span></div>}
          {status?.message && status.state !== "loading" && <p className={styles.pauseNote}>{status.message}</p>}
        </div>
        {counts && <div className={styles.activityTotal}><strong>{(counts.rejected - counts.hidden).toLocaleString()}</strong><span>to review · {counts.hidden.toLocaleString()} hidden</span></div>}
      </div>
      <div className={styles.surveyCardActions}>
        <button className={ready ? "secondary-button" : "primary-button"} disabled={!status || status.state === "loading" || busy === "refresh"} onClick={onRefresh}>{busy === "refresh" || loading ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}{loading ? "Loading lists…" : ready ? "Reload lists" : "Load SPOC's lists"}</button>
        {status?.loaded_at && <span className={styles.caption}>Loaded {new Date(status.loaded_at * 1000).toLocaleString()}{status.sources?.map(source => <span key={source.run}> · <a href={source.url}>{source.run.split("-").slice(1).join("–")} list ↗</a></span>)}</span>}
        {status && <span className={styles.caption}>Your reviews: {status.reviewed.investigate} investigated · {status.reviewed.dismiss} dismissed</span>}
      </div>
    </section>
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={onRetry}>Retry</button></p>}
    {ready && status && <>
      <div className={styles.resultsHeading}><h3>Signals</h3><span>Clean signals first, then rescue tags, then flags; strongest first within each</span></div>
      <div className={`${styles.toolbar} ${local.filters}`}>
        <div className={styles.tabs} aria-label="Review state">{reviews.map(([value, label]) => <button key={value} aria-pressed={review === value} onClick={() => onReview(value)}>{label}</button>)}</div>
        <label className={local.filter}>Tag<select value={tag} onChange={event => onTag(event.target.value)}><option value="">All signals</option>{status.rules.filter(rule => hidden || rule.kind !== "hide").map(rule => <option key={rule.id} value={rule.id}>{rule.label}{counts?.tags[rule.id] ? ` (${counts.tags[rule.id].toLocaleString()})` : ""}</option>)}</select></label>
        <label className={local.toggle}><input type="checkbox" checked={hidden} onChange={event => onHidden(event.target.checked)} /> Include hidden</label>
      </div>
      {!items ? <p className={styles.empty}><LoaderCircle size={18} className="spin" /> Loading signals…</p> : !items.length ? <p className={styles.empty}>{review === "open" ? "No signals left to review with these filters." : `No ${review} signals yet.`}</p> :
        <div className={styles.tableScroll}><table className={`${styles.table} ${local.queue}`}><thead><tr><th>Signal</th><th>Period</th><th>Depth</th><th>Tags</th><th /></tr></thead><tbody>{items.map(item => <SignalRow key={item.id} item={item} open={open?.id === item.id ? open : null} rules={rules} busy={busy === item.id} onInspect={() => onInspect(item)} onDecide={(action, reason) => onDecide(item, action, reason)} />)}</tbody></table></div>}
      {(page > 1 || hasMore) && <div className={styles.pagination}><button className="secondary-button" disabled={page === 1} onClick={() => onPage(page - 1)}>Previous</button><span>Page {page}</span><button className="secondary-button" disabled={!hasMore} onClick={() => onPage(page + 1)}>Next</button></div>}
      <details className={styles.methods}><summary>How triage works</summary>
        <p>Signals come from SPOC&apos;s published multi-sector threshold-crossing events. A signal is excluded when NASA&apos;s TOI catalog lists a TOI, or NASA&apos;s planet table a confirmed planet, on the same star at the same period, half or double, or a third or triple of it. A TOI or planet at that period on another star within 2.5′ is matched by TIC position and tagged. Tags use only SPOC&apos;s published statistics; nothing is re-measured here. Investigate measures the signal independently at SPOC&apos;s ephemeris with the transit and pixel checks in Investigations.</p>
        <dl className={local.rules}>{status.rules.map(rule => <div key={rule.id}><dt><span className={local.tag} data-kind={rule.kind}>{rule.label}</span></dt><dd>{rule.description} {rule.kind === "hide" ? "Hidden by default." : rule.kind === "rescue" ? "A reason the pipeline may have missed a planet." : "Sorted after clean signals."}</dd></div>)}</dl>
      </details>
    </>}
  </>;
}

function SignalRow({ item, open, rules, busy, onInspect, onDecide }: {
  item: SecondLookSignal; open: SecondLookSignal | null; rules: Map<string, { kind: string; label: string; description: string }>; busy: boolean;
  onInspect: () => void; onDecide: (action: Action, reason?: string) => void;
}) {
  const [reason, setReason] = useState("");
  const decision = item.decision;
  return <>
    <tr>
      <td><strong>TIC {item.tic}.{String(item.planet).padStart(2, "0")}</strong><small>MES {item.mes?.toFixed(1) ?? "—"} · {item.transits} transit{item.transits === 1 ? "" : "s"}{item.radius_earth != null ? ` · ${item.radius_earth.toFixed(1)} R⊕` : ""}</small></td>
      <td data-label="Period">{item.period_days != null ? `${item.period_days.toFixed(4)} days` : "—"}</td>
      <td data-label="Depth">{secondLookDepth(item.depth_ppm)}</td>
      <td><div className={local.tags}>{item.tags.length ? item.tags.map(tag => <span key={tag} className={local.tag} data-kind={rules.get(tag)?.kind} title={rules.get(tag)?.description}>{rules.get(tag)?.label ?? tag}</span>) : <span className={local.tag} data-kind="clean">No flags</span>}</div>{item.context?.neighbor && <small>Same period as {item.context.neighbor.name} ({item.context.neighbor.disposition === "KNOWN" ? "confirmed planet" : item.context.neighbor.disposition}) on TIC {item.context.neighbor.tic}, {Math.round(item.context.neighbor.separation_arcsec)}″ away</small>}</td>
      <td><div className={styles.rowActions}>
        {decision?.decision === "investigate" && decision.investigation_id ? <Link href={`/investigations/${decision.investigation_id}`}>Open investigation <ArrowUpRight size={14} /></Link>
          : decision?.decision === "dismiss" ? <span className={styles.caption}>Dismissed · {secondLookReasons[decision.reason ?? "other"]}</span>
          : <><button className="secondary-button" disabled={busy} onClick={() => onDecide("investigate")}>{busy ? <LoaderCircle className="spin" size={14} /> : <Search size={14} />} Investigate</button>
            <select aria-label={`Dismiss TIC ${item.tic}.${item.planet}`} className={local.dismiss} value={reason} disabled={busy} onChange={event => { setReason(""); if (event.target.value) onDecide("dismiss", event.target.value); }}><option value="">Dismiss…</option>{Object.entries(secondLookReasons).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></>}
        {decision && <button className="text-button" title="Undo this review" disabled={busy} onClick={() => onDecide("reset")}><Undo2 size={14} /> Undo</button>}
        <button className="text-button" aria-expanded={!!open} onClick={onInspect}>{open ? "Hide details" : "Details"}</button>
      </div></td>
    </tr>
    {open && <tr className={local.detail}><td colSpan={5}>
      <p className={styles.caption}>SPOC&apos;s published values for {item.tceid}, unchanged. <a href={item.links.exofop} target="_blank" rel="noreferrer">SPOC reports and follow-up on ExoFOP ↗</a></p>
      {open.statistics ? <dl className={local.statistics}>{statisticLabels.map(([key, label, format]) => {
        const raw = open.statistics?.[key]; const value = raw == null || raw === "" ? null : Number(raw);
        return <div key={key}><dt>{label}</dt><dd>{value == null || !Number.isFinite(value) ? "—" : format(value)}</dd></div>;
      })}<div><dt>Transit duration</dt><dd>{item.duration_hours?.toFixed(2) ?? "—"} h</dd></div><div><dt>Mid-transit (BTJD)</dt><dd>{item.epoch_btjd?.toFixed(4) ?? "—"}</dd></div></dl> : <p className={styles.caption}><LoaderCircle size={14} className="spin" /> Loading SPOC statistics…</p>}
    </td></tr>}
  </>;
}
