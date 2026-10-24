"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowLeft, Download, Pause, Play } from "lucide-react";
import { rubinActive, rubinApi, type RubinCase, type RubinJob, type RubinRate, type RubinStatus } from "@/lib/rubin";
import styles from "./discovery.module.css";
import rubinStyles from "./rubin.module.css";

const errorText = (error: unknown) => error instanceof Error ? error.message : "Rubin request failed.";
const variantName = (name: string) => name === "band_linear" ? "Robust trend per filter" : "Median per filter";
const metricNames: Record<string, string> = {
  injection_recovery_all: "Injected signals · all attempts", injection_recovery_covered: "Injected signals · sufficient coverage",
  confirmed_recovery_all: "Confirmed planets · all attempts", confirmed_recovery_covered: "Confirmed planets · sufficient coverage",
  confirmed_period_only: "Confirmed planets · period-only matches", known_false_positive_survival: "Known false positives passing screening",
  unlabelled_review_workload: "Unlabelled stars needing review", gaussian_null_false_alarm: "Gaussian noise controls passing screening",
  inverted_control_pass_rate: "Inverted-curve controls passing", night_flip_control_pass_rate: "Night sign-flip controls passing",
  candidate_recovery_exploratory: "Published candidates · exploratory recovery",
};

export function RubinWorkspace() {
  const [status, setStatus] = useState<RubinStatus | null>(null);
  const [jobs, setJobs] = useState<RubinJob[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [job, setJob] = useState<RubinJob | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [targets, setTargets] = useState("");
  const [configuration, setConfiguration] = useState<Record<string, unknown> | null>(null);
  const generation = useRef(0);
  const load = useCallback(async () => {
    const request = ++generation.current;
    try {
      const [access, list, detail] = await Promise.all([rubinApi<RubinStatus>("status"), rubinApi<{ items: RubinJob[] }>("jobs"), selected ? rubinApi<RubinJob>(`jobs/${selected}`) : Promise.resolve(null)]);
      if (request !== generation.current) return;
      setStatus(access); setJobs(list.items); setJob(detail); setError("");
    } catch (cause) { if (request === generation.current) setError(errorText(cause)); }
  }, [selected]);
  useEffect(() => {
    let stopped = false, pending = false;
    const requestGeneration = generation;
    const poll = async () => { if (pending || stopped) return; pending = true; await load(); pending = false; };
    const first = window.setTimeout(() => void poll(), 0);
    const interval = window.setInterval(() => { if (!document.hidden) void poll(); }, 5000);
    return () => { stopped = true; requestGeneration.current++; window.clearTimeout(first); window.clearInterval(interval); };
  }, [load]);
  const create = async (config: Record<string, unknown>) => {
    setBusy(true); setError("");
    try { const next = await rubinApi<RubinJob>("jobs", "POST", config); setSelected(next.id); setJob(next); }
    catch (cause) { setError(errorText(cause)); } finally { setBusy(false); }
  };
  const action = async (action: string) => {
    if (!selected) return;
    setBusy(true); setError("");
    try { setJob(await rubinApi<RubinJob>(`jobs/${selected}`, "POST", { action })); }
    catch (cause) { setError(errorText(cause)); } finally { setBusy(false); }
  };
  const deleteExperiment = async () => {
    if (!selected || !window.confirm("Delete this experiment and its saved evidence? Download anything you need first. The reusable query cache and held-out history will remain.")) return;
    setBusy(true);
    try { await rubinApi(`jobs/${selected}`, "DELETE"); setSelected(null); setJob(null); }
    catch (cause) { setError(errorText(cause)); } finally { setBusy(false); }
  };
  const importConfig = async (file?: File) => {
    if (!file) return;
    try {
      if (file.size > 128_000) throw new Error("Choose a configuration under 128 KB. Larger rosters can run locally.");
      const parsed = JSON.parse(await file.text());
      if (!parsed || typeof parsed !== "object" || !Array.isArray(parsed.targets) || !parsed.targets.length) throw new Error("Choose an experiment configuration with a target roster.");
      if (parsed.targets.length > 50) throw new Error("Server experiments accept up to 50 roster entries. Run larger cohorts locally.");
      setConfiguration({ ...parsed, mode: "benchmark" }); setError("");
    } catch (cause) { setError(errorText(cause)); }
  };
  return <div className={rubinStyles.workspace}>
    <div className={styles.resultsHeading}><h2>Rubin</h2><span>Private photometry & recovery experiments</span></div>
    <p className={styles.caption}>Search sparse, multiband light curves and measure what the method recovers. A screened signal still needs source checks and follow-up.</p>
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Refresh status</button></p>}
    {selected ? <>
      <div className={styles.toolbar}><button className="text-button" onClick={() => { setSelected(null); setJob(null); }}><ArrowLeft size={14} /> All experiments</button><a className="secondary-button" href={`/api/rubin/jobs/${selected}/export`}><Download size={14} /> Download evidence</a></div>
      {!job || job.id !== selected ? <p className={styles.empty}>Loading experiment…</p> : <>
        <div className={styles.activity} aria-live="polite"><div><strong>{job.message}</strong><p>{job.mode === "demo" ? "Synthetic software check" : job.mode === "smoke" ? "Authenticated data check" : `${job.split} experiment`}</p>
          {job.progress?.host && <p>{job.progress.host}</p>}
          {job.progress?.total != null && <div className={styles.progress}><progress aria-label="Completed benchmark cases" max={Math.max(1, job.progress.total)} value={job.progress.completed ?? 0} /><span>{job.progress.completed ?? 0} / {job.progress.total} cases</span></div>}
          {job.state === "running" && job.progress?.total_trials != null && <p>{(100 * (job.progress.completed_trials ?? 0) / job.progress.total_trials).toFixed(0)}% of this period search</p>}
        </div><div className={rubinStyles.actions}>
          {["queued", "running", "waiting"].includes(job.state) && <button className="secondary-button" disabled={busy} onClick={() => void action("pause")}><Pause size={14} /> Pause</button>}
          {["paused", "failed", "cancelled"].includes(job.state) && <button className="secondary-button" disabled={busy} onClick={() => void action(job.state === "failed" ? "retry" : "resume")}><Play size={14} /> Resume</button>}
          {job.state === "complete" && job.report?.status === "complete_with_failures" && <button className="secondary-button" disabled={busy} onClick={() => void action("retry")}>Retry failed cases</button>}
          {rubinActive(job) && <button className="text-button" disabled={busy} onClick={() => void action("cancel")}>Stop</button>}
        </div></div>
        {job.report && <Report job={job} />}
        {job.state === "complete" && ["benchmark", "demo"].includes(job.mode) && <div className={rubinStyles.actions}>
          {!job.freeze && <button className="secondary-button" disabled={busy || job.split === "sealed" || job.report?.empty_split} onClick={() => void action("freeze")}>Freeze this policy</button>}
          {job.freeze && job.config && <><span className={styles.caption}>Policy frozen</span><button className="secondary-button" disabled={busy || (!status?.authenticated_access && job.mode !== "demo")} onClick={() => void create({ ...job.config, split: "tuning", frozen_plan_sha256: job.freeze!.sha256 })}>Run tuning hosts</button><button className="secondary-button" disabled={busy || (!status?.authenticated_access && job.mode !== "demo")} onClick={() => void create({ ...job.config, split: "sealed", frozen_plan_sha256: job.freeze!.sha256 })}>Run sealed test</button></>}
        </div>}
        <p className={styles.caption}>Closing this page leaves the experiment running. Server work pauses while observation reductions are active.</p>
        {!rubinActive(job) && <button className="text-button" disabled={busy} onClick={() => void deleteExperiment()}>Delete experiment</button>}
      </>}
    </> : <>
      <div className={rubinStyles.setup}>
        <div><h3>{status?.authenticated_access ? "Rubin access configured" : "Ready for your Rubin access"}</h3><p className={styles.caption}>{status?.authenticated_access ? "Start with the official example to check authentication, schema, timing and photometry." : "Run the synthetic check now. Real-data experiments unlock when your RSP token is configured for your account, or run the same pipeline locally."}</p>
          <div className={rubinStyles.actions}><button className="secondary-button" disabled={busy || !status?.ready} onClick={() => void create({ mode: "demo", injections_per_host: 2 })}>Run synthetic check</button><button className="primary-button" disabled={busy || !status?.ready || !status.authenticated_access} onClick={() => void create({ mode: "smoke" })}>Check Rubin access</button></div>
        </div>
        <details className={styles.methods}><summary>Search or benchmark your roster</summary>
          <form className={rubinStyles.form} onSubmit={event => { event.preventDefault(); const ids = [...new Set(targets.split(/[\s,]+/).filter(Boolean))]; if (!ids.length || ids.some(id => !/^[0-9]{1,19}$/.test(id))) { setError("Enter decimal Rubin object IDs separated by spaces or commas."); return; } void create({ mode: "search", targets: ids.map(id => ({ object_id: id, host: `Rubin ${id}` })) }); }}>
            <label>Rubin object IDs<input value={targets} onChange={event => setTargets(event.target.value)} placeholder="743582465276261182" /></label>
            <button className="secondary-button" disabled={busy || !status?.authenticated_access || !targets.trim()}>Search these objects</button>
          </form>
          <label className={rubinStyles.file}>Benchmark roster and settings<input type="file" accept=".json,application/json" onChange={event => void importConfig(event.target.files?.[0])} /></label>
          {configuration && <p className={styles.caption}>{(configuration.targets as unknown[]).length} roster entries loaded. Periods and labels are used for scoring after the blind search.</p>}
          <button className="secondary-button" disabled={busy || !status?.authenticated_access || !configuration} onClick={() => configuration && void create(configuration)}>Start roster benchmark</button>
          <p className={styles.caption}>Prepare the roster with the local Rubin command. The server accepts 50 entries per experiment; larger tests can run locally. Tokens are never uploaded through this form.</p>
        </details>
      </div>
      <h3>Experiments</h3>
      {!jobs.length ? <p className={styles.empty}>{status ? "No experiments yet." : "Loading private workspace…"}</p> : jobs.map(item => <button className={rubinStyles.job} key={item.id} onClick={() => { setSelected(item.id); setJob(null); }}><span><strong>{item.mode === "demo" ? "Synthetic software check" : item.mode === "smoke" ? "Rubin access check" : `${item.mode === "benchmark" ? "Benchmark" : "Search"} · ${item.split}`}</strong><small>{new Date(item.created_at).toLocaleString()}</small></span><span>{item.message}</span><span className={styles.status}>{item.state}</span></button>)}
      <details className={styles.methods}><summary>What this measures</summary><p>Injection recovery uses measured timestamps and uncertainties, adds a transit before detrending, and keeps all injections from one star in the same development, tuning or sealed split. Failed retrievals remain in the attempted-recovery denominator. Coverage-qualified recovery is shown separately.</p><p>Unlabelled stars measure review workload. Noise controls measure behaviour under their stated assumptions. Neither establishes how many Rubin candidates are real planets.</p><p>Known references need trustworthy coordinates, periods, epochs and time systems. Missing epochs are reported as period-only matches. The official access-check star is an RR Lyrae variable, not an exoplanet.</p><a href="https://dp2.lsst.io/tutorials/api/api-102-1.html" target="_blank" rel="noreferrer">Rubin API documentation ↗</a><p className={styles.caption}>Local setup and benchmark instructions: <code>docs/rubin-discovery.md</code></p></details>
    </>}
  </div>;
}

function Rate({ rate }: { rate: RubinRate }) {
  return <>{rate.denominator ? `${rate.numerator} / ${rate.denominator} (${(100 * (rate.fraction ?? 0)).toFixed(1)}%)` : "No evaluated cases"}<small>{rate.hosts} independent host{rate.hosts === 1 ? "" : "s"}{rate.ci95 && ` · 95% host bootstrap ${(rate.ci95[0] * 100).toFixed(1)}–${(rate.ci95[1] * 100).toFixed(1)}%`}</small>{rate.hosts < 20 && <small>Small cohort; population accuracy is unresolved.</small>}{rate.boundary_note && <small>{rate.boundary_note}</small>}</>;
}

function Report({ job }: { job: RubinJob }) {
  const report = job.report!;
  const [view, setView] = useState<"benchmark" | "candidates">(["search", "smoke"].includes(job.mode) ? "candidates" : "benchmark");
  const [variant, setVariant] = useState("band_median");
  const [inspect, setInspect] = useState<string | null>(null);
  const variants = Object.keys(report.variants);
  const selectedVariant = variants.includes(variant) ? variant : variants[0];
  const summary = report.variants[selectedVariant];
  const rows = report.cases.filter(row => row.variant === selectedVariant && row.case.startsWith("reference"));
  const selected = rows.find(row => row.key === inspect);
  return <>
    {report.synthetic && <p className={styles.note}><strong>Synthetic software check.</strong> These numbers do not measure Rubin accuracy.</p>}
    {report.empty_split && <p className={styles.note}>This roster has no hosts in the selected split. Expand the roster before evaluating accuracy.</p>}
    <div className={styles.toolbar}><div className={styles.tabs}><button aria-pressed={view === "benchmark"} onClick={() => setView("benchmark")}>Benchmark</button><button aria-pressed={view === "candidates"} onClick={() => setView("candidates")}>Candidate evidence</button></div><select aria-label="Baseline method" className={rubinStyles.select} value={selectedVariant} onChange={event => { setVariant(event.target.value); setInspect(null); }}>{variants.map(name => <option key={name} value={name}>{variantName(name)}</option>)}</select></div>
    <p className={styles.caption}>{report.selected_hosts} selected hosts · {summary?.cases ?? 0} cases · {summary?.failed_cases ?? 0} failed cases · {summary?.coverage_unknown ?? 0} with unknown reference coverage</p>
    {view === "benchmark" ? <>
      <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Measure</th>{variants.map(name => <th key={name}>{variantName(name)}</th>)}</tr></thead><tbody>{Object.keys(metricNames).map(key => <tr key={key}><td>{metricNames[key]}</td>{variants.map(name => <td key={name}>{report.variants[name].metrics[key] ? <Rate rate={report.variants[name].metrics[key]} /> : "—"}</td>)}</tr>)}</tbody></table></div>
      <details className={styles.methods}><summary>Threshold sensitivity</summary><p>These descriptive curves are not permission to retune on sealed hosts. Choose the policy on development/tuning hosts and freeze it before the final test.</p><div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Formal S/N</th><th>Injection recovery</th><th>Gaussian-control false alarms</th></tr></thead><tbody>{summary?.threshold_curve.map(row => <tr key={row.snr_threshold}><td>{row.snr_threshold}</td><td><Rate rate={row.injection_recovery} /></td><td><Rate rate={row.gaussian_false_alarm} /></td></tr>)}</tbody></table></div></details>
    </> : <>
      <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Object</th><th>Strongest period</th><th>Formal S/N</th><th>Screening</th><th /></tr></thead><tbody>{rows.map(row => { const candidate = row.candidates?.[0]; return <tr key={row.key}><td>{row.truth.host ?? row.host}<small>{row.host}</small></td><td>{candidate ? `${candidate.period.toFixed(5)} d` : "—"}</td><td>{candidate?.snr.toFixed(1) ?? "—"}</td><td>{row.state === "failed" ? row.error : candidate?.passes_screen ? "Needs review" : "Below screening requirements"}</td><td><button className="text-button" onClick={() => setInspect(row.key)}>Inspect</button></td></tr>; })}</tbody></table></div>
      {selected && <CandidateEvidence record={selected} job={job.id} />}
    </>}
    {!!report.cases.filter(row => row.state === "failed").length && <details className={styles.methods}><summary>Failed cases</summary>{report.cases.filter(row => row.state === "failed").map(row => <p key={row.key}>{row.host} · {row.case} · {variantName(row.variant)}: {row.error}</p>)}</details>}
    <details className={styles.methods}><summary>Limits & reproducibility</summary>{report.limitations.map(text => <p key={text}>{text}</p>)}<p>Plan SHA-256 <code className={rubinStyles.hash}>{report.plan_sha256}</code></p><p>Download evidence includes the roster, configuration, source hashes, software versions, measured curves, candidate diagnostics and per-case scoring.</p></details>
  </>;
}

function CandidateEvidence({ record, job }: { record: RubinCase; job: string }) {
  const [rank, setRank] = useState(1);
  const candidate = record.candidates?.find(item => item.rank === rank) ?? record.candidates?.[0];
  return <article className={styles.result}><h3>{record.truth.host ?? record.host}</h3>
    {record.figure && <figure className={styles.figure}>
      {/* Authenticated scientific image; bypass the public image optimizer. */}
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={`/api/rubin/jobs/${job}/figures/${record.figure}`} alt="Measured multiband light curve, strongest folded signal and BLS periodogram" loading="lazy" />
      <figcaption className={styles.caption}><a href={`/api/rubin/jobs/${job}/figures/${record.figure}`} target="_blank" rel="noreferrer">Open full-size plot ↗</a> · Periodogram overview retains the strongest sample in each frequency bin.</figcaption>
    </figure>}
    {!!record.candidates?.length && <div className={styles.tabs}>{record.candidates.map(item => <button key={item.rank} aria-pressed={item.rank === candidate?.rank} onClick={() => setRank(item.rank)}>Peak {item.rank}</button>)}</div>}
    {candidate && <><p className={styles.finding}>{candidate.period.toFixed(6)} days · {(candidate.depth_ppm / 10000).toFixed(3)}% dimming · {candidate.duration_hours.toFixed(2)} hours</p><p className={styles.caption}>{candidate.evidence.coverage.in_transit_points} in-transit measurements across {candidate.evidence.coverage.events} events. {Math.round(candidate.evidence.single_event_weight_fraction * 100)}% of formal weight comes from the strongest event.</p>
      {candidate.evidence.concerns.map(reason => <p className={styles.note} key={reason}>{reason}</p>)}
      <p className={styles.caption}>Odd/even difference: {candidate.evidence.odd_even_sigma == null ? "not measurable" : `${candidate.evidence.odd_even_sigma.toFixed(1)}σ`}. Secondary-eclipse S/N: {candidate.evidence.secondary?.snr.toFixed(1) ?? "not measurable"}. These diagnostics have no calibrated Rubin rejection thresholds yet.</p>
      {candidate.leo && <p className={styles.caption}>LEO diagnostics: {candidate.leo.reason}</p>}
      {candidate.shape_fit && <p className={styles.caption}>Transit-shape fit: {candidate.shape_fit.reason}{candidate.shape_fit.parameters && ` Fitted period ${candidate.shape_fit.parameters.period.toFixed(6)} days; duration ${candidate.shape_fit.parameters.duration_hours.toFixed(2)} hours.`} {candidate.shape_fit.assumptions}</p>}
      <p className={styles.note}>Source attribution and planet validation are still pending. The plotted fold shows the strongest peak; other peaks can be aliases.</p></>}
  </article>;
}
