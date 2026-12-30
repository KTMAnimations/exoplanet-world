import Link from "next/link";
import type { ReactNode } from "react";
import type { RomanOgleComparison, RomanOgleMethod, RomanResultDetail } from "@/lib/roman-types";
import { Metrics, Notices, dispositions, format, withUnit } from "./shared";
import styles from "./roman.module.css";

type Row = Record<string, unknown>;
const row = (value: unknown): Row =>
  value && typeof value === "object" && !Array.isArray(value) ? value as Row : {};
const rows = (value: unknown) => Array.isArray(value) ? value.map(row) : [];
const messages = (value: unknown): string[] => Array.isArray(value) ? value.filter(v => typeof v === "string") : [];
const label = (value: unknown) => typeof value === "string" ? value.replaceAll("_", " ") : "—";
const ppm = (value: unknown) => typeof value === "number" ? value * 1_000_000 : null;
const epoch = (value: unknown) => format(value, 7);

function estimate(value: unknown, error?: unknown, unit = "", digits = 5) {
  if (typeof value !== "number") return "—";
  return format(value, digits) + (typeof error === "number" ? ` ±\u00a0${format(error, digits)}` : "") + (unit ? `\u00a0${unit}` : "");
}

function unconstrained(signal: Row) {
  const vet = row(signal.vetting);
  return vet.weak_geometry === true || vet.status === "unresolved_variability" || vet.timescale_status === "unconstrained";
}

function Measurements({ title, columns, data }: {
  title: string;
  columns: Record<string, (entry: Row) => ReactNode>;
  data: Row[];
}) {
  if (!data.length) return null;
  return <div className={styles.tableWrap} tabIndex={0} role="region" aria-label={title}>
    <table>
      <caption>{title}</caption>
      <thead><tr>{Object.keys(columns).map(name => <th scope="col" key={name}>{name}</th>)}</tr></thead>
      <tbody>{data.map((entry, i) => <tr key={i}>
        {Object.entries(columns).map(([key, cell]) => <td key={key}>{cell(entry)}</td>)}
      </tr>)}</tbody>
    </table>
  </div>;
}

export function SignalSummary({ result }: { result: RomanResultDetail }) {
  const signal = row(result.signal);
  const dip = result.kind === "transit" || result.kind === "single_dip";
  const lens = result.kind === "short_lens" || result.kind === "microlensing";
  return <Metrics items={{
    "S/N": signal.kind ? format(result.snr, 1) : null,
    Band: signal.band ? label(signal.band) : null,
    "Usable points": `${result.usable} / ${result.total}`,
    [`Epoch (${result.time_system})`]: result.epoch != null ? estimate(result.epoch, signal.epoch_err_days, "", 7) : null,
    [result.event_count < 3 ? "Trial period" : "Period"]: result.period_days != null ?
      estimate(result.period_days, signal.period_err_days, "d", 7) : null,
    [dip ? "Duration" : "FWHM"]: result.duration_hours != null ? estimate(result.duration_hours, signal.duration_err_hours, "h", 3) : null,
    Depth: dip ? estimate(ppm(result.depth), ppm(signal.depth_err), "ppm", 1) : null,
    "Covered events": dip ? result.event_count : null,
    "Einstein time": lens ? unconstrained(signal) ? "Unconstrained" : estimate(signal.t_e_days, signal.t_e_err_days, "d") : null,
    Coverage: lens ? label(signal.stage) : null,
    "Model assessment": lens && row(signal.vetting).status ? label(row(signal.vetting).status) : null,
  }} />;
}

function Events({ data, system }: { data: Row[]; system: string }) {
  return <Measurements title={`Event measurements · ${system}`} data={data} columns={{
    Cycle: r => format(r.cycle), Center: r => epoch(r.epoch), Points: r => format(r.points),
    "Depth (ppm)": r => estimate(ppm(r.depth), ppm(r.depth_err), "", 1), "S/N": r => format(r.snr),
  }} />;
}

function EclipseLimits({ data, later = false }: { data?: Row; later?: boolean }) {
  if (!data) return null;
  const tests = [
    { ...row(data.secondary), name: "Secondary at phase 0.5" },
    { ...row(data.odd_even), name: "Even − odd at twice the period" },
  ] as Row[];
  const flags = tests.flatMap(test => [
    ...(typeof test.reason === "string" ? [test.reason] : []), ...messages(test.flags),
  ].map(text => String(test.name) + " · " + text));
  const parity = row(data.odd_even).sensitivity_90_fraction_primary;
  return <details>
    <summary>{later ? "Eclipse sensitivity on later data" : "Eclipse sensitivity"}</summary>
    <p>These limits assume the original timing and eclipse shape.</p>
    <Measurements title={later ? "Later eclipse limits" : "Discovery eclipse limits"} data={tests} columns={{
      Test: r => label(r.name), Events: r => format(r.event_count),
      "Depth or difference (ppm)": r => estimate(ppm(r.depth), ppm(r.depth_err), "", 1),
      "95% upper limit (ppm)": r => format(r.upper_95_ppm, 1),
      "90% power (ppm)": r => format(r.sensitivity_90_ppm, 1),
      Threshold: r => withUnit(r.threshold_sigma, "σ", 1),
    }} />
    <p>The upper limit applies to a secondary depth or absolute depth difference. The 90% power estimate is the size detectable in nine of ten trials under the fitted noise model.</p>
    {typeof parity === "number" && <p>At twice the period, the required difference is {format(parity * 100, 1)}% of the original fitted depth.</p>}
    <Notices messages={[...messages(data.flags), ...flags]} />
  </details>;
}

export function TransitDiagnostics({ result }: { result: RomanResultDetail }) {
  const signal = row(result.signal);
  const vet = row(signal.vetting);
  const physical = row(row(signal.fits).physical);
  const aliases = rows(signal.aliases);
  const events = rows(signal.events);
  const fitted = physical.status === "fitted";
  return <section className={styles.section}>
    <h2>Transit checks</h2>
    <Metrics items={{
      "Odd–even difference": withUnit(vet.odd_even_sigma, "σ"),
      "Strongest secondary S/N": format(vet.secondary_snr), "Red noise factor": format(vet.red_noise_factor),
      "S/N without strongest event": format(vet.snr_without_strongest), "In-transit points": format(vet.in_transit_points),
      "Unmeasured events": format(vet.events_unmeasured),
    }} />
    {fitted && <>
      <Metrics items={{
        "Radius ratio": estimate(physical.radius_ratio, physical.radius_ratio_err),
        "Impact parameter": format(physical.impact_parameter, 4),
        "a / R★": format(physical.scaled_axis, 3), Inclination: withUnit(physical.inclination_deg, "°"),
        "Conditional radius": physical.companion_radius_earth != null ? withUnit(physical.companion_radius_earth, "R⊕") : null,
      }} />
      <p>Radius depends on the assumed host, geometry and dilution.</p>
    </>}
    {!fitted && typeof physical.reason === "string" && <p>{physical.reason}</p>}
    {result.kind === "transit" && <p>A repeating dip can also come from a blended or eclipsing binary. Check how small a secondary eclipse these data could reveal.</p>}
    <EclipseLimits data={result.eclipse_limits} />
    {!!events.length && <details><summary>Individual events ({events.length})</summary>
      <Events data={events} system={result.time_system} />
    </details>}
    {!!aliases.length && <details><summary>Alternative periods ({aliases.length})</summary>
      <Measurements title={`Period aliases · ${result.time_system}`} data={aliases} columns={{
        "Period (d)": r => format(r.period_days, 7), Epoch: r => epoch(r.epoch),
        "Events covered": r => format(r.event_count), "Events supported": r => format(r.supported_events),
        "S/N": r => format(r.snr),
      }} />
    </details>}
  </section>;
}

function LensForecast({ test }: { test: Row }) {
  return <Metrics items={{
    "Held-out test": label(test.status), Model: label(test.model),
    "New points": format(test.new_points), "Scored points": format(test.points),
    "χ²": format(test.chi2, 2), "χ² per point": format(test.reduced_chi2, 2),
    "Δχ² vs baseline": format(test.delta_chi2_vs_baseline, 2),
    "Expected S/N": format(test.expected_snr, 2),
  }} />;
}

export function PreviousTests({ result, runId }: { result: RomanResultDetail; runId: string }) {
  const tests = rows(result.diagnostics.frozen_predictions);
  if (!tests.length) return null;
  return <section className={styles.section}>
    <h2>Predictions from the previous revision</h2>
    {tests.map((test, index) => <div key={index} className={styles.stack}>
      {test.prior_kind === "microlensing" || test.prior_kind === "short_lens" ? <LensForecast test={test} /> : <Metrics items={{
        "Held-out test": label(test.status), "Prior period": withUnit(test.period_days, "d", 7),
        "New points": format(test.new_points), "Covered events": format(test.event_count),
        "S/N": format(test.snr), "Depth": estimate(ppm(test.depth), ppm(test.depth_err), "ppm", 1),
        "Depth difference": withUnit(test.contrast_sigma, "σ"),
      }} />}
      {typeof test.reason === "string" && <p>{test.reason}</p>}
      <Notices messages={messages(test.flags)} />
      {typeof test.prior_result_id === "string" && /^[0-9a-f]{24}$/.test(test.prior_result_id) &&
        <Link className={styles.text} href={`/roman/${runId}/results/${test.prior_result_id}`}>View original signal</Link>}
    </div>)}
  </section>;
}

export function CalibrationDetails({ result }: { result: RomanResultDetail }) {
  const test = result.calibration;
  if (!test) return null;
  const ci = test.ci95;
  return <>
    {test.status === "measured" && <Metrics items={{
      "Observed score": format(test.observed_score, 3),
      Exceedances: `${format(test.exceedances)} / ${format(test.trials)}`,
      "Empirical p-value": format(test.p_value, 5),
      "95% interval": Array.isArray(ci) && ci.length === 2 ? ci.map(v => format(v, 5)).join(" – ") : null,
      "Resolution": format(test.resolution, 5), "Block length": withUnit(test.block_days, "d", 4),
    }} />}
    {typeof test.reason === "string" && <p>{test.reason}</p>}
    <Notices messages={[...messages(test.flags), ...messages(test.limitations)]} />
  </>;
}

export function PredictionDetails({ result }: { result: RomanResultDetail }) {
  const windows = rows(result.signal?.predictions);
  const follow = result.follow_up;
  const refinement = result.refinement;
  const updated = row(refinement?.signal);
  return <>
    <Measurements title={`Predicted windows · ${result.time_system}`} data={windows} columns={{
      Cycle: r => format(r.cycle), Start: r => epoch(r.start), Center: r => epoch(r.epoch),
      End: r => epoch(r.end), "Timing error (d)": r => r.timing_resolved ? epoch(r.epoch_err_days) : "Unresolved",
    }} />
    {follow && <>
      {result.kind !== "transit" ? <LensForecast test={follow} /> : <Metrics items={{
        "Held-out test": label(follow.status), "New points": format(follow.new_points),
        "Covered events": format(follow.event_count), "S/N": format(follow.snr),
        "Depth": estimate(ppm(follow.depth), ppm(follow.depth_err), "ppm", 1),
        "Depth difference": withUnit(follow.contrast_sigma, "σ"),
      }} />}
      {typeof follow.reason === "string" && <p>{follow.reason}</p>}
      <Notices messages={messages(follow.flags)} />
      <Events data={rows(follow.events)} system={result.time_system} />
      <EclipseLimits data={result.later_eclipse_limits} later />
    </>}
    {refinement && <>
      <h3>Joint transit fit</h3>
      <Metrics items={{
        Status: label(refinement.status),
        "Original points": format(refinement.discovery_points), "Later points": format(refinement.later_points),
        "Revised period": estimate(updated.period_days, updated.period_err_days, "d", 8),
        [`Revised epoch (${result.time_system})`]: estimate(updated.epoch, updated.epoch_err_days, "", 8),
      }} />
      <Notices messages={messages(refinement.flags)} />
      <Measurements title={`Revised windows · ${result.time_system}`} data={rows(updated.predictions)} columns={{
        Cycle: r => format(r.cycle), Start: r => epoch(r.start), Center: r => epoch(r.epoch), End: r => epoch(r.end),
        "Timing error (d)": r => r.timing_resolved ? epoch(r.epoch_err_days) : "Unresolved",
      }} />
    </>}
  </>;
}

function BinarySolution({ binary, clock }: { binary: Row; clock: string }) {
  const best = row(binary.best);
  if (best.q == null) return null;
  const check = row(binary.mass_ratio_check);
  const peak = row(check.largest_residual);
  const point = row(check.strongest_point);
  const local = check.status === "local_fit";
  const trials = Object.values(row(check.trials)).map(row);
  const solutions = [{ ...best, delta_chi2_from_best: 0 }, ...rows(binary.alternatives)];
  return <>
    <Metrics items={{
      [local ? "Local mass ratio q" : "Trial mass ratio q"]: format(best.q, 8),
      "Separation s": format(best.s, 5), "Trajectory angle": withUnit(best.alpha_rad, "rad", 4),
      "Binary reduced χ²": format(best.reduced_chi2, 3),
      "Binary Δχ²": format(best.delta_chi2, 1), "ΔBIC vs single lens": format(best.delta_bic, 1),
      "ΔBIC vs two sources": format(best.delta_bic_vs_two_source, 1),
      "ΔBIC vs parallax": format(best.delta_bic_vs_parallax, 1),
    }} />
    {check.status == null ? <p>Run a detailed fit to check the mass ratio.</p> :
      local ? <p>Other mass ratios may still fit. Check alternative geometries and motion.</p> :
        <Notices messages={messages(check.reasons)} />}
    <details>
      <summary>Binary solutions and residuals</summary>
      <Measurements title="Local fits" data={solutions} columns={{
        Geometry: r => label(r.configuration), "Mass ratio q": r => format(r.q, 8),
        "Separation s": r => format(r.s, 5), "Δχ² from best": r => format(r.delta_chi2_from_best, 2),
        Converged: r => r.converged === true ? "Yes" : r.converged === false ? "No" : "—",
        "At bound": r => r.at_bound === true ? "Yes" : r.at_bound === false ? "No" : "—",
      }} />
      {!!trials.length && <>
        <Measurements title="Change in mass ratio at fixed geometry" data={trials} columns={{
          "Trial q": r => format(r.q, 8), Status: r => label(r.status), "Δχ²": r => format(r.delta_chi2, 3),
        }} />
        <p>Only fluxes were refitted. A change of one χ² unit or less allows another mass ratio. Larger changes cannot establish a unique solution.</p>
      </>}
      {peak.score != null && <Measurements title={`Largest residual window · ${clock}`} data={[peak]} columns={{
        Band: r => label(r.band), Start: r => epoch(r.start), End: r => epoch(r.end),
        Points: r => format(r.points, 0), "Residual sum / √N": r => format(r.score, 2),
      }} />}
      {point.epoch != null && <>
        <Measurements title={`Most influential measurement · ${clock}`} data={[point]} columns={{
          Band: r => label(r.band), Epoch: r => epoch(r.epoch), "Point Δχ²": r => format(r.delta_chi2, 2),
          "Remaining ΔBIC vs single lens": r => format(r.remaining_delta_bic, 2),
        }} />
        <p>Removing this point keeps both models and their penalty fixed.</p>
      </>}
    </details>
  </>;
}

export function LensDiagnostics({ result }: { result: RomanResultDetail }) {
  const signal = row(result.signal);
  const single = row(signal.single_lens);
  const vet = row(signal.vetting);
  const geometry = row(vet.geometry_test);
  const trials = Object.values(row(geometry.factor_three_trials)).map(row);
  const binary = row(signal.binary_lens);
  const anomalies = rows(signal.anomalies);
  const original = row(result.diagnostics.original_signal);
  const targeted = row(result.diagnostics.targeted_fit);
  const comparisons = Object.entries(row(signal.alternatives)).map(([name, fit]) => ({ name, ...row(fit) }));
  return <>
    <Metrics items={{
      "Single lens": label(single.model),
      "Trial Einstein time": unconstrained(signal) ? withUnit(signal.t_e_days, "d", 5) : null,
      [unconstrained(signal) ? "Trial impact parameter u₀" : "Impact parameter u₀"]: format(signal.u0, 5),
      "Source radius ρ": format(signal.rho, 6), "Event Δχ²": format(signal.delta_chi2, 1),
      "Closest smooth model": vet.best_smooth_control ? label(vet.best_smooth_control) : null,
      "ΔBIC vs smooth model": vet.delta_bic_vs_smooth_control != null ? format(vet.delta_bic_vs_smooth_control, 2) : null,
      "Achromaticity": label(row(signal.achromaticity).status), "Binary lens": label(binary.status),
    }} />
    {!!trials.length && <details>
      <summary>Einstein time and baseline</summary>
      <Metrics items={{
        "Baseline points in peak window": format(geometry.local_baseline_points, 0),
        "Baseline points across gaps": format(geometry.separated_baseline_points, 0),
        "Short-event threshold": withUnit(vet.short_event_days, "d", 4),
      }} />
      <Measurements title="Trial crossing times at fixed peak epoch" data={trials} columns={{
        "Einstein time": r => withUnit(r.t_e_days, "d", 5),
        "Impact parameter u₀": r => format(r.u0, 6),
        "Δχ² after refitting flux": r => r.admissible === false ? "Outside bounds" : format(r.delta_chi2, 4),
      }} />
      <p>A Δχ² of one or less allows another crossing time. Larger values leave other possible solutions untested.</p>
    </details>}
    {typeof binary.reason === "string" && <p>{binary.reason}</p>}
    {typeof targeted.reason === "string" && <p>{targeted.reason}</p>}
    {original.kind != null && <details><summary>Original search fit</summary>
      <Metrics items={{
        "S/N": format(original.snr), "Peak epoch": epoch(original.epoch),
        "Einstein time": unconstrained(original) ? "Unconstrained" : withUnit(original.t_e_days, "d", 5), "Impact parameter u₀": format(original.u0, 5),
        "Event Δχ²": format(original.delta_chi2, 1),
      }} />
    </details>}
    <BinarySolution binary={binary} clock={result.time_system} />
    {!!anomalies.length && <Measurements title={`Residual features · ${result.time_system}`} data={anomalies} columns={{
      Epoch: r => epoch(r.epoch), Band: r => label(r.band), Sign: r => label(r.sign),
      "Duration (h)": r => format(r.duration_hours), Points: r => format(r.n_points), "S/N": r => format(r.snr),
    }} />}
    {!!comparisons.length && <details><summary>Competing models</summary>
      <Measurements title="Model comparison" data={comparisons} columns={{
        Model: r => label(r.name), Status: r => label(r.status), "χ²": r => format(r.chi2), BIC: r => format(r.bic),
      }} />
    </details>}
    <p>Timescale alone cannot establish a lens mass. Compare binary solutions with source variability and blending.</p>
  </>;
}

function CatalogLink({ record }: { record: Row }) {
  const name = typeof record.name === "string" ? record.name : "—";
  if (typeof record.object_url === "string" &&
    /^https:\/\/ogledb\.astrouw\.edu\.pl\/~ogle\/OCVS\/getobj\.php\?s=OGLE-[A-Z0-9-]+$/.test(record.object_url)) {
    return <a className={styles.text} target="_blank" rel="noreferrer" href={record.object_url}>{name}</a>;
  }
  return name;
}

export function Assessment({ result }: { result: RomanResultDetail }) {
  const a = result.assessment;
  if (!a) return null;
  return <section className={styles.assessment}>
    <h2>{dispositions[a.disposition]}</h2>
    <p>{a.reasons.join(" ")}</p>
    {a.next_steps.length > 0 && <details>
      <summary>Suggested checks</summary>
      <ul>{a.next_steps.map(s => <li key={s}>{s}</li>)}</ul>
    </details>}
  </section>;
}

export function FieldDetails({ result, runId }: { result: RomanResultDetail; runId: string }) {
  const field = result.field_vetting;
  if (!field) return null;
  const shared = row(field.shared_exposures);
  const timing = row(field.ephemerides);
  return <section className={styles.section}>
    <h2>Comparison stars</h2>
    <Metrics items={{
      "Shared exposures": label(shared.status),
      "Reference stars": format(shared.reference_stars),
      "Timing comparison": label(timing.status),
      "Nearby matches": timing.nearby_count != null ? format(timing.nearby_count) : null,
    }} />
    {typeof shared.reason === "string" && <p>{shared.reason}</p>}
    {typeof timing.reason === "string" && <p>{timing.reason}</p>}
    <Measurements title="Signals with coincident timing" data={rows(timing.matches)} columns={{
      Source: r => typeof r.result_id === "string" && /^[0-9a-f]{24}$/.test(r.result_id)
        ? <Link href={`/roman/${runId}/results/${r.result_id}`} className={styles.text}>{String(r.source_id)}</Link> : label(r.source_id),
      Relation: r => label(r.relation), "Offset (″)": r => format(r.separation_arcsec, 3),
      "Shared events": r => format(r.shared_events), "Shared exposures": r => format(r.shared_exposures),
    }} />
    {messages(field.limitations).length > 0 && <details><summary>Limitations</summary>
      <Notices messages={messages(field.limitations)} /></details>}
  </section>;
}

function PartialLocation({ location }: { location: Row }) {
  const change = row(location.variation);
  if (!change.status) return null;
  const diagnostics = row(change.diagnostics);
  const peak = row(diagnostics.without_peak_pixel);
  const trials = row(diagnostics.leave_one_pair_out);
  return <>
    <h3>Partial brightness change</h3>
    <Metrics items={{
      Location: label(change.status), "Source offset": estimate(change.offset_px, change.offset_error_px, "px", 3),
      "Difference S/N": format(change.snr), "Image pairs": format(change.pair_count), "Flagged cores": format(change.flagged_cores),
      "Pairs with usable peak pixel": diagnostics.unmasked_peak_pairs != null ? format(diagnostics.unmasked_peak_pairs) : null,
      "Offset without peak pixel": peak.offset_px != null ? withUnit(peak.offset_px, "px", 3) : null,
      "Pair omissions retaining classification": trials.tested != null ? format(trials.same_status) + " / " + format(trials.tested) : null,
      "Largest shift after omitting a pair": trials.max_shift_px != null ? withUnit(trials.max_shift_px, "px", 3) : null,
    }} />
    <p>The fit selects brighter and fainter exposures. This measures where the light changes. The baseline remains unknown.</p>
    {typeof change.reason === "string" && <p>{change.reason}</p>}
    <Notices messages={messages(change.warnings)} />
  </>;
}

export function CatalogDetails({ result }: { result: RomanResultDetail }) {
  const { catalogs, localization } = result;
  const host = row(catalogs?.host);
  const matches = rows(catalogs?.matches);
  const checks = rows(catalogs?.checks);
  const neighbors = rows(catalogs?.neighbors);
  return <>
    {catalogs && <>
      <Metrics items={{
        "Catalog result": label(catalogs.status), Coverage: label(catalogs.coverage),
        "Host association": label(host.status), "Nearby sources": neighbors.length,
        "Candidate host": typeof host.name === "string" ? host.name : null,
        "Host offset": host.separation_arcsec != null ? withUnit(host.separation_arcsec, "″", 4) : null,
        "Host RUWE": host.ruwe != null ? format(host.ruwe) : null,
      }} />
      <Notices messages={messages(catalogs.flags)} />
      <Measurements title="Potential counterparts" data={matches} columns={{
        Catalog: r => label(r.catalog), Object: r => <CatalogLink record={r} />,
        Classification: r => label(r.classification), "Offset (″)": r => format(r.separation_arcsec, 3),
        Relation: r => label(r.relation), "Period (d)": r => format(r.period_days, 6),
      }} />
      {!!neighbors.length && <details>
        <summary>Nearby sources ({neighbors.length})</summary>
        <Measurements title="Possible blends" data={neighbors} columns={{
          Catalog: r => label(r.catalog), Object: r => <CatalogLink record={r} />,
          "Offset (″)": r => format(r.separation_arcsec, 3), "F146 (mag)": r => format(r.f146_mag),
          "Max blended dip (ppm)": r => format(ppm(r.max_blend_depth), 1),
          "Can mimic dip": r => typeof r.could_mimic === "boolean" ? r.could_mimic ? "Yes" : "No" : "—",
        }} />
      </details>}
      {!!checks.length && <details>
        <summary>Catalog coverage</summary>
        <Measurements title="Queries" data={checks} columns={{
          Catalog: r => label(r.catalog), Status: r => label(r.status), Rows: r => format(r.rows),
          Retrieved: r => typeof r.retrieved_at === "string" ? r.retrieved_at : "—",
        }} />
      </details>}
      <p>A missing match cannot establish novelty. Check the literature and current alerts before reporting.</p>
    </>}
    {localization && <>
      <Metrics items={{
        Localization: label(localization.status), "Source offset": estimate(localization.offset_px, localization.offset_error_px, "px", 3),
        "Difference S/N": format(localization.snr), "In event": format(localization.in_count), "Out of event": format(localization.out_count),
      }} />
      {typeof localization.reason === "string" && <p>{localization.reason}</p>}
      <Notices messages={messages(localization.warnings)} />
      <PartialLocation location={localization} />
    </>}
  </>;
}

export function ImageComparison({ result }: { result: RomanResultDetail }) {
  const a = result.paired_photometry;
  if (!a) return null;
  const metrics = row(a.metrics);
  const shape = row(metrics.lens_shape);
  const catalogChange = row(shape.catalog);
  const imageChange = row(shape.image);
  const local = row(a.fixed_localization);
  const image = result.can_check_images;
  const destination = image ? [a.image_run, a.image_result] : [a.catalog_run, a.catalog_result];
  return <>
    <Metrics items={{
      Result: label(a.status), "Matched samples": `${format(a.paired_count)} / ${format(a.shared_count)}`,
      "In event": format(a.in_count), "Baseline points": format(a.baseline_count),
      "Correlation": format(metrics.pearson_r, 4), "RMS difference": withUnit(ppm(metrics.normalized_rms_difference), "ppm", 1),
      "Catalog excursion": a.catalog_depth != null ? estimate(ppm(a.catalog_depth), ppm(metrics.catalog_depth_error), "ppm", 1) : null,
      "Image excursion": a.image_depth != null ? estimate(ppm(a.image_depth), ppm(metrics.image_depth_error), "ppm", 1) : null,
      "Fixed-window location": local.status ? label(local.status) : null,
      "Ramp quality": label(a.ramp_policy),
    }} />
    {typeof shape.max_unblended_fractional_change === "number" && <>
      <Metrics items={{
        "Unblended limit": withUnit(ppm(shape.max_unblended_fractional_change), "ppm", 1),
        "Catalog change": estimate(ppm(catalogChange.fractional_change), ppm(catalogChange.error), "ppm", 1),
        "Image change": estimate(ppm(imageChange.fractional_change), ppm(imageChange.error), "ppm", 1),
      }} />
      <p>These changes span the sampled part of the original lens model. A constant positive blend can only reduce the predicted change.</p>
    </>}
    {typeof a.reason === "string" && <p>{a.reason}</p>}
    {typeof local.reason === "string" && <p>{local.reason}</p>}
    <PartialLocation location={local} />
    <p>Both measurements use the same exposures. Independent confirmation requires new data.</p>
    <Notices messages={messages(a.flags)} />
    {typeof destination[0] === "string" && /^[a-f0-9-]{36}$/.test(destination[0]) && typeof destination[1] === "string" &&
      /^[a-f0-9]{24}$/.test(destination[1]) && <Link className={styles.text}
        href={`/roman/${destination[0]}/results/${destination[1]}`}>{image ? "View image measurements" : "View catalog signal"}</Link>}
  </>;
}

export function HistoricalDetails({ result }: { result: RomanResultDetail }) {
  const h = result.historical;
  if (!h) return null;
  const peaks = rows(h.peaks);
  const aliases = rows(h.aliases);
  return <>
    <Metrics items={{
      Result: label(h.status), Association: label(h.association),
      "VIRAC2 ID": typeof h.source_id === "string" ? h.source_id : null,
      "Offset": h.separation_arcsec != null ? withUnit(h.separation_arcsec, "″", 4) : null,
      "Usable samples": h.samples != null ? format(h.samples) : null,
      "Night groups": h.groups != null ? format(h.groups) : null,
      "Time span": h.span_days != null ? withUnit(h.span_days, "d", 1) : null,
      "Trial period": h.period_hours != null ? withUnit(h.period_hours, "h", 6) : null,
      "Formal false alarm probability": h.grouped_fap != null ? format(h.grouped_fap, 6) : null,
    }} />
    <Measurements title="Published period matches" data={rows(h.known_period_matches)} columns={{
      Object: r => <CatalogLink record={r} />, Type: r => label(r.classification),
      "Offset (″)": r => format(r.separation_arcsec, 4), "Published period (d)": r => format(r.catalog_period_days, 7),
      Relation: r => label(r.relation), "Difference (s)": r => format(r.delta_seconds, 3),
    }} />
    <Notices messages={messages(h.flags)} />
    {!!peaks.length && <details>
      <summary>Period search and aliases</summary>
      <Measurements title="Historical periodogram" data={peaks} columns={{
        "Period (h)": r => format(r.period_hours, 6), "Cycles per day": r => format(r.frequency_per_day, 6),
        Power: r => format(r.power, 4), "Window power": r => format(r.window_power, 4),
      }} />
      <Measurements title="Possible aliases and harmonics" data={aliases} columns={{
        Relation: r => label(r.kind), "Period (h)": r => format(r.period_hours, 6), Power: r => format(r.power, 4),
      }} />
      <p>The formal probability assumes independent noise within this period search. Crowding and daily sampling can produce misleading peaks.</p>
    </details>}
  </>;
}

const timingModels: Record<RomanOgleMethod, string> = {
  catalog: "Catalog", linear: "Linear", quadratic: "Quadratic", recent_linear: "Recent linear",
};

export function OgleDetails({ comparison: data }: { comparison: RomanOgleComparison }) {
  const compared = data.status === "compared";
  const selected = data.models?.find(m => m.method === data.selected_model);
  const validUrl = data.name && /^OGLE-BLG-ECL-[0-9]{6}$/.test(data.name) &&
    data.url === `https://www.astrouw.edu.pl/ogle/ogle4/OCVS/blg/ecl/phot_ogle4/I/${data.name}.dat`;
  const heldOutYears = data.backtests ?? [];
  const models = data.models ?? [];
  return <>
    <Metrics items={{
      "Catalog binary": data.name,
      Separation: data.separation_arcsec != null ? withUnit(data.separation_arcsec, "″", 4) : null,
      "Catalog period": data.period_days != null ? withUnit(data.period_days, "d", 8) : null,
      "OGLE-IV samples": data.used != null ? `${data.used}${data.rows != null ? ` / ${data.rows}` : ""}` : null,
      "Roman filter": data.band,
      "Roman points": data.observations, Visits: data.visits,
      "Timing model": compared && data.selected_model ? timingModels[data.selected_model] : null,
      "Eclipse offset": selected ? withUnit(selected.offset_minutes, "min", 2) : null,
      "Pearson r": selected ? format(selected.pearson, 4) : null,
      "Held-out visit RMS": selected ? withUnit(ppm(selected.omitted_visit_rms_fraction), "ppm", 1) : null,
    }} />
    {compared ? <p>OGLE-IV measurements alone predict eclipse phase at the Roman epochs. Roman flux sets the scale and offset. A similar light curve can arise from a blend.</p>
      : <p>{data.reason || "Insufficient measurements for a phase comparison."}</p>}
    {compared && !!models.length && <details>
      <summary>Timing models and visit checks</summary>
      <Measurements title="Optical forecasts at Roman epochs" data={models} columns={{
        Model: r => timingModels[r.method as RomanOgleMethod], "Shift (cycles)": r => format(r.phase_shift, 5),
        "Offset (min)": r => format(r.offset_minutes, 2),
        "Median forecast error (min)": r => format(r.median_backtest_error_minutes, 2),
        "Pearson r": r => format(r.pearson, 4),
        "Template RMS (ppm)": r => format(ppm(r.template_rms_fraction), 1),
        "Held-out visit RMS (ppm)": r => format(ppm(r.omitted_visit_rms_fraction), 1),
      }} />
      <p>Compare the scatter on visits omitted from each fit with the same test on simple Roman flux trends.</p>
      <Metrics items={{
        "Constant RMS": withUnit(ppm(data.constant_omitted_rms_fraction), "ppm", 1),
        "Linear RMS": withUnit(ppm(data.linear_omitted_rms_fraction), "ppm", 1),
        "Quadratic RMS": withUnit(ppm(data.quadratic_omitted_rms_fraction), "ppm", 1),
      }} />
    </details>}
    {!!data.seasons?.length && <details>
      <summary>OGLE-IV seasons and forecast errors</summary>
      <Measurements title="Primary eclipses by season" data={data.seasons} columns={{
        Year: r => format(r.year), "Median HJD": r => epoch(r.median_hjd), Points: r => format(r.n),
        Phase: r => format(r.primary_phase, 5), "Offset (min)": r => format(r.offset_minutes, 2),
      }} />
      <Measurements title="Absolute forecast errors on held-out seasons (min)" data={heldOutYears} columns={{
        Year: r => format(r.year), "Trained through": r => format(r.last_training_year),
        ...Object.fromEntries(models.map(({ method }) => [
          timingModels[method], (r: Row) => format(row(r.absolute_error_minutes)[method], 2),
        ])),
      }} />
    </details>}
    {(validUrl || data.epoch_hjd != null || data.citations?.length || data.limitations?.length) ? <details>
      <summary>Sources and limitations</summary>
      {data.epoch_hjd != null && <p>Catalog primary eclipse · HJD {epoch(data.epoch_hjd)}</p>}
      {validUrl && data.url && <a href={data.url} className={styles.text} target="_blank" rel="noreferrer">OGLE-IV I-band data</a>}
      {data.sha256 && <p>SHA-256 · <code>{data.sha256}</code></p>}
      {data.limitations?.map(note => <p key={note}>{note}</p>)}
      {data.citations?.map(citation => <p key={citation}>{citation}</p>)}
    </details> : null}
  </>;
}

export function SearchDiagnostics({ result }: { result: RomanResultDetail }) {
  const notes = [result.diagnostics, ...Object.values(result.diagnostics).map(row)].flatMap(item =>
    messages([item.reason, item.error, item.stopped]));
  const unique = notes.filter(note => !result.flags.includes(note));
  if (!unique.length && result.flags.length) return null;
  return <section className={styles.section}>
    <h2>{result.kind === "failed" ? "Search error" : "Search coverage"}</h2>
    {unique.length ? <Notices messages={unique} /> : <p>No candidate passed the search criteria for this source.</p>}
  </section>;
}
