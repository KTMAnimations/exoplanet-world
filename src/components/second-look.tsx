"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ArrowUpRight, LoaderCircle, Play, RefreshCw, Search, Undo2 } from "lucide-react";
import { discoveryApi as api, discoveryErrorText as errorText } from "@/lib/discovery-client";
import { secondLookDepth, secondLookReasons, secondLookValidation, type SecondLookSignal, type SecondLookStatus } from "@/lib/second-look";
import styles from "./discovery.module.css";
import local from "./second-look.module.css";
import { SecondLookReview, SpocStatistics, showResults, signalName } from "./second-look-review";
import { reviewParam, rememberReview } from "@/lib/review-url";

type Review = "open" | "investigated" | "dismissed";
const reviews: [Review, string][] = [["open", "To review"], ["investigated", "Investigated"], ["dismissed", "Dismissed"]];
const kinds: [string, string][] = [["hide", "Hidden"], ["flag", "Flags"], ["rescue", "Reasons to look"]];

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
  const [reviewing, setReviewing] = useState<number | null>(null);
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
  // A reload during review reopens the same signal; the queue continues after it.
  const resumed = useRef(false);
  useEffect(() => {
    if (!ready || resumed.current) return;
    resumed.current = true;
    const id = reviewParam();
    if (!id) return;
    api<SecondLookSignal>(`second-look/signals/${id}`).then(item => { setItems([item]); setHasMore(true); setReviewing(0); })
      .catch(() => rememberReview(null));
  }, [ready]);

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
  // Stale rows must not stay up while another filter loads.
  const choose = (next: () => void) => { next(); setPage(1); setOpen(null); setItems(null); };
  if (reviewing != null && items && status) return <SecondLookReview initial={items} start={reviewing} hasMore={hasMore} tag={tag} hidden={hidden}
    rules={new Map(status.rules.map(rule => [rule.id, rule]))} onExit={() => { setReviewing(null); setItems(null); void loadPage(); void loadStatus(); }} />;
  return <SecondLookView status={status} items={items} hasMore={hasMore} page={page} review={review} tag={tag} hidden={hidden}
    error={error} busy={busy} open={open} onRefresh={() => void refresh()} onRetry={() => { void loadStatus(); void loadPage(); }}
    onReview={value => choose(() => setReview(value))} onTag={value => choose(() => setTag(value))}
    onHidden={value => choose(() => setHidden(value))} onPage={value => { setPage(value); setItems(null); }}
    onInspect={item => void inspect(item)} onDecide={(item, action, reason) => void decide(item, action, reason)}
    onStart={index => { setOpen(null); setReviewing(index); showResults(); }} />;
}

type Action = "investigate" | "dismiss" | "reset";
type ViewProps = {
  status: SecondLookStatus | null; items: SecondLookSignal[] | null; hasMore: boolean; page: number; review: Review; tag: string;
  hidden: boolean; error: string; busy: string | null; open: SecondLookSignal | null; onRefresh: () => void; onRetry: () => void;
  onReview: (review: Review) => void; onTag: (tag: string) => void; onHidden: (hidden: boolean) => void; onPage: (page: number) => void;
  onInspect: (item: SecondLookSignal) => void; onDecide: (item: SecondLookSignal, action: Action, reason?: string) => void;
  onStart: (index: number) => void;
};

/** The Second look queue, without data loading; rendered directly in tests. */
export function SecondLookView({ status, items, hasMore, page, review, tag, hidden, error, busy, open, onRefresh, onRetry, onReview, onTag, onHidden, onPage, onInspect, onDecide, onStart }: ViewProps) {
  const ready = Boolean(status?.counts) && status?.state !== "empty";
  const loading = status?.state === "loading" || busy === "refresh";
  const rules = new Map(status?.rules.map(rule => [rule.id, rule]) ?? []);
  const validation = status ? secondLookValidation(status) : null;
  const load = <button className={ready ? "text-button" : "primary-button"} disabled={!status || loading} onClick={onRefresh}>{loading ? <LoaderCircle className="spin" size={14} /> : <RefreshCw size={14} />}<span>{loading ? "Loading…" : ready ? "Reload" : "Load SPOC lists"}</span></button>;
  return <>
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={onRetry}>Retry</button></p>}
    {status?.message && status.state !== "loading" && <p className={styles.caption}>{status.message}</p>}
    {!ready || !status ? <p className={styles.empty}>{load}</p> : <>
      <div className={`${styles.toolbar} ${local.filters}`}>
        <div className={styles.tabs} aria-label="Review state">{reviews.map(([value, label]) => <button key={value} aria-pressed={review === value} onClick={() => onReview(value)}>{label}</button>)}</div>
        <label className={local.filter}>Tag<select value={tag} onChange={event => onTag(event.target.value)}><option value="">All</option>{status.rules.filter(rule => hidden || rule.kind !== "hide").map(rule => <option key={rule.id} value={rule.id}>{rule.label}</option>)}</select></label>
        <label className={local.toggle}><input type="checkbox" checked={hidden} onChange={event => onHidden(event.target.checked)} /> Hidden</label>
        {load}
        {review === "open" && !!items?.length && <button className={`primary-button ${local.start}`} onClick={() => onStart(0)}><Play size={14} /> Start review</button>}
      </div>
      {!items ? <p className={styles.empty}><LoaderCircle size={18} className="spin" /></p> : !items.length ? <p className={styles.empty}>{tag || hidden ? "None with these filters." : "None."}</p> :
        <div className={styles.tableScroll}><table className={`${styles.table} ${local.queue}`}><thead><tr><th>Signal</th><th>Period</th><th>Depth</th><th>Tags</th><th /></tr></thead><tbody>{items.map(item => <SignalRow key={item.id} item={item} open={open?.id === item.id ? open : null} rules={rules} busy={busy === item.id} onInspect={() => onInspect(item)} onDecide={(action, reason) => onDecide(item, action, reason)} onView={review === "open" ? () => onStart(items.indexOf(item)) : undefined} />)}</tbody></table></div>}
      {(page > 1 || hasMore) && <div className={styles.pagination}><button className="secondary-button" disabled={page === 1} onClick={() => onPage(page - 1)}>Previous</button><span>Page {page}</span><button className="secondary-button" disabled={!hasMore} onClick={() => onPage(page + 1)}>Next</button></div>}
      <details className={styles.methods}><summary>Tags</summary>
        {kinds.map(([kind, label]) => <dl key={kind} className={local.rules}><dt>{label}</dt>{status.rules.filter(rule => rule.kind === kind).map(rule => <dd key={rule.id}><strong>{rule.label}</strong> {rule.description}</dd>)}</dl>)}
        {validation && <p>Hiding removes {validation.planetsHidden} of {validation.planets} known planets and {validation.falsePositivesHidden} of {validation.falsePositives} false positives.</p>}
      </details>
    </>}
  </>;
}

function SignalRow({ item, open, rules, busy, onInspect, onDecide, onView }: {
  item: SecondLookSignal; open: SecondLookSignal | null; rules: Map<string, { kind: string; label: string; description: string }>; busy: boolean;
  onInspect: () => void; onDecide: (action: Action, reason?: string) => void; onView?: () => void;
}) {
  const [reason, setReason] = useState("");
  const decision = item.decision;
  const neighbor = item.context?.neighbor;
  return <>
    <tr>
      <td>{onView ? <button className={local.name} onClick={onView}>{signalName(item)}</button> : <strong>{signalName(item)}</strong>}<small>MES {item.mes?.toFixed(1) ?? "—"} · {item.transits} transit{item.transits === 1 ? "" : "s"}{item.radius_earth != null ? ` · ${item.radius_earth.toFixed(1)} R⊕` : ""}</small></td>
      <td data-label="Period">{item.period_days != null ? `${item.period_days.toFixed(4)} d` : "—"}</td>
      <td data-label="Depth">{secondLookDepth(item.depth_ppm)}</td>
      <td className={local.tags}>{item.tags.length ? item.tags.map(tag => rules.get(tag)?.label ?? tag).join(" · ") : "—"}{neighbor && <small>{neighbor.name} · {Math.round(neighbor.separation_arcsec)}″</small>}</td>
      <td><div className={styles.rowActions}>
        {decision?.decision === "investigate" && decision.investigation_id ? <Link href={`/investigations/${decision.investigation_id}`}>Open <ArrowUpRight size={14} /></Link>
          : decision?.decision === "dismiss" ? <span className={styles.caption}>Dismissed: {secondLookReasons[decision.reason ?? "other"]}</span>
          : <><button className="secondary-button" disabled={busy} onClick={() => onDecide("investigate")}>{busy ? <LoaderCircle className="spin" size={14} /> : <Search size={14} />} Investigate</button>
            <select aria-label={`Dismiss TIC ${item.tic}.${item.planet}`} className={local.dismiss} value={reason} disabled={busy} onChange={event => { setReason(""); if (event.target.value) onDecide("dismiss", event.target.value); }}><option value="">Dismiss…</option>{Object.entries(secondLookReasons).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></>}
        {decision && <button className="text-button" disabled={busy} onClick={() => onDecide("reset")}><Undo2 size={14} /> Undo</button>}
        <button className="text-button" aria-expanded={!!open} onClick={onInspect}>Details</button>
      </div></td>
    </tr>
    {open && <tr className={local.detail}><td colSpan={5}>
      <SpocStatistics signal={open} />
      <a href={item.links.exofop} target="_blank" rel="noreferrer">ExoFOP ↗</a>
    </td></tr>}
  </>;
}
