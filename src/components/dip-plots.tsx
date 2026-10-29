"use client";
import { useMemo, type ReactNode } from "react";
import { days } from "@/lib/toi-followup";
import { bins, dipRange, sectorPlot, type HuntFigures, type DipPosition } from "@/lib/hunt";
import { Fold, useCanvas } from "./second-look-review";
import { DipOverview } from "./dip-overview";
import local from "./second-look.module.css";

/** A dip's review panels: the dip, its repeats folded, raw PDCSAP and SAP flux, and its sector. Compact puts them in one shorter row for the guide. */
export function DipPlots({ detail, compact, selectedDip = detail, dipMessage, selectedEvent = selectedDip }: { detail: HuntFigures; compact?: boolean; selectedDip?: HuntFigures | null; dipMessage?: ReactNode; selectedEvent?: DipPosition | null }) {
  const cutout = detail.cutout;
  const raw = useMemo(() => [{ bins: bins((cutout?.raw ?? []).map(([h, f]) => [h, f])) }, { bins: bins((cutout?.raw ?? []).map(([h, , r]) => [h, r])) }], [cutout]);
  const rawRange = useMemo(() => dipRange((cutout?.raw ?? []).map(([h, f]) => [h, f] as [number, number]), detail.depth_ppm), [cutout, detail.depth_ppm]);
  const group = detail.groups.find(item => item.fold?.length);
  const folded = useMemo(() => group ? [{ bins: bins(group.fold) }] : [], [group]);
  const foldRange = useMemo(() => dipRange(group?.fold ?? [], group?.depth_ppm ?? 0), [group]);
  const foldHalf = group ? Math.max(...group.fold.map(point => Math.abs(point[0])), group.duration_hours) : 0;
  return <div className={`${local.plots} ${group ? "" : local.single} ${compact ? local.compact : ""}`}>
    <IndividualDip detail={selectedDip} message={dipMessage} />
    {group && <Fold title={`Folded at ${days(group.best_period_days)}`} note={`${group.members.length} dips`}
      series={folded} half={foldHalf} hours={group.duration_hours} range={foldRange} label="Hours from mid-dip" />}
    {cutout && <Fold title={<><span className={local.oddKey}>PDCSAP</span> · <span className={local.evenKey}>SAP</span></>} note="Not detrended"
      series={raw} half={24} hours={detail.duration_hours} range={rawRange} label="Hours from mid-dip" />}
    {detail.overview?.length ? <DipOverview sectors={detail.overview} masked={detail.masked} selected={selectedEvent} /> : cutout && <SectorFigure detail={detail} />}
  </div>;
}

/** Only this panel receives the selected event or its loading/error state. */
export function IndividualDip({ detail, message }: { detail: HuntFigures | null; message?: ReactNode }) {
  const cutout = detail?.cutout;
  const range = useMemo(() => dipRange(cutout?.dip ?? [], detail?.depth_ppm ?? 0), [cutout, detail?.depth_ppm]);
  const series = useMemo(() => [{ bins: bins(cutout?.dip ?? []) }], [cutout]);
  if (!detail || !cutout) return <figure className={`${local.plot} ${local.transit}`}>
    <figcaption><strong>Dip</strong></figcaption><div className={local.canvas}><div className={local.dipState}>{message ?? "No saved close-up for this dip."}</div></div>
  </figure>;
  const half = Math.max(...cutout.dip.map(point => Math.abs(point[0])), detail.duration_hours);
  return <Fold className={local.transit} title="Dip" note={detail.sap_ratio != null ? `SAP depth ${Math.round(detail.sap_ratio * 100)}% of PDCSAP` : ""}
    series={series} half={half} hours={detail.duration_hours} range={range} label="Hours from mid-dip" />;
}

function SectorFigure({ detail }: { detail: HuntFigures }) {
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
