"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { loadBokeh, disposeBokeh, type BokehModel, type BokehView } from "@/lib/bokeh-client";
import { dipOverviewData, dipOverviewPosition, type DipOverviewSector, type DipPosition, type HuntMask } from "@/lib/hunt";
import styles from "./second-look.module.css";

/** The selected marker changes in place; the samples, axes and zoom stay put. */
export function DipOverview({ sectors, masked, selected }: { sectors: DipOverviewSector[]; masked?: HuntMask[]; selected?: DipPosition | null }) {
  const host = useRef<HTMLDivElement>(null);
  const marker = useRef<(BokehModel & { location: number }) | null>(null);
  const [error, setError] = useState(false), [attempt, setAttempt] = useState(0);
  const data = useMemo(() => dipOverviewData(sectors, masked), [sectors, masked]);
  const position = dipOverviewPosition(data, selected);
  const latest = useRef(position);
  useEffect(() => {
    latest.current = position;
    if (marker.current) { marker.current.visible = position != null; if (position != null) marker.current.location = position; }
  }, [position]);
  const encoded = JSON.stringify(data);
  useEffect(() => {
    const container = host.current!;
    let disposed = false, cleanup: (() => void) | undefined;
    void (async () => {
      try {
        const B = await loadBokeh(); if (disposed) return;
        const model = JSON.parse(encoded) as ReturnType<typeof dipOverviewData>;
        const p = B.Plotting.figure({ height: 220, sizing_mode: "stretch_width", tools: "pan,wheel_zoom,reset", active_scroll: null,
          toolbar_location: null, x_range: new B.Range1d({ start: -.02 * model.end, end: 1.02 * model.end }),
          extra_y_ranges: new Map([["masks", new B.Range1d({ start: 0, end: 1 })]]),
          min_border_left: 60, min_border_right: 10, min_border_top: 10, min_border_bottom: 30,
          y_axis_label: "ppm", outline_line_color: null, background_fill_color: "white", border_fill_color: "white" });
        Object.assign(p.xaxis, { ticker: new B.FixedTicker({ ticks: model.ticks }), major_label_overrides: new Map(model.ticks.map(tick => [tick, model.labels[String(tick)]])),
          axis_line_color: null, major_tick_line_color: null, minor_tick_line_color: null, major_label_text_font_size: "11px" });
        Object.assign(p.yaxis, { formatter: new B.NumeralTickFormatter({ format: "0,0" }), ticker: new B.BasicTicker({ desired_num_ticks: 4 }),
          axis_label_text_font_style: "normal", axis_label_text_font_size: "12px", major_label_text_font_size: "11px" });
        p.grid.grid_line_color = "#e4e9e7"; p.toolbar.logo = null;
        if (model.bands.length) {
          const bands = new B.ColumnDataSource({ name: "masked-windows", data: {
            left: model.bands.map(b => b.left), right: model.bands.map(b => b.right),
            start: model.bands.map(b => b.start), end: model.bands.map(b => b.end),
            name: model.bands.map(b => b.name), kind: model.bands.map(b => b.kind),
            timing: model.bands.map(b => b.timing), color: model.bands.map(b => b.color),
          } });
          const shading = p.quad({ left: { field: "left" }, right: { field: "right" }, bottom: 0, top: 1,
            source: bands, y_range_name: "masks", level: "underlay", fill_color: { field: "color" }, fill_alpha: .18, line_color: null });
          p.add_tools(new B.HoverTool({ renderers: [shading], tooltips: [["Masked", "@name"], ["Type", "@kind"],
            ["Start BTJD", "@start{0.000}"], ["End BTJD", "@end{0.000}"], ["Timing", "@timing"]] }));
        }
        const source = new B.ColumnDataSource({ data: { x: model.x, flux: model.flux, time: model.time, sector: model.sector } });
        const points = p.scatter({ field: "x" }, { field: "flux" }, { source, size: 3, marker: "circle", fill_color: "#34443c", line_color: null });
        p.add_tools(new B.HoverTool({ renderers: [points], tooltips: [["Sector", "@sector"], ["BTJD", "@time{0.000}"], ["Flux", "@flux{0,0} ppm"]] }));
        const span = new B.Span({ location: latest.current ?? 0, dimension: "height", visible: latest.current != null,
          line_color: "#c45b18", line_width: 2, line_dash: "dashed", name: "selected-dip" }) as BokehModel & { location: number };
        p.add_layout(span);
        const view: BokehView = await B.Plotting.show(p, container);
        cleanup = () => disposeBokeh(B, view);
        if (disposed) { cleanup(); return; }
        await view.ready;
        if (disposed) return;
        marker.current = span; span.visible = latest.current != null; span.location = latest.current ?? 0;
        setError(false);
      } catch { if (!disposed) setError(true); }
    })();
    return () => { disposed = true; marker.current = null; cleanup?.(); container.replaceChildren(); };
  }, [encoded, attempt]);
  return <figure className={`${styles.plot} ${styles.timeline}`}>
    <figcaption><strong>Saved sectors</strong><span>{selected && position != null ? `Viewing BTJD ${selected.mid_btjd.toFixed(3)}${selected.sector != null ? ` · S${selected.sector}` : ""}` : "Select a dip"}</span></figcaption>
    {data.masks.length > 0 && <div className={styles.maskLegend} aria-label="Masked intervals"><span>Masked:</span>{data.masks.map((mask, i) => <span key={i}>
      {mask.available && <i aria-hidden="true" style={{ backgroundColor: mask.color }} />}{mask.name}{!mask.available ? " · timing unavailable" : mask.estimated ? " · estimated" : ""}
    </span>)}</div>}
    {error && <p role="alert">Could not load the overview. <button className="text-button" onClick={() => setAttempt(a => a + 1)}>Retry</button></p>}
    <div ref={host} className={styles.dipOverview} role="img" aria-label={`Saved-sector light curve with ${data.masks.filter(m => m.available).length} labelled masks${selected ? `; selected dip at BTJD ${selected.mid_btjd.toFixed(3)}` : ""}`} />
  </figure>;
}
