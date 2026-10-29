"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ArrowLeft, ArrowUpRight, LoaderCircle, Play, Search, Undo2 } from "lucide-react";
import { discoveryApi as api, discoveryErrorText as errorText } from "@/lib/discovery-client";
import { discoveryDecision, type DiscoveryReview, type SurveyEntry, type SurveySignal } from "@/lib/discovery";
import { secondLookDepth, secondLookFlags, secondLookReasons } from "@/lib/second-look";
import { parseCurve, type CurveState } from "@/lib/review-curve";
import type { Investigation } from "@/lib/investigations";
import { FieldGuide, FieldGuideButton, useFieldGuide } from "./field-guide";
import { CatalogLine, CurvePlots } from "./second-look-review";
import { rememberReview } from "@/lib/review-url";
import { consensusLine } from "@/lib/consensus";
import styles from "./discovery.module.css";
import local from "./second-look.module.css";

/** A survey signal as reviewed: the search that found it and this account's decision. */
export type SurveyRow = { entry: SurveyEntry; signal: SurveySignal; investigation?: string };
type Action = "investigate" | "dismiss" | "reset";
const reasons = Object.entries(secondLookReasons);
const NO_RULES = new Map<string, { kind: string; label: string }>();

export const surveyKey = ({ entry, signal }: SurveyRow) => `${entry.job_id}:${signal.rank}`;
const searchLink = ({ entry, signal }: SurveyRow) => `/discover/${entry.latest_recheck ?? entry.job_id}?signal=${signal.rank}&period=${signal.period_days}`;
const decided = (review?: Partial<DiscoveryReview>) => review?.disposition === "follow-up" || review?.disposition === "rejected" ? review : null;
const decisionText = (row: SurveyRow) => {
  const review = decided(row.signal.review);
  return !review ? "" : review.disposition === "follow-up" ? "Investigated" : `Dismissed: ${secondLookReasons[review.reason ?? "other"] ?? "Other"}`;
};

/** Investigate opens an investigation and keeps the signal; Dismiss records why. Both are this account's. */
export async function decideSurvey(row: SurveyRow, action: Action, reason?: string): Promise<SurveyRow> {
  const { entry, signal } = row;
  let investigation = row.investigation;
  if (action === "investigate") {
    const item = await api<Investigation>("investigations", "POST", { job_id: entry.latest_recheck ?? entry.latest_followup ?? entry.job_id, tic: signal.tic, rank: signal.rank });
    investigation = item.id;
  }
  // Undo after Investigate also withdraws the request; the server keeps a finished report.
  if (action === "reset" && investigation) await api(`investigations/${investigation}/request`, "DELETE");
  const disposition = action === "investigate" ? "follow-up" : action === "dismiss" ? "rejected" : "unreviewed";
  const notes = signal.review?.notes ?? "";
  await api(`jobs/${entry.job_id}`, "POST", { action: "save", tic: signal.tic, rank: signal.rank, disposition, notes, ...(reason ? { reason } : {}) });
  return { ...row, investigation: action === "reset" ? undefined : investigation,
    signal: { ...signal, review: { ...signal.review, disposition, notes, reason: action === "dismiss" ? reason : undefined, updated_at: Date.now() / 1000 } } };
}

/** The survey's signal table in the review screens' form; rendered directly in tests. */
export function SurveyTable({ rows, busy, onStart, onDecide }: {
  rows: SurveyRow[]; busy: string | null; onStart: (index: number) => void; onDecide: (row: SurveyRow, action: Action, reason?: string) => void;
}) {
  return <div className={styles.tableScroll}><table className={`${styles.table} ${local.queue}`}><thead><tr><th>Signal</th><th>Period</th><th>Depth</th><th>Notes</th><th /></tr></thead>
    <tbody>{rows.map((row, index) => <SurveyTableRow key={surveyKey(row)} row={row} busy={busy === surveyKey(row)} onStart={() => onStart(index)} onDecide={(action, reason) => onDecide(row, action, reason)} />)}</tbody></table></div>;
}

function SurveyTableRow({ row, busy, onStart, onDecide }: { row: SurveyRow; busy: boolean; onStart: () => void; onDecide: (action: Action, reason?: string) => void }) {
  const { entry, signal } = row;
  const reason = discoveryDecision(signal);
  return <tr>
    <td><button className={local.name} onClick={onStart}>TIC {signal.tic}</button>
      <small>Signal {signal.rank} · sector {entry.sector} · {signal.transits} transit{signal.transits === 1 ? "" : "s"}</small>
      {entry.shared === false && <small>Earlier private search</small>}
      {!!entry.new_sectors?.length && <small>Follow-up pending · sector {entry.new_sectors.join(", ")}</small>}</td>
    <td data-label="Period">{signal.period_days.toFixed(4)} d</td>
    <td data-label="Depth">{secondLookDepth(signal.depth_ppm)}</td>
    <td className={local.tags}>{reason || "—"}</td>
    <td><div className={styles.rowActions}>
      {decided(signal.review) ? <><span className={styles.caption}>{decisionText(row)}</span>
        {row.investigation && <Link href={`/discover/investigations/${row.investigation}`}>Investigation <ArrowUpRight size={14} /></Link>}
        <button className="text-button" disabled={busy} onClick={() => onDecide("reset")}><Undo2 size={14} /> Undo</button></>
        : <button className="secondary-button" onClick={onStart}><Play size={14} /> Review</button>}
      <Link href={searchLink(row)}>Details <ArrowUpRight size={14} /></Link>
    </div></td>
  </tr>;
}

/** One survey signal per screen, drawn and decided like a Second look signal. */
export function SurveyReview({ initial, start, onExit, onComplete, onDecision, onPrevious }: { initial: SurveyRow[]; start: number; onExit: () => void; onComplete?: () => void; onDecision?: (row: SurveyRow) => void; onPrevious?: () => void }) {
  const [guideOpen, toggleGuide] = useFieldGuide();
  const [queue, setQueue] = useState(initial);
  const [index, setIndex] = useState(start);
  const [curves, setCurves] = useState<Record<string, CurveState>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [dismissing, setDismissing] = useState(false);
  const known = useRef(curves);
  useEffect(() => { known.current = curves; }, [curves]);
  const current = queue[index] ?? null;
  const following = queue[index + 1] ?? null;
  useEffect(() => { if (!current && !busy) onComplete?.(); }, [current, busy, onComplete]);
  const currentKey = current ? surveyKey(current) : null;
  useEffect(() => { rememberReview(currentKey); }, [currentKey]);
  useEffect(() => () => rememberReview(null), []);

  // The current curve and the next one build while the reviewer looks.
  useEffect(() => {
    let stopped = false;
    const timers: number[] = [];
    const poll = async (row: SurveyRow) => {
      const key = surveyKey(row);
      let state: CurveState;
      try { state = parseCurve(await api(`survey/signals/${row.entry.job_id}/${row.signal.rank}/curve`)) ?? { state: "failed", error: "The light curve could not be read." }; }
      catch (reason) { state = { state: "failed", error: errorText(reason) }; }
      if (stopped) return;
      setCurves(all => ({ ...all, [key]: state }));
      if (state.state === "building" || state.state === "queued") timers.push(window.setTimeout(() => void poll(row), 2500));
    };
    for (const row of [current, following]) {
      const state = row ? known.current[surveyKey(row)] : null;
      if (row && (!state || state.state === "building" || state.state === "queued")) void poll(row);
    }
    return () => { stopped = true; timers.forEach(window.clearTimeout); };
  }, [current, following]);

  const decide = useCallback(async (action: Action, reason?: string) => {
    if (!current || busy) return;
    setBusy(true); setDismissing(false); setError("");
    try {
      const updated = await decideSurvey(current, action, reason);
      onDecision?.(updated);
      setQueue(list => list.map(row => surveyKey(row) === surveyKey(updated) ? updated : row));
      if (action !== "reset") setIndex(position => position + 1);
    } catch (reason) { setError(errorText(reason)); } finally { setBusy(false); }
  }, [current, busy, onDecision]);
  const step = useCallback((delta: number) => { setDismissing(false); if (delta < 0 && index === 0 && onPrevious) onPrevious(); else setIndex(position => Math.max(0, Math.min(queue.length, position + delta))); }, [queue.length, index, onPrevious]);

  useEffect(() => {
    const press = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey || event.repeat || busy) return;  // keys wait for a saving decision
      if (event.target instanceof Element && event.target.closest("input, select, textarea, [contenteditable=true]")) return;
      const key = event.key.toLowerCase();
      const open = current && !decided(current.signal.review);
      if (dismissing && /^[1-9]$/.test(key) && Number(key) <= reasons.length) { event.preventDefault(); void decide("dismiss", reasons[Number(key) - 1][0]); }
      else if (dismissing && key === "escape") { event.preventDefault(); setDismissing(false); }
      else if (key === "i" && open) { event.preventDefault(); void decide("investigate"); }
      else if (key === "d" && open) { event.preventDefault(); setDismissing(value => !value); }
      else if (key === "u" && current && decided(current.signal.review)) { event.preventDefault(); void decide("reset"); }
      else if (key === "arrowright" || key === "s") { event.preventDefault(); step(1); }
      else if (key === "arrowleft") { event.preventDefault(); step(-1); }
    };
    window.addEventListener("keydown", press);
    return () => window.removeEventListener("keydown", press);
  }, [current, dismissing, decide, step, busy]);

  return <div className={local.review}>
    <div className={local.reviewHead}>
      <button className="text-button" onClick={onExit}><ArrowLeft size={14} /> List</button>
      {!guideOpen && <FieldGuideButton open={false} onToggle={toggleGuide} />}
      {!onComplete && <span>{Math.min(index + 1, queue.length)} of {queue.length}</span>}
    </div>
    <div className={guideOpen ? local.withGuide : undefined}>
      <div className={local.reviewBody}>
        {error && <p className={styles.error} role="alert">{error}</p>}
        {current ? <SurveySignalReview row={current} curve={curves[surveyKey(current)] ?? null} busy={busy} dismissing={dismissing} first={index === 0 && !onPrevious}
          onDecide={(action, reason) => void decide(action, reason)} onDismissing={setDismissing} onStep={step} />
          : <p className={styles.empty}>All signals on this page are reviewed. <button className="text-button" onClick={onExit}>Back to list</button></p>}
      </div>
      {guideOpen && <aside className={local.guideSide}><FieldGuideButton open={true} onToggle={toggleGuide} /><FieldGuide screen="secondLook" /></aside>}
    </div>
  </div>;
}

type SignalProps = {
  row: SurveyRow; curve: CurveState | null; busy: boolean; dismissing: boolean; first: boolean;
  onDecide: (action: Action, reason?: string) => void; onDismissing: (open: boolean) => void; onStep: (delta: number) => void;
};

/** One survey signal's evidence and decision, without data loading; rendered directly in tests. */
export function SurveySignalReview({ row, curve, busy, dismissing, first, onDecide, onDismissing, onStep }: SignalProps) {
  const { entry, signal } = row;
  const review = decided(signal.review);
  const flags = secondLookFlags([], NO_RULES, curve?.state === "ready" ? curve : null);
  const reason = discoveryDecision(signal);
  return <>
    <div className={local.reviewTitle}>
      <div>
        <h3>TIC {signal.tic} · signal {signal.rank}</h3>
        <p className={local.known}><strong>Known as</strong> · {consensusLine(signal.catalog_class ?? "unmatched", { binary: curve?.state === "ready" ? curve.binary_catalog : null, uncategorized: "found by this site's search; no catalog lists it" })}</p>
        <p className={local.facts}>Survey: {signal.period_days.toFixed(4)} d · {secondLookDepth(signal.depth_ppm)} · {signal.transits} transit{signal.transits === 1 ? "" : "s"} · sector {entry.sector}</p>
        {reason && <p className={local.reviewTags}>{reason}</p>}
        {(flags.length > 0 || curve?.state === "ready") && <p className={local.flags}>{flags.length ? <><strong>Against a planet</strong> · {flags.join(" · ")}</> : "No flags against a planet."}</p>}
        <CatalogLine curve={curve} />
      </div>
      <span className={local.links}><Link href={searchLink(row)}>Search details <ArrowUpRight size={13} /></Link>
        <a href={`https://exofop.ipac.caltech.edu/tess/target.php?id=${signal.tic}`} target="_blank" rel="noreferrer">Follow-up notes (ExoFOP) <ArrowUpRight size={13} /></a></span>
    </div>
    <div className={local.actions}>
      {review ? <>
        <span>{decisionText(row)}{row.investigation && <> · <Link href={`/discover/investigations/${row.investigation}`}>Investigation <ArrowUpRight size={13} /></Link></>}</span>
        <button className="text-button" disabled={busy} onClick={() => onDecide("reset")}><Undo2 size={14} /> Undo<kbd>U</kbd></button>
      </> : dismissing ? <div className={local.reasons} role="group" aria-label="Dismiss reason">
        {reasons.map(([value, label], position) => <button key={value} className="secondary-button" disabled={busy} onClick={() => onDecide("dismiss", value)}>{label}<kbd>{position + 1}</kbd></button>)}
        <button className="text-button" onClick={() => onDismissing(false)}>Cancel</button>
      </div> : <>
        <button className="primary-button" disabled={busy} onClick={() => onDecide("investigate")}>{busy ? <LoaderCircle className="spin" size={14} /> : <Search size={14} />} Investigate<kbd>I</kbd></button>
        <button className="secondary-button" disabled={busy} onClick={() => onDismissing(true)}>Dismiss<kbd>D</kbd></button>
      </>}
      <span className={local.steps}>
        <button className="text-button" disabled={first} onClick={() => onStep(-1)}>Back<kbd>←</kbd></button>
        <button className="text-button" onClick={() => onStep(1)}>Skip<kbd>→</kbd></button>
      </span>
    </div>
    {curve?.state === "ready" ? <CurvePlots curve={curve} />
      : <div className={local.placeholder} role={curve?.state === "failed" ? "alert" : "status"}>{curve?.state === "failed" ? `Light curve unavailable: ${curve.error}` : <><LoaderCircle size={16} className="spin" /> Loading TESS light curve…</>}</div>}
  </>;
}

/** Start review sits beside the group tabs, as on the other review screens. */
export function StartReview({ onStart }: { onStart: () => void }) {
  return <button className={`primary-button ${local.start}`} onClick={onStart}><Play size={14} /> Start review</button>;
}
