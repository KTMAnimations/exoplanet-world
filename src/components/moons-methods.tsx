"use client";

import { useState } from "react";
import { moonNumber, moonSegment, type MoonCoverage, type MoonResult, type MoonIndicatorScan, type MoonMethodCalibration } from "@/lib/moons";
import { DataPlot, type PlotSeries } from "./moons-plots";
import styles from "./moons.module.css";

function series(label: string, rows: number[][], y = 1, error?: number, line = false): PlotSeries {
  return { label, x: rows.map(row => row[0]), y: rows.map(row => row[y]),
    ...(error === undefined ? {} : { error: rows.map(row => row[error]) }), line };
}

export function CoveragePlots({ coverage }: { coverage: MoonCoverage[] }) {
  const [limit, setLimit] = useState(12);
  if (!coverage.length) return null;
  const missing = coverage.flatMap(item => item.expected.filter(event => event.state !== "measured").map(event => ({ ...event, sector: item.sector })));
  const counts = coverage.reduce((sum, item) => [sum[0] + item.observed_points, sum[1] + item.usable_points], [0, 0]);
  return <section className={styles.evidenceSection} id="coverage"><h3>Observing coverage</h3>
    <p className={styles.small}>{counts[1].toLocaleString()} of {counts[0].toLocaleString()} timestamped samples retained. Gaps between campaigns contain no observations.</p>
    <DataPlot title="Archive sampling" xLabel="Time (BTJD)" yLabel="Samples per day" series={coverage.flatMap(item => [
      { label: `${moonSegment(item.sector)} · observed`, x: item.bins.map(row => (row[0] + row[1]) / 2), y: item.bins.map(row => row[2] / (row[1] - row[0])), line: true, color: "#8c959e" },
      { label: `${moonSegment(item.sector)} · retained`, x: item.bins.map(row => (row[0] + row[1]) / 2), y: item.bins.map(row => row[3] / (row[1] - row[0])), line: true, color: "#0072b2" },
    ])} />
    <p className={styles.small}>Grey: timestamped samples. Blue: samples used in fitting. Counts are binned; transit checks below use exact timestamps.</p>
    <details className={styles.provenance}><summary>Unmeasured or flagged transits ({missing.length})</summary>
      <p className={styles.small}>Predicted from each campaign’s planet ephemeris. Only times within downloaded campaigns are listed.</p>
      <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Campaign</th><th>Predicted BTJD</th><th>Observed / usable samples</th><th>Status</th></tr></thead>
        <tbody>{missing.slice(0, limit).map(event => <tr key={`${event.sector}:${event.cycle}`}><td>{moonSegment(event.sector)}</td><td>{moonNumber(event.time_btjd, 6)}</td><td>{event.observed_points} / {event.usable_points}</td><td>{({ "no-observations": "Observation gap", "quality-excluded": "Quality cuts removed all samples", "not-fitted": "Not fitted", flagged: "Flagged fit" } as Record<string, string>)[event.state] ?? event.state.replaceAll("-", " ")}</td></tr>)}</tbody></table></div>
      {missing.length > limit && <button className="text-button" onClick={() => setLimit(value => value + 30)}>Show more ({missing.length - limit})</button>}
    </details>
  </section>;
}

function PeriodPlots({ scan, name, unit }: { scan?: MoonIndicatorScan; name: string; unit: string }) {
  if (!scan?.spectrum?.length) return <p>Too few usable measurements for this search.</p>;
  return <>
    <DataPlot title={`${name} period search`} xLabel="Sampled period (planet orbits)" yLabel="Fit improvement (Δχ²)" series={[series(name, scan.spectrum, 1, undefined, true)]} logX />
    <p className={styles.small}>{scan.frequencies_tested} trial frequencies{scan.frequency_grid_capped ? " · grid capped" : ""}. These are sampled variation periods; an exomoon’s orbital period may be aliased.</p>
    {scan.fold && <><DataPlot title={`${name} at the strongest sampled period`} xLabel="Phase" yLabel={`${name} variation (${unit})`} series={[series("Measurements", scan.fold.points, 1, 2), series("Sinusoid", scan.fold.model, 1, undefined, true)]} />
      <p className={styles.small}>Folded at {moonNumber(scan.fold.period_in_planet_orbits, 4)} planet orbits. Fitted trends and campaign offsets removed.</p></>}
  </>;
}

const methods = ["Timing", "Duration", "Depth", "Sampling aliases", "Extra dips", "Transit Origami", "Residual stack"] as const;
export function MethodPlots({ result, pending }: { result?: MoonResult["result"]; pending?: boolean }) {
  const [method, setMethod] = useState<typeof methods[number]>("Timing");
  const indicators = result?.indicators, origami = result?.origami;
  const shadows = result?.shadows?.peaks ?? [];
  return <section id="methods" className={styles.evidenceSection}><div className={styles.sectionHead}><div><h3>Search outputs</h3><p>Scores require matching noise and injection controls.</p></div>
    <label className={styles.filter}>Method<select aria-label="Search method" value={method} onChange={event => setMethod(event.target.value as typeof method)}>{methods.map(value => <option key={value}>{value}</option>)}</select></label></div>
    {!result ? <p>{pending ? "Complementary searches queued." : "Search outputs will appear after transit measurements finish."}</p> : <>
      {method === "Timing" && <PeriodPlots scan={indicators?.timing} name="Timing" unit="seconds" />}
      {method === "Duration" && <PeriodPlots scan={indicators?.duration} name="Duration" unit="hours" />}
      {method === "Depth" && <PeriodPlots scan={indicators?.depth} name="Depth" unit="ppm" />}
      {method === "Sampling aliases" && <><DataPlot title="Timing sampling window" xLabel="Sampled period (planet orbits)" yLabel="Normalized window power" series={[series("Sampling", indicators?.timing?.spectrum ?? [], 2, undefined, true)]} logX /><p className={styles.small}>Peaks show periods introduced by observation timing and weights. They are not detections or false-alarm probabilities.</p></>}
      {method === "Extra dips" && <><DataPlot title="Residual dip candidates" xLabel="Offset from planet transit (hours)" yLabel="Dip depth (ppm)" series={[{ label: "Candidate dips", x: shadows.map(value => value.offset_hours), y: shadows.map(value => value.depth_ppm), error: shadows.map(value => value.depth_ppm / value.formal_snr) }]} /><p className={styles.small}>Box searches after subtracting the fitted planet. Reported errors are local; stellar activity, other planets and processing can also produce dips.</p>
        <details className={styles.provenance}><summary>Dip measurements ({shadows.length})</summary><div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Campaign / orbit</th><th>Offset</th><th>Duration</th><th>Depth</th><th>Formal S/N</th></tr></thead><tbody>{shadows.map((value, index) => <tr key={index}><td>{moonSegment(value.sector)} / {value.cycle}</td><td>{moonNumber(value.offset_hours)} h</td><td>{moonNumber(value.duration_hours)} h</td><td>{moonNumber(value.depth_ppm)} ppm</td><td>{moonNumber(value.formal_snr)}</td></tr>)}</tbody></table></div></details></>}
      {method === "Transit Origami" && <>{origami?.scan.length ? <DataPlot title="Transit Origami mass search" xLabel="Exomoon / planet mass ratio" yLabel="Fit improvement (Δχ²)" series={[series("Alignment score", origami.scan, 1, undefined, true)]} logX /> : <p>{origami?.reason ?? "Transit Origami is queued."}</p>}
        {origami?.fold && <DataPlot title="Aligned possible moon transits" xLabel="Time / planet transit duration" yLabel="Relative flux (ppm)" series={[series("Aligned photometry", origami.fold.points, 1, 2)]} />}
        <p className={styles.small}>Zero marks the predicted exomoon centre. Planet transits are masked. Timing offsets predict possible moon positions at each trial mass ratio; local Gaussian timing errors are propagated. A successful alignment does not establish an exomoon orbit.</p>
        <details className={styles.provenance}><summary>Method assumptions</summary>{origami?.assumptions.map(value => <p key={value}>{value}</p>)}<a href="https://arxiv.org/abs/2108.02903" target="_blank" rel="noreferrer">Transit Origami — Kipping (2021)</a></details></>}
      {method === "Residual stack" && <><DataPlot title="Planet-aligned flux residuals" xLabel="Time / transit duration" yLabel="Observed − planet model (ppm)" series={[series("Residual stack", origami?.residual_stack?.points ?? [], 1, 2)]} /><p className={styles.small}>Weighted residuals across measured transits. This stack is a diagnostic; no orbital sampling model or exomoon occurrence rate is fitted.</p></>}
    </>}
  </section>;
}

export function MethodControls({ calibration }: { calibration: MoonMethodCalibration }) {
  return <details className={styles.provenance}><summary>Controls by method</summary>
    <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Search</th><th>Maximum score</th><th>Null trials</th><th>Empirical tail</th><th>Resolution</th></tr></thead><tbody>
      {calibration.methods.map(row => <tr key={row.method}><td>{({ timing: "Timing", duration: "Duration", depth: "Depth", origami: "Transit Origami", "extra-dips": "Extra dips" } as Record<string,string>)[row.method]}</td><td>{moonNumber(row.reference_score)}</td><td>{row.null_trials}</td><td>{row.empirical_tail_probability === null ? "Pending" : `${moonNumber(row.empirical_tail_probability * 100, 1)}%`}</td><td>{row.resolution === null ? "—" : `${moonNumber(row.resolution * 100, 1)}%`}</td></tr>)}
    </tbody></table></div><p className={styles.small}>Per-target controls; these are not exomoon probabilities. Few trials give coarse resolution.</p>
    {calibration.methods.map(row => row.injections.length ? <details key={row.method} className={styles.provenance}><summary>{row.method === "origami" ? "Transit Origami" : row.method} injection recovery</summary>
      <p className={styles.small}>Recovery rule: maximum score ≥ {row.threshold}. This measures signal recovery, not a unique orbit.</p>
      <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Radius / planet radius</th><th>Recovered / tested</th><th>95% interval</th></tr></thead><tbody>{row.injections.map(cell => <tr key={cell.id}><td>{moonNumber(cell.parameters.radius_relative_to_planet, 3)}</td><td>{cell.recovered} / {cell.trials}</td><td>{moonNumber(cell.binomial_interval_95[0] * 100, 1)}–{moonNumber(cell.binomial_interval_95[1] * 100, 1)}%</td></tr>)}</tbody></table></div>
    </details> : null)}
  </details>;
}
