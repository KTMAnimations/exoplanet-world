"use client";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { ArrowLeft, ArrowUpRight, LoaderCircle, Search, Undo2 } from "lucide-react";
import { discoveryApi as api, discoveryErrorText as errorText } from "@/lib/discovery-client";
import { secondLookDepth, secondLookFlag, secondLookFlags, secondLookReasons, variableText, type SecondLookSignal } from "@/lib/second-look";
import { eventsPlot, foldPlot, foldRange, parseCurve, sectorList, sigma, timelinePlot, type CurveBin, type CurveState, type Frame, type ReviewCurve, type TimelineCurve } from "@/lib/review-curve";
import { FieldGuide, FieldGuideButton, useFieldGuide } from "./field-guide";
import { rememberReview } from "@/lib/review-url";
import { consensusLine, withRatio } from "@/lib/consensus";
import styles from "./discovery.module.css";
import local from "./second-look.module.css";

type Rules = Map<string, { kind: string; label: string; description: string }>;
type Action = "investigate" | "dismiss" | "reset";
const reasons = Object.entries(secondLookReasons);
const statisticLabels: [string, string, (value: number) => string][] = [
  ["tce_bin_oedp_stat", "Odd/even statistic", value => value.toFixed(2)],
  ["tce_ws_maxmes", "Secondary MES", value => value.toFixed(1)],
  ["tce_albedo_stat", "Albedo statistic", value => `${value.toFixed(1)}σ`],
  ["tce_dicco_msky", "Centroid offset", value => `${value.toFixed(1)}″`],
  ["tce_dicco_msky_err", "Centroid error", value => value < 0 ? "—" : `${value.toFixed(1)}″`],
  ["tce_cap_stat", "Core aperture", value => value.toFixed(1)],
  ["tce_hap_stat", "Halo aperture", value => value.toFixed(1)],
  ["boot_fap", "Bootstrap FAP", value => value < 0 ? "—" : value === 0 ? "0" : value.toExponential(1)],
  ["tce_impact", "Impact parameter", value => value.toFixed(2)],
  ["tce_sradius", "Stellar radius", value => `${value.toFixed(2)} R☉`],
];

/** SPOC's published statistics, unchanged; unavailable values show as a dash. */
export function SpocStatistics({ signal }: { signal: SecondLookSignal }) {
  if (!signal.statistics) return <LoaderCircle size={14} className="spin" />;
  return <dl className={local.statistics}>{statisticLabels.map(([key, label, format]) => {
    const raw = signal.statistics?.[key]; const value = raw == null || raw === "" ? null : Number(raw);
    return <div key={key}><dt>{label}</dt><dd>{value == null || !Number.isFinite(value) ? "—" : format(value)}</dd></div>;
  })}<div><dt>Duration</dt><dd>{signal.duration_hours?.toFixed(2) ?? "—"} h</dd></div><div><dt>Epoch (BTJD)</dt><dd>{signal.epoch_btjd?.toFixed(4) ?? "—"}</dd></div></dl>;
}

export const signalName = (signal: SecondLookSignal) => `TIC ${signal.tic}.${String(signal.planet).padStart(2, "0")}`;

/** One signal per screen. Decisions advance; the cursor fetches more without skipping any. */
export function SecondLookReview({ initial, start, hasMore, tag, hidden, rules, onExit }: {
  initial: SecondLookSignal[]; start: number; hasMore: boolean; tag: string; hidden: boolean; rules: Rules; onExit: () => void;
}) {
  const [guideOpen, toggleGuide] = useFieldGuide();
  const [queue, setQueue] = useState(initial);
  const [index, setIndex] = useState(start);
  const [more, setMore] = useState(hasMore);
  const [curves, setCurves] = useState<Record<string, CurveState>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [dismissing, setDismissing] = useState(false);
  const known = useRef(curves);
  const fetching = useRef(false);
  useEffect(() => { known.current = curves; }, [curves]);
  const current = queue[index] ?? null;
  const following = queue[index + 1] ?? null;
  useEffect(() => { rememberReview(current?.id ?? null); }, [current?.id]);
  useEffect(() => () => rememberReview(null), []);

  useEffect(() => {
    if (!more || fetching.current || !queue.length || index < queue.length - 3) return;
    fetching.current = true;
    const query = new URLSearchParams({ review: "open", after: queue[queue.length - 1].id, ...(tag ? { tag } : {}), ...(hidden ? { hidden: "true" } : {}) });
    api<{ items: SecondLookSignal[]; has_more: boolean }>(`second-look/signals?${query}`).then(page => {
      setQueue(list => [...list, ...page.items.filter(item => !list.some(seen => seen.id === item.id))]);
      setMore(page.has_more);
    }).catch(reason => setError(errorText(reason))).finally(() => { fetching.current = false; });
  }, [index, queue, more, tag, hidden]);

  // The current curve and the next one build while the reviewer looks.
  useEffect(() => {
    let stopped = false;
    const timers: number[] = [];
    const poll = async (id: string) => {
      let state: CurveState;
      try { state = parseCurve(await api(`second-look/signals/${id}/curve`)) ?? { state: "failed", error: "The light curve could not be read." }; }
      catch (reason) { state = { state: "failed", error: errorText(reason) }; }
      if (stopped) return;
      setCurves(all => ({ ...all, [id]: state }));
      if (state.state === "building" || state.state === "queued") timers.push(window.setTimeout(() => void poll(id), 2500));
    };
    for (const id of [current?.id, following?.id]) {
      const state = id ? known.current[id] : null;
      if (id && (!state || state.state === "building" || state.state === "queued")) void poll(id);
    }
    return () => { stopped = true; timers.forEach(window.clearTimeout); };
  }, [current?.id, following?.id]);

  const decide = useCallback(async (action: Action, reason?: string) => {
    if (!current || busy) return;
    setBusy(true); setDismissing(false); setError("");
    try {
      const updated = await api<SecondLookSignal>(`second-look/signals/${current.id}`, "POST", { action, ...(reason ? { reason } : {}) });
      setQueue(list => list.map(item => item.id === updated.id ? { ...item, ...updated } : item));
      if (action !== "reset") setIndex(position => position + 1);
    } catch (reason) { setError(errorText(reason)); } finally { setBusy(false); }
  }, [current, busy]);
  const step = useCallback((delta: number) => { setDismissing(false); setIndex(position => Math.max(0, Math.min(queue.length, position + delta))); }, [queue.length]);
  const loadStatistics = useCallback(async () => {
    if (!current || current.statistics) return;
    try {
      const detail = await api<SecondLookSignal>(`second-look/signals/${current.id}`);
      setQueue(list => list.map(item => item.id === detail.id ? { ...item, statistics: detail.statistics, host: detail.host } : item));
    } catch (reason) { setError(errorText(reason)); }
  }, [current]);

  useEffect(() => {
    const timer = window.setTimeout(() => void loadStatistics(), 0);
    return () => window.clearTimeout(timer);
  }, [loadStatistics]);

  useEffect(() => {
    const press = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey || event.repeat || busy) return;  // keys wait for a saving decision
      if (event.target instanceof Element && event.target.closest("input, select, textarea, [contenteditable=true]")) return;
      const key = event.key.toLowerCase();
      const open = current && !current.decision;
      if (dismissing && /^[1-9]$/.test(key) && Number(key) <= reasons.length) { event.preventDefault(); void decide("dismiss", reasons[Number(key) - 1][0]); }
      else if (dismissing && key === "escape") { event.preventDefault(); setDismissing(false); }
      else if (key === "i" && open) { event.preventDefault(); void decide("investigate"); }
      else if (key === "d" && open) { event.preventDefault(); setDismissing(value => !value); }
      else if (key === "u" && current?.decision) { event.preventDefault(); void decide("reset"); }
      else if (key === "arrowright" || key === "s") { event.preventDefault(); step(1); }
      else if (key === "arrowleft") { event.preventDefault(); step(-1); }
    };
    window.addEventListener("keydown", press);
    return () => window.removeEventListener("keydown", press);
  }, [current, dismissing, decide, step, busy]);

  const position = `${Math.min(index + 1, queue.length)} of ${queue.length}${more ? "+" : ""}`;
  return <div className={local.review}>
    <div className={local.reviewHead}>
      <button className="text-button" onClick={onExit}><ArrowLeft size={14} /> List</button>
      {!guideOpen && <FieldGuideButton open={false} onToggle={toggleGuide} />}
      <span>{position}</span>
    </div>
    <div className={guideOpen ? local.withGuide : undefined}>
      <div className={local.reviewBody}>
        {error && <p className={styles.error} role="alert">{error}</p>}
        {current ? <SignalReview signal={current} curve={curves[current.id] ?? null} rules={rules} busy={busy} dismissing={dismissing}
          first={index === 0} onDecide={(action, reason) => void decide(action, reason)} onDismissing={setDismissing}
          onStep={step} onStatistics={() => void loadStatistics()} />
          : <p className={styles.empty}>{more ? <LoaderCircle size={18} className="spin" /> : <>All signals with these filters are reviewed. <button className="text-button" onClick={onExit}>Back to list</button></>}</p>}
      </div>
      {guideOpen && <aside className={local.guideSide}><FieldGuideButton open={true} onToggle={toggleGuide} /><FieldGuide screen="secondLook" /></aside>}
    </div>
  </div>;
}

type SignalProps = {
  signal: SecondLookSignal; curve: CurveState | null; rules: Rules; busy: boolean; dismissing: boolean; first: boolean;
  onDecide: (action: Action, reason?: string) => void; onDismissing: (open: boolean) => void; onStep: (delta: number) => void; onStatistics: () => void;
};

/** One signal's evidence and decision, without data loading; rendered directly in tests. */
export function SignalReview({ signal, curve, rules, busy, dismissing, first, onDecide, onDismissing, onStep, onStatistics }: SignalProps) {
  const decision = signal.decision;
  const neighbor = signal.context?.neighbor;
  const others = (signal.host ?? []).slice(0, 3).map(known => `${known.name}${known.period_days != null ? ` at ${known.period_days.toFixed(4)} d` : ""}${known.disposition && known.disposition !== "KNOWN" ? ` (${known.disposition})` : ""}`);
  const ctoi = signal.context?.ctoi, simbad = signal.context?.simbad;
  const detail: Record<string, string | null> = {
    "toi-host": others.length ? others.join(", ") : null,
    ctoi: ctoi ? `${ctoi.name}${ctoi.disposition ? ` (${ctoi.disposition})` : ""}` : null,
    "binary-star": simbad ? `${simbad.name}, SIMBAD ${simbad.type}` : null,
  };
  const tags = signal.tags.filter(tag => !secondLookFlag(tag, rules.get(tag))).map(tag => `${rules.get(tag)?.label ?? tag}${detail[tag] ? `: ${detail[tag]}` : ""}`);
  const flags = secondLookFlags(signal.tags, rules, curve?.state === "ready" ? curve : null, detail);
  const facts = [signal.period_days != null ? `${signal.period_days.toFixed(4)} d` : null, secondLookDepth(signal.depth_ppm),
    signal.radius_earth != null ? `${signal.radius_earth.toFixed(1)} R⊕` : null, signal.mes != null ? `MES ${signal.mes.toFixed(1)}` : null,
    `${signal.transits} transit${signal.transits === 1 ? "" : "s"}`].filter(Boolean).join(" · ");
  return <>
    <div className={local.reviewTitle}>
      <div>
        <h3>{signalName(signal)}</h3>
        <p className={local.known}><strong>Known as</strong> · {secondLookConsensus(signal, curve)}</p>
        <p className={local.facts}>TESS pipeline fit: {facts}</p>
        {(tags.length > 0 || neighbor) && <p className={local.reviewTags}>{[...tags, neighbor ? `${neighbor.name} ${Math.round(neighbor.separation_arcsec)}″ away` : null].filter(Boolean).join(" · ")}</p>}
        {(flags.length > 0 || curve?.state === "ready") && <p className={local.flags}>{flags.length ? <><strong>Against a planet</strong> · {flags.join(" · ")}</> : "No flags against a planet."}</p>}
        <CatalogLine curve={curve} />
      </div>
      <span className={local.links}><a href={signal.links.exofop} target="_blank" rel="noreferrer">Follow-up notes (ExoFOP) <ArrowUpRight size={13} /></a>{signal.links.simbad && <a href={signal.links.simbad} target="_blank" rel="noreferrer">Star data (SIMBAD) <ArrowUpRight size={13} /></a>}</span>
    </div>
    <div className={local.actions}>
      {decision ? <>
        <span>{decision.decision === "investigate" ? <>Investigated{decision.investigation_id && <> · <Link href={`/discover/investigations/${decision.investigation_id}`}>Open <ArrowUpRight size={13} /></Link></>}</>
          : `Dismissed: ${secondLookReasons[decision.reason ?? "other"] ?? "Other"}`}</span>
        <button className="text-button" disabled={busy} onClick={() => onDecide("reset")}><Undo2 size={14} /> Undo<kbd>U</kbd></button>
      </> : dismissing ? <div className={local.reasons} role="group" aria-label="Dismiss reason">
        {reasons.map(([value, label], index) => <button key={value} className="secondary-button" disabled={busy} onClick={() => onDecide("dismiss", value)}>{label}<kbd>{index + 1}</kbd></button>)}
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
    <details className={styles.methods} onToggle={event => { if ((event.currentTarget as HTMLDetailsElement).open) onStatistics(); }}>
      <summary>TESS pipeline statistics</summary>
      <SpocStatistics signal={signal} />
    </details>
  </>;
}

/** What catalogs call a Second look signal: a catalogued binary at its period, a community
 * candidate, or nothing yet. The index records the first two; the curve, a binary at another period. */
export function secondLookConsensus(signal: SecondLookSignal, curve: CurveState | null) {
  const eclipsing = signal.context?.eb_catalog, ctoi = signal.context?.ctoi;
  const other = curve && (curve.state === "ready" || curve.state === "failed") ? curve.binary_catalog : null;
  const uncategorized = "a TESS pipeline signal that never became a TOI";
  if (eclipsing) return consensusLine("binary", { binary: withRatio(eclipsing, signal.period_days), uncategorized });
  if (ctoi) return consensusLine("unresolved", { match: { name: ctoi.name, source: "CTOI", disposition: ctoi.disposition ?? null }, uncategorized });
  return consensusLine("unmatched", { binary: other, uncategorized });
}

/** What variable-star catalogues already call this star and its neighbours within 2.5′. */
export function CatalogLine({ curve }: { curve: CurveState | null }) {
  const found = curve && (curve.state === "ready" || curve.state === "failed") ? curve.variables : undefined;
  if (!found) return null;
  return <><p className={local.reviewTags}>{found.variables.length ? <>Known variable stars · {found.variables.slice(0, 3).map(variableText).join(" · ")}{found.variables.length > 3 ? ` · ${found.variables.length - 3} more` : ""}</>
    : found.status === "unavailable" ? "Variable-star catalogues unavailable." : "No catalogued variable star within 2.5′."}</p></>;
}

const margins = { left: 58, right: 12, top: 10, bottom: 40 };

/** Brings the results workspace, where a review opens, to the top of the window. */
export function showResults() {
  requestAnimationFrame(() => document.querySelector("[aria-label='Results workspace']")?.scrollIntoView({ block: "start" }));
}

/** Draw at the canvas's own pixel size, so text stays 12px at any width. */
export function useCanvas() {
  const ref = useRef<HTMLDivElement>(null);
  const [frame, setFrame] = useState<Frame | null>(null);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const measure = () => {
      const width = Math.round(element.clientWidth), height = Math.round(element.clientHeight);
      setFrame(current => width > 0 && height > 0 && (current?.width !== width || current?.height !== height) ? { width, height, ...margins } : current);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, frame] as const;
}

/** The review panels; compact puts them in one shorter row for the guide. */
export function CurvePlots({ curve, compact }: { curve: ReviewCurve; compact?: boolean }) {
  const range = useMemo(() => foldRange(curve), [curve]);
  const { period_days: period, duration_hours: hours, duration_assumed: assumed } = curve.ephemeris;
  const half = Math.min(period * 12, hours * 3);
  const m = curve.measured;
  const sectors = sectorList(curve.sectors.map(sector => sector.sector));
  return <div className={`${local.plots} ${compact ? local.compact : ""}`}>
    <Fold className={local.transit} title="Transit" note={[m.snr != null ? `SNR ${Math.round(m.snr)}` : "", m.red_noise != null && m.red_noise >= 1.5 ? `β ${m.red_noise.toFixed(1)}` : "", assumed ? "Duration assumed" : ""].filter(Boolean).join(" · ")}
      series={[{ bins: curve.transit.bins, points: curve.transit.points }]} half={half} hours={hours} range={range} label="Hours from mid-transit" />
    <Fold title={<><span className={local.oddKey}>Odd</span> · <span className={local.evenKey}>Even</span></>} note={`${sigma(m.odd_even_sigma)} apart`}
      series={[{ bins: curve.odd }, { bins: curve.even }]} half={half} hours={hours} range={range} label="Hours from mid-transit" />
    <Fold title="Phase 0.5" note={m.secondary_sigma != null && m.secondary_sigma <= 0 ? "No dip" : sigma(m.secondary_sigma)} series={[{ bins: curve.secondary }]} half={half} hours={hours} range={range} label="Hours from phase 0.5" />
    <Timeline curve={curve} title={`Sector${curve.sectors.length === 1 ? "" : "s"} ${sectors}`}
      note={`${m.transits} transit${m.transits === 1 ? "" : "s"}${curve.skipped.length ? ` · ${sectorList(curve.skipped.map(s => s.sector))} unusable` : ""}`} />
    {!!curve.events?.length && <EachTransit curve={curve} />}
  </div>;
}

/** Each transit's own depth against the folded one (green line): a planet's all sit on it,
 * while one deep transit among flat ones points to a single event or a systematic. */
export function EachTransit({ curve }: { curve: ReviewCurve }) {
  const [ref, frame] = useCanvas();
  const plot = useMemo(() => frame && eventsPlot(curve, { ...frame, bottom: 30 }), [curve, frame]);
  const count = curve.events?.length ?? 0;
  return <figure className={`${local.plot} ${local.events}`}>
    <figcaption><strong>Each transit</strong><span>{count} in these sectors · line: folded depth{plot?.missing ? ` · ${plot.missing} without the dip` : ""}</span></figcaption>
    <div ref={ref} className={local.canvas}>{frame && plot && <svg width={frame.width} height={frame.height} role="img" aria-label={`Depth of each of ${count} transits against the folded depth; flux in ${plot.unit}`}>
      {plot.yTicks.map(tick => <g key={tick.position}><line className={local.grid} x1={frame.left} x2={frame.width - frame.right} y1={tick.position} y2={tick.position} /><text x={frame.left - 8} y={tick.position + 4} textAnchor="end">{tick.label}</text></g>)}
      <line className={local.foldLine} x1={frame.left} x2={frame.width - frame.right} y1={plot.fold} y2={plot.fold} />
      <path className={local.errors} d={plot.errors} />
      <path className={local.binned} d={plot.points} />
      <path className={local.hollow} d={plot.missingPoints} />
      {plot.xLabels.map(label => <text key={label.position} x={label.position} y={frame.height - 4} textAnchor="middle">{label.label}</text>)}
      <text transform={`translate(12 ${(frame.top + frame.height - 30) / 2}) rotate(-90)`} textAnchor="middle">{plot.unit}</text>
    </svg>}</div>
  </figure>;
}

export function Fold({ className, title, note, series, half, hours, range, label }: {
  className?: string; title: ReactNode; note: string; series: { bins: CurveBin[]; points?: [number, number][] }[];
  half: number; hours: number; range: [number, number]; label: string;
}) {
  const [ref, frame] = useCanvas();
  const plot = useMemo(() => frame && foldPlot(series, half, range, frame), [series, half, range, frame]);
  return <figure className={`${local.plot} ${className ?? ""}`}>
    <figcaption><strong>{title}</strong><span>{note}</span></figcaption>
    <div ref={ref} className={local.canvas}>{frame && plot && <svg width={frame.width} height={frame.height} role="img" aria-label={`${label}; flux in ${plot.unit}`}>
      <rect className={local.window} x={plot.x(-hours / 2)} y={frame.top} width={plot.x(hours / 2) - plot.x(-hours / 2)} height={frame.height - frame.bottom - frame.top} />
      {plot.yTicks.map(tick => <g key={tick.position}><line className={local.grid} x1={frame.left} x2={frame.width - frame.right} y1={tick.position} y2={tick.position} /><text x={frame.left - 8} y={tick.position + 4} textAnchor="end">{tick.label}</text></g>)}
      {plot.xTicks.map(tick => <text key={tick.position} x={tick.position} y={frame.height - frame.bottom + 16} textAnchor="middle">{tick.label}</text>)}
      {plot.series.map((part, index) => <g key={index} className={index ? local.even : undefined}>
        {part.points && <path className={local.raw} d={part.points} />}
        <path className={local.errors} d={part.errors} />
        <path className={local.binned} d={part.bins} />
      </g>)}
      <text x={(frame.left + frame.width - frame.right) / 2} y={frame.height - 4} textAnchor="middle">{label}</text>
      <text transform={`translate(12 ${(frame.top + frame.height - frame.bottom) / 2}) rotate(-90)`} textAnchor="middle">{plot.unit}</text>
    </svg>}</div>
  </figure>;
}

export function Timeline({ curve, title, note }: { curve: TimelineCurve; title: string; note: string }) {
  const [ref, frame] = useCanvas();
  const plot = useMemo(() => frame && timelinePlot(curve, { ...frame, bottom: 30 }), [curve, frame]);
  return <figure className={`${local.plot} ${local.timeline}`}>
    <figcaption><strong>{title}</strong><span>{note}</span></figcaption>
    <div ref={ref} className={local.canvas}>{frame && plot && <svg width={frame.width} height={frame.height} role="img" aria-label={`Light curve by sector with predicted transits marked; flux in ${plot.unit}`}>
      {plot.yTicks.map(tick => <g key={tick.position}><line className={local.grid} x1={frame.left} x2={frame.width - frame.right} y1={tick.position} y2={tick.position} /><text x={frame.left - 8} y={tick.position + 4} textAnchor="end">{tick.label}</text></g>)}
      {plot.segments.map(segment => <g key={segment.label}>
        <path className={local.binned} d={segment.points} />
        <path className={local.marks} d={segment.marks} />
        <text x={segment.x + segment.width / 2} y={frame.height - 4} textAnchor="middle">{segment.label}</text>
      </g>)}
      <text transform={`translate(12 ${(frame.top + frame.height - 30) / 2}) rotate(-90)`} textAnchor="middle">{plot.unit}</text>
    </svg>}</div>
  </figure>;
}
