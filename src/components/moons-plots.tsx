"use client";

import { useEffect, useRef, useState } from "react";
import { Download, Move, RotateCcw, ZoomIn } from "lucide-react";
import { loadBokeh, disposeBokeh, type BokehFigure, type BokehLibrary, type BokehModel, type BokehView } from "@/lib/bokeh-client";
import { timingPlotCsv, timingPlotData, timingQuality, transitPlotCsv, transitPlotData } from "@/lib/moons-plot-data";
import { moonSegment, type MoonEvent, type MoonReviewCurve } from "@/lib/moons";
import styles from "./moons-plots.module.css";

const observation = "#424b57", planetColor = "#0072b2", moonColor = "#d55e00";
type Controller = { view: BokehView; plots: BokehFigure[]; moon?: (visible: boolean) => void; residual?: (visible: boolean) => void; select?: (key: string) => void };
export type PlotSeries = { label: string; x: number[]; y: number[]; error?: number[]; line?: boolean; color?: string };
type DataSpec = { kind: "data"; title: string; xLabel: string; yLabel: string; series: PlotSeries[]; logX?: boolean };
type Spec = { kind: "transit"; curve: MoonReviewCurve } | { kind: "timing"; events: MoonEvent[]; reference: string } | DataSpec;

function figure(B: BokehLibrary, height: number, title: string, yLabel: string, xRange?: BokehFigure["x_range"], logX = false) {
  const p = B.Plotting.figure({ height, sizing_mode: "stretch_width", title, y_axis_label: yLabel,
    ...(xRange ? { x_range: xRange } : {}), x_axis_type: logX ? "log" : "linear", tools: "pan,box_zoom,wheel_zoom,reset", active_scroll: null,
    toolbar_location: null, min_border_left: 76, min_border_right: 20, min_border_top: 12, min_border_bottom: 12,
    background_fill_color: "#ffffff", border_fill_color: "#ffffff", outline_line_color: "#d9dfe5" });
  Object.assign(p.xaxis, { axis_label_text_font: "sans-serif", axis_label_text_font_size: "12px", axis_label_text_font_style: "normal",
    major_label_text_font_size: "11px", axis_line_color: "#82909d", minor_tick_line_color: null, major_tick_line_color: "#82909d" });
  Object.assign(p.yaxis, { axis_label_text_font: "sans-serif", axis_label_text_font_size: "12px", axis_label_text_font_style: "normal",
    major_label_text_font_size: "11px", axis_line_color: "#82909d", minor_tick_line_color: null, major_tick_line_color: "#82909d",
    ticker: new B.BasicTicker({ desired_num_ticks: 5 }) });
  Object.assign(p.title, { text_font_size: "12px", text_font_style: "normal", text_color: "#44515f" });
  p.grid.grid_line_color = "#edf0f3"; p.toolbar.logo = null;
  return p;
}

async function draw(B: BokehLibrary, host: HTMLElement, spec: Spec, onSelect?: (key: string) => void): Promise<Controller> {
  if (spec.kind === "data") {
    const p = figure(B, 310, spec.title, spec.yLabel, undefined, spec.logX);
    p.xaxis.axis_label = spec.xLabel;
    spec.series.forEach((series, index) => {
      const color = series.color ?? [planetColor, moonColor, observation, "#009e73"][index % 4];
      const error = series.error ?? series.y.map(() => 0);
      const source = new B.ColumnDataSource({ data: { x: series.x, y: series.y, error,
        lower: series.y.map((y, i) => y - error[i]), upper: series.y.map((y, i) => y + error[i]) } });
      if (series.error) p.segment({ field: "x" }, { field: "lower" }, { field: "x" }, { field: "upper" }, { source, line_color: color, line_alpha: .4 });
      const options = { source, line_color: color, legend_label: series.label };
      const points = series.line ? p.line({ field: "x" }, { field: "y" }, { ...options, line_width: 1.6 })
        : p.scatter({ field: "x" }, { field: "y" }, { ...options, fill_color: color, fill_alpha: .8, size: 5 });
      p.add_tools(new B.HoverTool({ renderers: [points], tooltips: [[spec.xLabel, "@x{0.00000}"], [spec.yLabel, "@y{0.000}"], ...(series.error ? [["1σ", "@error{0.000}"]] : [])] }));
    });
    Object.assign(p.legend, { visible: spec.series.length > 1 && spec.series.length <= 4, location: "top_right", label_text_font_size: "11px", background_fill_alpha: .9 });
    return { view: await B.Plotting.show(p, host), plots: [p] };
  }
  if (spec.kind === "timing") {
    const data = timingPlotData(spec.events), source = new B.ColumnDataSource({ data: { ...data, campaign: data.sector.map(moonSegment) } });
    const p = figure(B, 310, `Reference: ${spec.reference}`, "O − C (seconds)");
    p.xaxis.axis_label = "Transit midpoint (BTJD)";
    p.add_layout(new B.Span({ location: 0, dimension: "width", line_color: "#84919d", line_dash: "dashed", line_width: 1 }));
    p.segment({ field: "time" }, { field: "lower" }, { field: "time" }, { field: "upper" }, { source, line_color: observation, line_alpha: .45 });
    const points = p.scatter({ field: "time" }, { field: "offset" }, { source, marker: "circle", size: 8, fill_color: planetColor, line_color: "white", line_width: 1,
      selection_fill_color: moonColor, selection_line_color: "#8c3500", nonselection_fill_alpha: .7, nonselection_line_alpha: .7 });
    p.add_tools(new B.HoverTool({ renderers: [points], tooltips: [["Midpoint", "@time{0.0000000} BTJD"], ["Orbit", "@cycle"], ["Campaign", "@campaign"], ["O − C", "@offset{0.00} s"], ["1σ uncertainty", "@error{0.00} s"], ["Quality", "@quality"]] }));
    let selecting = false;
    if (onSelect) {
      const tap = new B.TapTool({ renderers: [points] }); p.add_tools(tap); p.toolbar.active_tap = tap;
      source.selected.properties.indices.change.connect(() => {
        const key = data.key[source.selected.indices[0]];
        if (!selecting && key) onSelect(key);
      });
    }
    return { view: await B.Plotting.show(p, host), plots: [p], select: key => {
      selecting = true; const index = data.key.indexOf(key); source.selected.indices = index < 0 ? [] : [index]; selecting = false;
    } };
  }
  const { curve } = spec, data = transitPlotData(curve);
  const source = new B.ColumnDataSource({ data });
  const range = new B.Range1d({ start: Math.min(...data.hours), end: Math.max(...data.hours) });
  const main = figure(B, 340, `${moonSegment(curve.sector)} · orbit ${curve.cycle}${curve.held_out ? " · held out" : ""}`, "Normalized flux", range);
  main.yaxis.formatter = new B.NumeralTickFormatter({ format: "0.0000" });
  main.xaxis.visible = curve.has_fit === false;
  main.xaxis.axis_label = "Hours from predicted transit centre";
  main.segment({ field: "hours" }, { field: "lower" }, { field: "hours" }, { field: "upper" }, { source, line_color: observation, line_alpha: .22, line_width: 1 });
  const points = main.scatter({ field: "hours" }, { field: "flux" }, { source, marker: "circle", size: 4.5, fill_color: observation, fill_alpha: .65, line_color: null, legend_label: curve.sector < 0 ? "Kepler" : "TESS" });
  if (curve.has_fit !== false) main.line({ field: "hours" }, { field: "planet" }, { source, line_color: planetColor, line_width: 2.2, legend_label: curve.has_moon === false ? "Transit fit" : "Planet" });
  const moon = curve.has_moon === false ? undefined : main.line({ field: "hours" }, { field: "moon" }, { source, line_color: moonColor, line_width: 2.2, legend_label: "Planet + exomoon" });
  Object.assign(main.legend, { location: "center", orientation: "horizontal", label_text_font_size: "11px", border_line_alpha: 0,
    glyph_width: 16, label_standoff: 4, spacing: 8, padding: 4, margin: 0 });
  const legend = main.legend; main.remove_layout(legend); main.add_layout(legend, "above");
  main.add_tools(new B.HoverTool({ renderers: [points], tooltips: [["BTJD", "@time{0.0000000}"], ["From transit", "@hours{0.000} h"], ["Normalized flux", "@flux{0.000000}"], ["1σ uncertainty", "@error{0.000000}"], ["Cadences in bin", "@cadences"]] }));
  if (curve.has_fit === false) return { view: await B.Plotting.show(main, host), plots: [main] };
  const residual = figure(B, 190, "", "Residual (ppm)", range);
  residual.xaxis.axis_label = "Hours from transit centre";
  residual.add_layout(new B.Span({ location: 0, dimension: "width", line_color: "#84919d", line_dash: "dashed", line_width: 1 }));
  const residualSource = new B.ColumnDataSource({ data: {} });
  function selectMoon(visible: boolean) {
    if (moon) moon.visible = visible;
    const values = moon && visible ? data.moonResidual : data.planetResidual;
    residual.title.text = moon ? `Observed − ${visible ? "planet + exomoon" : "planet"} model` : "Observed − transit fit";
    residualSource.data = { hours: data.hours, residual: values, error: data.residualError,
      lower: values.map((value, i) => value - data.residualError[i]), upper: values.map((value, i) => value + data.residualError[i]) };
  }
  selectMoon(true);
  residual.segment({ field: "hours" }, { field: "lower" }, { field: "hours" }, { field: "upper" }, { source: residualSource, line_color: observation, line_alpha: .22 });
  const residualPoints = residual.scatter({ field: "hours" }, { field: "residual" }, { source: residualSource, marker: "circle", size: 4, fill_color: observation, fill_alpha: .65, line_color: null });
  residual.add_tools(new B.HoverTool({ renderers: [residualPoints], tooltips: [["From transit", "@hours{0.000} h"], ["Residual", "@residual{0.0} ppm"], ["1σ uncertainty", "@error{0.0} ppm"]] }));
  function showResidual(visible: boolean) {
    residual.visible = visible; main.xaxis.visible = !visible; main.xaxis.axis_label = "Hours from transit centre";
  }
  showResidual(false);
  const grid = B.Plotting.gridplot([[main], [residual]], { sizing_mode: "stretch_width", toolbar_location: null, merge_tools: true });
  return { view: await B.Plotting.show(grid, host), plots: [main, residual], moon: selectMoon, residual: showResidual };
}

function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob), anchor = document.createElement("a");
  anchor.href = url; anchor.download = name; anchor.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function selectInteraction(plots: BokehFigure[], mode: "pan" | "zoom") {
  for (const p of plots) {
    const tools = p.toolbar.tools as BokehModel[];
    p.toolbar.active_drag = tools.find(tool => tool.type === (mode === "pan" ? "PanTool" : "BoxZoomTool"));
    p.toolbar.active_scroll = mode === "zoom" ? tools.find(tool => tool.type === "WheelZoomTool") : null;
  }
}

function ScientificPlot({ spec, label, filename, selection, onSelect }: { spec: Spec; label: string; filename: string; selection?: string; onSelect?: (key: string) => void }) {
  const host = useRef<HTMLDivElement>(null), chart = useRef<Controller | null>(null);
  const selectionRef = useRef(selection), callbackRef = useRef(onSelect);
  useEffect(() => { callbackRef.current = onSelect; selectionRef.current = selection; chart.current?.select?.(selection ?? ""); }, [selection, onSelect]);
  const [error, setError] = useState(""), [ready, setReady] = useState(false), [attempt, setAttempt] = useState(0);
  const [moonVisible, setMoonVisible] = useState(true);
  const [residualVisible, setResidualVisible] = useState(false);
  const [drag, setDrag] = useState("pan");
  // Polling returns new objects; retain zoom and the canvas unless the data changed.
  const encoded = JSON.stringify(spec);
  useEffect(() => {
    const container = host.current!; let cancelled = false, cleanup: (() => void) | undefined;
    void (async () => {
      try {
        const B = await loadBokeh(); if (cancelled) return;
        const controller = await draw(B, container, JSON.parse(encoded), key => callbackRef.current?.(key));
        cleanup = () => disposeBokeh(B, controller.view);
        if (cancelled) { cleanup(); return; }
        await controller.view.ready;
        if (cancelled) return;
        chart.current = controller; controller.select?.(selectionRef.current ?? ""); setMoonVisible(true); setResidualVisible(false); setDrag("pan"); setReady(true); setError("");
      } catch (error) { if (!cancelled) { console.error("Bokeh plot failed", error); setError("Could not load the plot."); } }
    })();
    return () => { cancelled = true; cleanup?.(); chart.current = null; container.replaceChildren(); };
  }, [encoded, attempt]);
  const hasMoon = spec.kind === "transit" && spec.curve.has_moon !== false;
  function interaction(mode: "pan" | "zoom") {
    setDrag(mode);
    selectInteraction(chart.current?.plots ?? [], mode);
  }
  function csv() {
    const quote = (value: string | number) => JSON.stringify(String(value));
    const content = spec.kind === "transit" ? transitPlotCsv(spec.curve) : spec.kind === "timing" ? timingPlotCsv(spec.events)
      : [["series", spec.xLabel, spec.yLabel, "1 sigma"].map(quote).join(","), ...spec.series.flatMap(series => series.x.map((x, i) => [series.label, x, series.y[i], series.error?.[i] ?? ""].map(quote).join(",")))].join("\n");
    download(new Blob([content], { type: "text/csv" }), `${filename}.csv`);
  }
  return <div className={styles.chart} data-plot-ready={ready && !error}>
    <div className={styles.controls}>
      {hasMoon && <label><input type="checkbox" disabled={!ready || !!error} checked={moonVisible} onChange={event => { setMoonVisible(event.target.checked); chart.current?.moon?.(event.target.checked); }} />Planet + fitted exomoon</label>}
      {spec.kind === "transit" && spec.curve.has_fit !== false && <label><input type="checkbox" disabled={!ready || !!error} checked={residualVisible} onChange={event => { setResidualVisible(event.target.checked); chart.current?.residual?.(event.target.checked); }} />Flux residuals</label>}
      <div><button disabled={!ready} aria-pressed={drag === "pan"} onClick={() => interaction("pan")} title="Drag to pan"><Move size={13} />Pan</button>
        <button disabled={!ready} aria-pressed={drag === "zoom"} onClick={() => interaction("zoom")} title="Drag a rectangle or scroll to zoom"><ZoomIn size={13} />Zoom</button>
        <button disabled={!ready} onClick={() => chart.current?.plots.forEach(plot => plot.reset.emit())}><RotateCcw size={13} />Reset</button>
        <button disabled={!ready} onClick={() => void chart.current?.view.export("png", true).to_blob().then(blob => download(blob, `${filename}.png`))}><Download size={13} />PNG</button>
        <button onClick={csv}>CSV</button></div>
    </div>
    {error ? <p role="alert">{error} <button onClick={() => setAttempt(value => value + 1)}>Retry</button></p> : !ready && <p role="status">Loading plot…</p>}
    <div ref={host} className={styles.canvas} role="group" aria-label={label} />
  </div>;
}

export function CurvePlot({ curve }: { curve: MoonReviewCurve }) {
  if (!transitPlotData(curve).time.length) return <p>No usable light-curve samples.</p>;
  return <ScientificPlot key={`${curve.sector}:${curve.cycle}`} spec={{ kind: "transit", curve }} label={`Transit and residual plots, sector ${curve.sector}, orbit ${curve.cycle}`} filename={`exomoon-sector-${curve.sector}-orbit-${curve.cycle}`} />;
}

export function DataPlot({ title, xLabel, yLabel, series, logX = false }: Omit<DataSpec, "kind">) {
  if (!series.some(item => item.x.length)) return <p>No usable measurements for this plot.</p>;
  return <ScientificPlot spec={{ kind: "data", title, xLabel, yLabel, series, logX }} label={title} filename={`exomoon-${title.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`} />;
}

export function TimingPlot({ events, reference = "best linear ephemeris", selection, onSelect }: { events: MoonEvent[]; reference?: string; selection?: string; onSelect?: (key: string) => void }) {
  const [showFlagged, setShowFlagged] = useState(false);
  const flagged = events.filter(event => event.state !== "measured" && Number.isFinite(event.timing_residual_seconds)).length;
  const plotted = timingQuality(events, showFlagged);
  return <div>
    {flagged > 0 && <label className={styles.quality}><input type="checkbox" checked={showFlagged} onChange={event => setShowFlagged(event.target.checked)} />Show flagged measurements ({flagged})</label>}
    {timingPlotData(plotted).cycle.length > 0 ? <ScientificPlot spec={{ kind: "timing", events: plotted, reference }} selection={selection} onSelect={onSelect} label={`Transit timing offsets from the ${reference}, with one-sigma uncertainties`} filename="exomoon-transit-timing" /> : <p className={styles.empty}>At least three unflagged midpoints are needed to fit a shared period.</p>}
  </div>;
}
