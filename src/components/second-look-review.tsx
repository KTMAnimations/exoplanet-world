"use client";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { variableText } from "@/lib/second-look";
import { eventsPlot, foldPlot, foldRange, sectorList, sigma, timelinePlot, type CurveBin, type CurveState, type Frame, type ReviewCurve, type TimelineCurve } from "@/lib/review-curve";
// Imported for their styles only: they keep the stylesheets in the order every page already loads them.
import "./field-guide";
import "./discovery.module.css";
import local from "./second-look.module.css";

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
