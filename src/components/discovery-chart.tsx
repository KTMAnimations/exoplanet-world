"use client";
import { useId, useMemo, useState } from "react";
import styles from "./discovery.module.css";

export function DiscoveryChart({ points, xLabel, yLabel, label, line = false, model, errors = false }: { points: number[][]; xLabel: string; yLabel: string; label: string; line?: boolean; model?: number[][]; errors?: boolean }) {
  const id = useId();
  const [zoom, setZoom] = useState(100);
  const [position, setPosition] = useState(0);
  const [hover, setHover] = useState<number[] | null>(null);
  const geometry = useMemo(() => {
    const sorted = points.filter(p => Number.isFinite(p[0]) && Number.isFinite(p[1])).toSorted((a, b) => a[0] - b[0]);
    if (!sorted.length) return null;
    const lo = sorted[0][0], hi = sorted.at(-1)![0];
    const span = (hi - lo || 1) * zoom / 100;
    const xmin = lo + (hi - lo - span) * position / 100, xmax = xmin + span;
    const visible = sorted.filter(p => p[0] >= xmin && p[0] <= xmax);
    if (!visible.length) return null;
    const ys = [...visible.flatMap(p => errors && Number.isFinite(p[2]) ? [p[1] - p[2], p[1] + p[2]] : [p[1]]), ...(model ?? []).map(p => p[1])].toSorted((a, b) => a - b);
    const min = ys[0], max = ys.at(-1)!;
    const pad = (max - min || .001) * .12;
    const ymin = min - pad, ymax = max + pad;
    const x = (value: number) => 68 + (value - xmin) / (xmax - xmin) * 820;
    const y = (value: number) => 22 + (ymax - value) / (ymax - ymin) * 236;
    const path = line ? visible.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(2)},${y(p[1]).toFixed(2)}`).join(" ") : visible.map(p => `M${x(p[0]).toFixed(2)},${y(p[1]).toFixed(2)}h.01`).join(" ");
    return { visible, xmin, xmax, ymin, ymax, x, y, path };
  }, [points, line, zoom, position, errors, model]);
  if (!geometry) return <p className={styles.empty}>No usable points for this view.</p>;
  const g = geometry;
  const format = (n: number) => Math.abs(n) >= 100 ? n.toFixed(1) : Math.abs(n) >= 2 ? n.toFixed(2) : n.toFixed(4);
  return <figure className={styles.chart}>
    <svg viewBox="0 0 920 312" role="img" aria-labelledby={id} onMouseLeave={() => setHover(null)} onMouseMove={event => {
      const bounds = event.currentTarget.getBoundingClientRect();
      const value = g.xmin + ((event.clientX - bounds.left) / bounds.width * 920 - 68) / 820 * (g.xmax - g.xmin);
      setHover(g.visible.reduce((best, p) => Math.abs(p[0] - value) < Math.abs(best[0] - value) ? p : best, g.visible[0]));
    }}>
      <title id={id}>{label}. {xLabel} against {yLabel}. {points.length.toLocaleString()} displayed samples.</title>
      {[0, 1, 2, 3, 4].map(i => { const y = 22 + i * 59, value = g.ymax - (g.ymax - g.ymin) * i / 4; return <g key={i}><line x1="68" x2="888" y1={y} y2={y} stroke="#e5ebe8" /><text x="58" y={y + 4} textAnchor="end">{format(value)}</text></g>; })}
      {[0, 1, 2, 3, 4].map(i => <text key={i} x={68 + i * 205} y="278" textAnchor="middle">{format(g.xmin + (g.xmax - g.xmin) * i / 4)}</text>)}
      <defs><clipPath id={`${id}-plot`}><rect x="68" y="22" width="820" height="236" /></clipPath></defs>
      <g clipPath={`url(#${id}-plot)`}>
      {errors && g.visible.map((p, i) => Number.isFinite(p[2]) && <line key={i} x1={g.x(p[0])} x2={g.x(p[0])} y1={g.y(p[1] - p[2])} y2={g.y(p[1] + p[2])} stroke="#a9b9af" strokeWidth="1" />)}
      <path d={g.path} fill="none" stroke={line ? "#008453" : "#445a50"} strokeWidth={line ? 1.5 : 2.3} strokeLinecap="round" opacity={line ? 1 : .48} />
      {model && <path d={model.map((p, i) => `${i ? "L" : "M"}${g.x(p[0])},${g.y(p[1])}`).join(" ")} stroke="#c25a46" strokeWidth="2" fill="none" />}
      {hover && <><line x1={g.x(hover[0])} x2={g.x(hover[0])} y1="22" y2="258" stroke="#008453" strokeDasharray="3 4" /><circle cx={g.x(hover[0])} cy={g.y(hover[1])} r="4" fill="#008453" /></>}
      </g>
      <text x="478" y="306" textAnchor="middle">{xLabel}</text><text transform="translate(13 140) rotate(-90)" textAnchor="middle">{yLabel}</text>
    </svg>
    <figcaption className={styles.chartTools}><span aria-live="off">{hover ? `${format(hover[0])} · ${format(hover[1])}` : label}</span><label>Window <input aria-label={`${label} visible window`} type="range" min="5" max="100" value={zoom} onChange={e => setZoom(Number(e.target.value))} /></label>{zoom < 100 && <label>Position <input aria-label={`${label} window position`} type="range" min="0" max="100" value={position} onChange={e => setPosition(Number(e.target.value))} /></label>}<button type="button" onClick={() => { setZoom(100); setPosition(0); }}>Reset</button></figcaption>
  </figure>;
}
