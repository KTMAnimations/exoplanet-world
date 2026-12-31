import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { ArrowLeft, ArrowRight, LoaderCircle, Search, TriangleAlert } from "lucide-react";
import { replaceInPlace } from "@/lib/in-place-navigation";
import { filters, pageSize, querySuffix, romanPost, runActions, type RomanFilter, type RomanQuery } from "@/lib/roman-client";
import type { RomanCoverage, RomanExposureChecks, RomanMetric, RomanRun, RomanRunDetail } from "@/lib/roman-types";
import {
  ArchiveInventory, ExportButton, Loading, Metrics, Notices, Problem, Warnings, dataKinds, decisions, dispositions, format, kinds,
  useRomanRead, utc, withUnit,
} from "./shared";
import { Back } from "./access";
import styles from "./roman.module.css";

const states: Record<RomanRun["state"], string> = {
  queued: "Queued", running: "Running", failed: "Failed", complete: "Complete",
  paused: "Paused", cancelled: "Cancelled", waiting: "Waiting for data",
};
const actions = {
  resume: "Resume", pause: "Pause", cancel: "Cancel search", refresh: "Check for new data", stop_watch: "Stop hourly checks",
};
const recoveryLabels: Record<string, string> = {
  trial_completion: "Completed trials", supported_lens_recovery: "Recovered lenses with model support",
  transit_recovery: "Transits recovered", lens_recovery: "Lens events recovered",
  anomaly_recovery: "Anomalies recovered", control_alerts: "Alerts on controls",
  covered_transit_recovery: "Covered transits recovered", covered_lens_recovery: "Covered lens events recovered",
  covered_anomaly_recovery: "Covered anomalies recovered", transit_aliases: "Transit aliases",
  transit_alerts_on_lenses: "Lens events triggering transit alerts", lens_alerts_on_transits: "Transits triggering lens alerts",
  single_event_matches: "Single-event matches", two_or_fewer_event_matches: "Matches with at most two events",
  period_only_matches: "Period-only matches", single_lens_anomaly_alerts: "Anomaly alerts on single lenses",
  impostor_alerts: "Alerts on impostors", impostor_alerts_without_flags: "Unflagged alerts on impostors",
  curves_to_review: "Light curves flagged for review",
};

export function pollRun(run: RomanRun) {
  if (run.state === "running" || run.state === "queued") return 3500;
  if (run.watch && (run.state === "waiting" || run.state === "complete")) return 30_000;
  return 0;
}

export function RunState({ run }: { run: Pick<RomanRun, "state" | "revision" | "progress"> }) {
  return <span className={styles.state} data-state={run.state}>
    {run.state === "waiting" && run.revision > 0 ? "Awaiting new data" : states[run.state]}{run.state === "running" && ` · ${format(run.progress, 0)}%`}
  </span>;
}

function Controls({ run, onChange }: { run: RomanRun; onChange: (updated: RomanRun) => void }) {
  const [pending, setPending] = useState<string>();
  const [error, setError] = useState<unknown>();
  const available = runActions(run);
  async function act(action: keyof typeof actions) {
    if (pending) return;
    if (action === "cancel" && !window.confirm("Cancel this search? Saved results will remain available.")) return;
    setPending(action);
    setError(undefined);
    try {
      onChange(await romanPost<RomanRun>(`/${run.id}`, { action }));
    } catch (error) {
      setError(error);
    } finally {
      setPending(undefined);
    }
  }
  if (!available.length) return null;
  const buttons = <div className={styles.actions}>
    {available.map(key => <button type="button" key={key} disabled={!!pending}
      className={key === "cancel" ? styles.cancel : "secondary-button"} onClick={() => act(key)}>
      {pending === key && <LoaderCircle className="spin" size={15} aria-hidden />}{actions[key]}
    </button>)}
  </div>;
  return <>
    {available.length > 1 && !available.includes("resume") ? <details className={styles.parameters}>
      <summary>Search controls</summary>
      {buttons}
    </details> : buttons}
    <Problem error={error} />
  </>;
}

function RunSummary({ run, query, onChange }: { run: RomanRunDetail; query: RomanQuery; onChange: (updated: RomanRun) => void }) {
  const { counts, config } = run;
  const unreviewed = Math.max(0, counts.signals - counts.reviewed);
  const unreviewedLink = `/roman/${run.id}${querySuffix({ filter: "unreviewed", revision: query.revision, q: "", offset: 0 })}`;
  const latest = run.revision === run.latest_revision;
  const revisionHref = (revision?: number) => `/roman/${run.id}${querySuffix({ ...query, offset: 0, revision })}`;
  const archive = run.mode === "archive" || run.mode === "commissioning";
  const method = { both: "Transits and microlensing", transit: "Transits", lensing: "Microlensing" };
  return <>
    <header className="page-head">
      <div>
        <h1>{run.name}</h1>
        <p>{[dataKinds[run.data_kind], config.program && `Program ${config.program}`, config.detector, config.band,
          run.mode === "benchmark" ? "Injection and recovery" : config.search && method[config.search]].filter(Boolean).join(" · ")}</p>
      </div>
      <ExportButton path={`/${run.id}`} label="Download search" id={run.id} revision={run.revision || undefined} />
    </header>
    {run.image_check && <Link className={styles.text} href={`/roman/${run.image_check.run_id}/results/${run.image_check.result_id}`}>Original catalog signal</Link>}
    {run.target_origin && <Link className={styles.text} href={`/roman/${run.target_origin.run_id}/results/${run.target_origin.result_id}`}>Original source</Link>}
    {run.field_refit && <p>
      Excluded {run.field_refit.excluded} flagged exposures from the{" "}
      <Link className={styles.text} href={`/roman/${run.field_refit.run_id}?revision=${run.field_refit.revision}`}>original search</Link>.
    </p>}
    {archive && run.revision > 0 && <nav className={styles.revisions} aria-label="Search revisions">
      {run.revision > 1 && <Link href={revisionHref(run.revision - 1)}><ArrowLeft size={14} aria-hidden />Previous</Link>}
      <strong>Revision {run.revision} of {run.latest_revision}</strong>
      {run.revision + 1 < run.latest_revision &&
        <Link href={revisionHref(run.revision + 1)}>Next<ArrowRight size={14} aria-hidden /></Link>}
      {(!latest || query.revision) && <Link href={revisionHref()}>Latest revision</Link>}
    </nav>}
    <section className={styles.run}>
      <div className={styles.row}>
        <div role="status" className={styles.runStatus}>
          {!latest ? <strong>Archived</strong> : <RunState run={run} />}
          <p>Updated {utc(run.updated_at)}{run.watch && (run.next_check ? ` · Next check ${utc(run.next_check)}` : run.watch_seconds === 60 ? " · Checks every minute" : " · Hourly checks")}</p>
        </div>
        {latest && <Controls run={run} onChange={onChange} />}
      </div>
      {(run.mode === "benchmark" || run.error || !run.revision || !["complete", "waiting"].includes(run.state)) &&
        <p>{run.message || run.stage}</p>}
      {run.state === "running" && <progress aria-label="Search progress" value={run.progress} max={100} />}
      {run.error && <div className={styles.problem} role="alert">{run.error}</div>}
      {run.mode !== "benchmark" && <Metrics items={{
        Exposures: archive ? counts.exposures : undefined,
        "Stars searched": `${counts.searched.toLocaleString("en-US")} / ${counts.sources.toLocaleString("en-US")}`,
        Signals: counts.searched || counts.signals ? counts.signals : "—",
        Unreviewed: unreviewed ? <Link className={styles.text} href={unreviewedLink} prefetch={false}>{unreviewed}</Link> : counts.signals ? 0 : null,
        Reviewed: counts.signals ? counts.reviewed : null, "Flagged signals": counts.flagged || null, "Failed sources": counts.failed || null,
      }} />}
      <div className={styles.row}>
        {run.coverage && <Coverage report={run.coverage} run={run} />}
        <details className={styles.parameters}>
          <summary>Search settings</summary>
          <Metrics items={{
            Photometry: config.product === "catalog" ? "Catalogs" : config.product === "image" ? "Images" : undefined,
            "Ramp quality": config.product === "image" ? config.ramp_policy : null,
            "UTC start": config.start_utc && utc(config.start_utc), "Exclusive end": config.end_utc && utc(config.end_utc),
            "Target (ICRS)": config.ra_deg != null ? `${format(config.ra_deg, 7)}°, ${format(config.dec_deg, 7)}°` : undefined,
            "Exposure limit": config.max_exposures, "Source limit": run.mode !== "demo" ? config.max_sources : null,
            "Period range": config.search !== "lensing" && config.min_period_days != null && config.max_period_days != null ?
              `${config.min_period_days}–${config.max_period_days} d` : undefined,
            "Minimum S/N": config.min_snr, "Catalog checks": config.catalog_checks == null || run.mode === "benchmark" || run.mode === "demo" ? null : config.catalog_checks ? "On" : "Off",
            Seed: config.seed, Trials: config.trials, "Image tests": config.include_pixels == null ? null : config.include_pixels ? "On" : "Off",
            "Started": utc(run.created_at),
          }} />
          {config.visits?.length ? <p>Visits · {config.visits.join(", ")}</p> : null}
          {run.inventory && <ArchiveInventory info={run.inventory} />}
        </details>
      </div>
    </section>
    <Warnings messages={run.warnings} />
  </>;
}

function FieldRefit({ run, ids }: { run: RomanRunDetail; ids: string[] }) {
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<unknown>();
  const bytes = run.inventory?.bytes;
  const remaining = run.counts.exposures - ids.length;
  if (!bytes || run.field_refit || run.counts.failed || !["complete", "waiting"].includes(run.state) ||
      !["archive", "commissioning"].includes(run.mode)) return null;
  if (remaining < 12) return <p>Fewer than 12 exposures would remain after excluding all flags.</p>;
  async function start() {
    if (pending) return;
    setPending(true);
    setError(undefined);
    try {
      const check = await romanPost<RomanRun>(`/${run.id}`, {
        action: "refit", revision: run.revision, exclude: ids, max_bytes: bytes,
      });
      router.push(`/roman/${check.id}`);
    } catch (e) {
      setError(e);
      setPending(false);
    }
  }
  return <details className={styles.stack}>
    <summary>Compare without flagged exposures</summary>
    <p>Remeasure {remaining} exposures for the same stars in a separate search.
      The server may download up to {bytes >= 1e9 ? `${Math.ceil(bytes / 1e7) / 100} GB` : `${Math.ceil(bytes / 1e6)} MB`} from MAST.
      The original search stays unchanged.</p>
    <div className={styles.actions}>
      <button type="button" className="secondary-button" disabled={pending} onClick={start}>
        {pending && <LoaderCircle className="spin" size={15} aria-hidden />}Start comparison
      </button>
    </div>
    <Problem error={error} />
  </details>;
}

function ExposureChecks({ checks, run }: { checks: RomanExposureChecks; run: RomanRunDetail }) {
  const examples = checks.examples?.slice(0, 20) ?? [];
  const ids = checks.flagged_ids ?? examples.map(item => item.exposure_id);
  return <>
    <h3>Exposure checks</h3>
    {checks.status === "unavailable" ? <p>Exposure checks unavailable.</p> : <p>
      {checks.flagged} of {checks.assessed} assessed exposures flagged.
      {checks.unassessed ? ` ${checks.unassessed} unassessed.` : checks.status === "partial" ? " Partial coverage." : ""}
      {checks.sampled_sources ? ` Checked ${checks.sampled_sources} sources.` : ""}
      {checks.flagged > 0 && " Flags do not exclude measurements."}
    </p>}
    {checks.weight_by_field?.map(group => <p key={group.detector + group.band}>
      {group.detector} · {group.band} ·{" "}
      {group.both > 0 && group.median_weight_fraction != null
        ? <>Flagged exposures carry over half the inverse-variance weight for {group.majority_weight} of {group.both} stars measured in both sets. Median share {format(100 * group.median_weight_fraction, 1)}%. </>
        : "No stars measured in both sets. "}
      {group.only_flagged > 0 && <>{group.only_flagged} measured only on flagged exposures. </>}
      {group.majority_with_twelve_remaining > 0 && <>{group.majority_with_twelve_remaining} heavily weighted sources retain at least 12 points for a separate check.</>}
    </p>)}
    {checks.flagged > 0 && ids.length === checks.flagged && <a
      download="roman-flagged-exposures.txt"
      href={`data:text/plain;charset=utf-8,${encodeURIComponent(ids.join("\n") + "\n")}`}
    >Download flagged exposure IDs</a>}
    {checks.flagged > 0 && ids.length === checks.flagged && <FieldRefit run={run} ids={ids} />}
    {checks.flagged > 0 && !!examples.length && <details>
      <summary>Flagged exposures ({examples.length} of {checks.flagged})</summary>
      <ul className={styles.exposures}>
        {examples.map(item => <li key={item.exposure_id}>
          <code>{item.exposure_id}</code>
          <span>{[item.detector, item.band, ...item.issues.map(issue => issue.replaceAll("_", " "))].filter(Boolean).join(" · ")}</span>
        </li>)}
      </ul>
    </details>}
    {checks.limitations?.map(note => <p key={note}>{note}</p>)}
  </>;
}

function Coverage({ report, run }: { report: RomanCoverage; run: RomanRunDetail }) {
  const { window: span, exposure_checks: checks } = report;
  const percent = (value: number | null) => value == null ? "—" : `${format(100 * value, 2)}%`;
  const precision = (values: RomanCoverage["valid_points"]) =>
    values.count ? `${withUnit(values.median, "ppm", 1)} · ${values.count} sources` : "Insufficient coverage";
  const repeated = span.periods.some(row => row.two_fraction != null && row.two_fraction > 0);
  return <details className={styles.parameters}>
    <summary>Sampling and scatter · {report.valid_measurements.toLocaleString("en-US")} of {report.measurements.toLocaleString("en-US")} measurements usable
      {checks && checks.flagged > 0 && ` · ${checks.flagged} flagged exposure${checks.flagged === 1 ? "" : "s"}`}
    </summary>
    <Metrics items={{
      "Sources with usable series": `${report.usable_sources} / ${report.sources}`,
      "Median usable points": format(report.valid_points.median, 1),
      "Median span": withUnit(report.primary_span_days.median, "d", 3),
      "Median quoted error": precision(report.median_error_ppm),
      "Adjacent scatter": precision(report.adjacent_scatter_ppm),
      "Two-hour scatter": precision(report.two_hour_scatter_ppm),
    }} />
    <p>For each source with at least 12 distinct usable points and a positive baseline, the most sampled band provides the scatter estimates. Two-hour scatter needs five complete bins.</p>
    {checks && <ExposureChecks checks={checks} run={run} />}
    {span.sources > 0 ? <>
      <h3>Repeated transit coverage</h3>
      <p>For {span.sources.toLocaleString("en-US")} sources and {span.phases.toLocaleString("en-US")} phases per period, each {format(span.duration_hours)} h event must have data on both sides and no gap longer than {format(span.max_gap_minutes)} minutes.</p>
      {span.unsampled_sources > 0 && <p>The sample omits {span.unsampled_sources.toLocaleString("en-US")} additional eligible sources.</p>}
      {repeated ? <div className={styles.tableWrap}>
        <table>
          <thead><tr><th>Period</th><th>At least two events</th><th>At least three events</th></tr></thead>
          <tbody>{span.periods.map(item => <tr key={item.period_days}>
            <th>{format(item.period_days, 3)} d</th><td>{percent(item.two_fraction)}</td><td>{percent(item.three_fraction)}</td>
          </tr>)}</tbody>
        </table>
      </div> : <p>No tested phase covered two full events at the sampled periods ({span.periods.map(row => format(row.period_days)).join(", ")} days).</p>}
    </> : <p>No qualifying series for a repeated transit coverage test.</p>}
    {report.limitations.map(note => <p key={note}>{note}</p>)}
  </details>;
}

function Benchmark({ report }: { report: NonNullable<RomanRunDetail["benchmark"]> }) {
  const percent = (value: number | null) => value == null ? "—" : `${format(100 * value, 1)}%`;
  return <section className={styles.section}>
    <h2>Injection and recovery</h2>
    <div className={styles.tableWrap}>
      <table>
        <thead><tr><th>Measure</th><th>Cases</th><th>Rate</th><th>95% interval</th></tr></thead>
        <tbody>{Object.entries(report.summary).map(([key, metric]: [string, RomanMetric]) => (
          <tr key={key}>
            <th>{recoveryLabels[key] ?? key.replaceAll("_", " ")}</th>
            <td>{metric.count} / {metric.total}</td><td>{percent(metric.rate)}</td>
            <td>{metric.ci95 ? metric.ci95.map(percent).join(" – ") : "—"}</td>
          </tr>
        ))}</tbody>
      </table>
    </div>
    <Notices messages={report.limitations} />
  </section>;
}

function ResultList({ run, query }: { run: RomanRunDetail; query: RomanQuery }) {
  const { offset, q, filter } = query;
  const path = `/roman/${run.id}`;
  const change = (next: Partial<RomanQuery>) => replaceInPlace(path + querySuffix({ ...query, offset: 0, ...next }));
  const search = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    change({ q: String(new FormData(event.currentTarget).get("q") ?? "").trim() });
  };
  const total = run.total_results;
  const more = offset + pageSize < total;
  const empty = !run.results.length;
  const pending = run.state === "queued" || run.state === "running" || (run.state === "waiting" && run.counts.searched === 0);
  const filtered = q || (filter !== "all" && filter !== "signals");
  return <section className={styles.results} aria-label="Search results">
    <div className={styles.row}>
      <div className={styles.actions}>
        <select aria-label="Filter results" value={filter} onChange={event => change({ filter: event.target.value as RomanFilter })}>
          {Object.entries(filters).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
        <form className={styles.search} onSubmit={search} role="search">
          <input type="search" name="q" key={q} defaultValue={q} maxLength={128} aria-label="Source ID" placeholder="Source ID" />
          <button aria-label="Find source" type="submit"><Search size={16} aria-hidden /></button>
        </form>
        {filtered && <button className={styles.text} onClick={() => change({ filter: "signals", q: "" })}>Clear filters</button>}
      </div>
      {!empty && <p>{offset + 1}–{offset + run.results.length} of {total}</p>}
    </div>
    {empty ? <div className={styles.empty}>
      <strong>{filtered || offset ? "No results match this view." : pending ? "Waiting for results."
        : run.counts.searched > 0 && filter === "signals" ? "No signals passed the thresholds."
        : "No results available."}</strong>
      {(filter !== "all" || q || offset > 0) && (run.counts.searched > 0 || run.counts.failed > 0) &&
        <button className={styles.text} onClick={() => change({ filter: "all", q: "" })}>View all sources</button>}
    </div> : <div className={styles.list}>
      <div className={styles.resultRow} aria-hidden>
        <span>Source</span><span>Signal</span><span>S/N</span><span>Period</span><span>Duration</span><span>Review</span>
      </div>
      {run.results.map(result => <Link key={result.id} className={styles.resultRow} prefetch={false}
        href={`${path}/results/${result.id}${querySuffix(query)}`}>
        <span className={styles.source}><strong>{result.source_id}</strong><small>{result.usable} / {result.total} usable</small></span>
        <span className={styles.signal}>{kinds[result.kind]}
          {result.kind === "transit" && result.event_count > 0 && ` · ${result.event_count} ${result.event_count === 1 ? "event" : "events"}`}
          {result.disposition && result.disposition !== "review" && <small>{dispositions[result.disposition]}</small>}
          {result.flags.length > 0 && <small title={result.flags.join("\n")}><TriangleAlert size={13} aria-hidden />{result.flags.length} {result.flags.length === 1 ? "flag" : "flags"}</small>}
        </span>
        <span><small>S/N </small>{format(result.snr, 1)}</span>
        <span><small>Period </small>{withUnit(result.period_days, "d", 5)}</span>
        <span><small>Duration </small>{withUnit(result.duration_hours, "h")}</span>
        <span>{result.kind === "no_signal" || result.kind === "failed" ? "—" : decisions[result.review.decision]}</span>
        <ArrowRight size={16} aria-hidden />
      </Link>)}
    </div>}
    {(offset > 0 || more) && <div className={styles.pagination}>
      {offset > 0 && <button className="secondary-button" onClick={() => change({ offset: offset - pageSize })}><ArrowLeft aria-hidden />Previous</button>}
      {more && <button className="secondary-button" onClick={() => change({ offset: offset + pageSize })}>Next<ArrowRight aria-hidden /></button>}
    </div>}
  </section>;
}

export function RunView({ runId, query }: { runId: string; query: RomanQuery }) {
  const params = new URLSearchParams({ filter: query.filter, q: query.q, offset: String(query.offset), limit: String(pageSize) });
  if (query.revision) params.set("revision", String(query.revision));
  const { data, error, retry, replace } = useRomanRead<RomanRunDetail>(`/${runId}?${params}`, pollRun);
  return <>
    <Back />
    <Problem error={error} retry={retry} />
    {data ? <>
      <RunSummary run={data} query={query} onChange={update => { replace({ ...data, ...update }); retry(); }} />
      {data.mode === "benchmark" ? (data.benchmark && <Benchmark report={data.benchmark} />)
        : <ResultList run={data} query={query} />}
    </> : !error && <Loading>Loading search results…</Loading>}
  </>;
}
