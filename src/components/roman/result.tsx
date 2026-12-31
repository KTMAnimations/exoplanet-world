import Image from "next/image";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { ArrowRight, ArrowUpRight, Check, LoaderCircle } from "lucide-react";
import { activeTask, querySuffix, readCSV, romanPost, type RomanQuery } from "@/lib/roman-client";
import type { RomanDecision, RomanPlot, RomanResultDetail } from "@/lib/roman-types";
import {
  Assessment, CalibrationDetails, CatalogDetails, FieldDetails, HistoricalDetails, ImageComparison, LensDiagnostics, OgleDetails, PredictionDetails, PreviousTests, SearchDiagnostics, SignalSummary, TransitDiagnostics,
} from "./diagnostics";
import { CsvField } from "./request";
import { OtherObservations } from "./other-observations";
import {
  ExportButton, Loading, Notices, Problem, dataKinds, decisions, format, kinds, useRomanRead, utc,
} from "./shared";
import { Back } from "./access";
import styles from "./roman.module.css";

const plotLabels: Record<RomanPlot, string> = {
  overview: "Light curve", events: "Individual events", residuals: "Residuals", pixels: "Difference images", history: "Historical light curve",
  field: "Source positions", ogle: "OGLE-IV comparison",
};
type Job = NonNullable<RomanResultDetail["activity"]>["action"];
const jobs: Record<Job, string> = {
  fit: "Detailed fit", catalogs: "Catalog check", calibrate: "False alarm test",
  historical: "Historical photometry", ogle: "OGLE-IV comparison", refine: "Joint fit",
};
type Action = "review" | "follow_up" | "check_images" | Job;
type Submission = { action: "review"; decision: RomanDecision; note: string } | { action: "catalogs" | "calibrate" | "historical" | "ogle" | "refine" } | { action: "fit"; anomaly_epoch?: number }
  | { action: "check_images"; max_exposures: number; ramp_policy: string }
  | { action: "follow_up"; file: FormDataEntryValue | null };
type Status = { pending?: Action; last?: Action; error?: unknown; activity?: RomanResultDetail["activity"] };
const activeImages = (result: RomanResultDetail) => result.image_check?.state === "queued" || result.image_check?.state === "running";
const pollActivity = (result: RomanResultDetail) => activeTask(result) ? 3500 : activeImages(result) ? 7000 : 0;
type ActionProps = { status: Status; submit: (submission: Submission) => Promise<void> };

function PlotImage({ src, alt }: { src: string; alt: string }) {
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  if (state === "error") return <div className={styles.empty} role="alert">
    <strong>Could not load this figure.</strong>
    <button className="secondary-button" onClick={() => setState("loading")}>Try again</button>
  </div>;
  return <a className={styles.image} href={src} target="_blank" rel="noreferrer" title="Open full-size figure">
    {state === "loading" && <Loading>Rendering figure…</Loading>}
    <Image unoptimized loading="eager" src={src} alt={alt} width={1300} height={800}
      onLoad={() => setState("ready")} onError={() => setState("error")} />
  </a>;
}

function Figure({ result, path }: { result: RomanResultDetail; path: string }) {
  const [plot, setPlot] = useState<RomanPlot>("overview");
  const active = result.plots.includes(plot) ? plot : result.plots[0];
  if (!active) return null;
  // Use the original authenticated PNG. Next's optimization proxy does not forward cookies.
  const version = result.activity?.state === "complete" ? result.activity.updated_at : "";
  const src = `/api/roman${path}/plot/${active}` + (version ? `?v=${encodeURIComponent(version)}` : "");
  return <figure className={styles.figure}>
    <figcaption className={styles.row}>
      <div className={styles.plotButtons} role="group" aria-label="Diagnostic figure">
        {result.plots.map(kind => <button key={kind} type="button" aria-pressed={kind === active}
          onClick={() => setPlot(kind)}>{plotLabels[kind]}</button>)}
      </div>
      <a className={styles.fullSize} href={src} target="_blank" rel="noreferrer">Full size <ArrowUpRight size={14} aria-hidden /></a>
    </figcaption>
    <PlotImage key={src} src={src} alt={`${plotLabels[active]} for ${result.source_id} · ${dataKinds[result.data_kind]}`} />
  </figure>;
}

function Feedback({ action, status, success }: { action: Action; status: Status; success: string }) {
  if (status.pending === action) return null;
  if (status.last === action && status.error) return <Problem error={status.error} />;
  if (status.activity?.action === action) {
    if (status.activity.state !== "complete") return null;
  } else if (status.last !== action) return null;
  return <p className={styles.success} role="status">
    <Check size={15} aria-hidden />{success}
  </p>;
}

function JobButton({ action, status, label }: { action: Job; status: Status; label: string }) {
  const task = activeTask(status);
  const pending = task?.action === action || status.pending === action;
  return <button type="submit" className="secondary-button" disabled={!!status.pending || !!task}>
    {pending && <LoaderCircle className="spin" aria-hidden />}
    {pending ? `${jobs[action]} ${task?.state ?? "starting"}…` : label}
  </button>;
}

function Calibration({ result, status, submit }: ActionProps & { result: RomanResultDetail }) {
  return <section className={styles.section}>
    <form className={styles.row} onSubmit={event => { event.preventDefault(); void submit({ action: "calibrate" }); }}>
      <h2>Conditional false alarm test</h2>
      <JobButton action="calibrate" status={status} label="Run false alarm test" />
    </form>
    <p>Compare this period search with 39 block shuffles. The p-value describes this test only and cannot establish a planet probability.</p>
    <Feedback action="calibrate" status={status} success="False alarm test complete" />
    <CalibrationDetails result={result} />
  </section>;
}

function FitLens({ result, status, submit }: ActionProps & { result: RomanResultDetail }) {
  const features = result.signal?.anomalies;
  const epochs: number[] = Array.isArray(features) ? features.flatMap(item =>
    typeof item?.epoch === "number" && Number.isFinite(item.epoch) ? [item.epoch] : []) : [];
  function fit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const value = new FormData(event.currentTarget).get("anomaly_epoch");
    const selected = epochs.find(epoch => String(epoch) === value);
    void submit(selected == null ? { action: "fit" } : { action: "fit", anomaly_epoch: selected });
  }
  return <section className={styles.section}>
    <h2>Microlensing fits</h2>
    <LensDiagnostics result={result} />
    <form className={styles.row} onSubmit={fit}>
      {epochs.length > 0 && <label>Residual feature ({result.time_system})
        <select name="anomaly_epoch" disabled={!!status.pending || !!activeTask(status)}>
          <option value="">Automatic</option>
          {[...new Set(epochs)].map(value => <option key={value} value={value}>{format(value, 7)}</option>)}
        </select>
      </label>}
      <JobButton action="fit" status={status} label="Run detailed fit" />
    </form>
    <Feedback action="fit" status={status} success="Fit complete" />
  </section>;
}

function NextReview({ runId, query, result }: { runId: string; query: RomanQuery; result: RomanResultDetail }) {
  // Read after saving so a changed watch cannot advance the reviewer to another revision.
  const suffix = querySuffix({ ...query, filter: "unreviewed", offset: 0, revision: result.revision });
  const { data, error, retry } = useRomanRead<{ results: { id: string }[] }>(`/${runId}${suffix}&limit=1`);
  if (error) return <Problem error={error} retry={retry} />;
  if (!data) return null;
  const next = data.results[0];
  if (!next) return <p>No unreviewed signals left{query.q ? " for this source filter" : " in this revision"}.</p>;
  if (next.id === result.id) return null;
  return <Link className={styles.reviewNext} prefetch={false} href={`/roman/${runId}/results/${next.id}${suffix}`}>
    Next unreviewed signal <ArrowRight size={15} aria-hidden />
  </Link>;
}

function Review({ result, status, submit, query, runId }: ActionProps & {
  result: RomanResultDetail; query: RomanQuery; runId: string;
}) {
  const [decision, setDecision] = useState(result.review.decision);
  const [note, setNote] = useState(result.review.note);
  const changed = decision !== result.review.decision || note !== result.review.note;
  function save(event: FormEvent) {
    event.preventDefault();
    void submit({ action: "review", decision, note });
  }
  return <form className={styles.review} onSubmit={save} aria-label="Review">
    <label>Decision
      <select value={decision} onChange={event => setDecision(event.target.value as RomanDecision)} disabled={status.pending === "review"}>
        {Object.entries(decisions).map(([key, value]) => <option key={key} value={key}>{value}</option>)}
      </select>
    </label>
    <label>Notes
      <textarea rows={5} maxLength={4000} value={note} disabled={status.pending === "review"}
        onChange={event => setNote(event.target.value)} />
    </label>
    <div className={styles.row}>
      <button className="primary-button" disabled={!changed || !!status.pending} type="submit">
        {status.pending === "review" && <LoaderCircle className="spin" aria-hidden />}Save review
      </button>
      {changed && <p>Unsaved changes</p>}
    </div>
    {(!changed || !!status.error) && <Feedback action="review" status={status} success="Review saved" />}
    {result.review.updated_at && <p>Last saved {utc(result.review.updated_at)}</p>}
    {!changed && status.last === "review" && !status.error && decision !== "unreviewed" &&
      (query.filter === "signals" || query.filter === "unreviewed") &&
      <NextReview result={result} runId={runId} query={query} />}
  </form>;
}

function Predictions({ result, status, submit }: ActionProps & { result: RomanResultDetail }) {
  const lens = result.kind !== "transit";
  const original = result.diagnostics.original_signal as RomanResultDetail["signal"];
  const frozen = original || result.signal;
  function test(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void submit({ action: "follow_up", file: new FormData(event.currentTarget).get("light_curve_csv") });
  }
  return <section className={styles.section}>
    <h2>{lens ? "Single-lens prediction" : "Transit predictions"}</h2>
    <PredictionDetails result={result} />
    {!lens && result.follow_up?.status === "measured" && <>
      <form className={styles.row} onSubmit={event => { event.preventDefault(); void submit({ action: "refine" }); }}>
        <p>Fit the original and later observations together. The prediction test stays unchanged.</p>
        <JobButton action="refine" status={status} label="Refine period and epoch" />
      </form>
      <Feedback status={status} action="refine" success="Joint fit complete" />
    </>}
    <details>
      <summary>Test predictions on later observations</summary>
      <form onSubmit={test} className={styles.stack}>
        <p>Use only source {result.source_id} in {result.time_system} and filter {String(frozen?.band ?? frozen?.primary_band ?? "from the original search")}. Only observations after {format(frozen?.baseline_end, 7)} count.</p>
        <p>{lens ? "Use the original flux units, zero point and reference. This tests the original single-lens fit without refitting." : "The original period and epoch stay fixed."}</p>
        <CsvField />
        <button type="submit" className="secondary-button" disabled={!!status.pending || !!activeTask(status)}>
          {status.pending === "follow_up" && <LoaderCircle className="spin" aria-hidden />}Test predictions
        </button>
        <Feedback status={status} action="follow_up" success="Test complete" />
      </form>
    </details>
  </section>;
}

function CheckImages({ result, status, submit }: ActionProps & { result: RomanResultDetail }) {
  const paired = result.paired_photometry;
  const run = result.image_check;
  if (!result.can_check_images && !paired) return null;
  function request(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    void submit({ action: "check_images", max_exposures: Number(data.get("limit")), ramp_policy: String(data.get("mask")) });
  }
  return <section className={styles.section}>
    <h2>Image check</h2>
    {paired && <ImageComparison result={result} />}
    {run && !paired && <Link href={`/roman/${run.run_id}?filter=all`} className={styles.text}>
      Open image search · {run.state}{run.state === "running" && ` · ${run.progress}%`}
    </Link>}
    {result.can_check_images && !activeImages(result) && run?.state !== "paused" && <details>
      <summary>{paired ? "Repeat with other settings" : "Measure the same exposures on calibrated images"}</summary>
      <form className={styles.stack} onSubmit={request}>
        <p>The worker reads full WFI images from MAST. About 220 MB per exposure. Large searches may take hours.</p>
        <label>Exposure limit
          <input type="number" name="limit" defaultValue={Math.min(48, Math.max(1, result.total))} min="1" max="100" required />
        </label>
        <label>Ramp quality
          <select name="mask" defaultValue="recovered">
            <option value="recovered">Include recovered jumps</option>
            <option value="strict">Require all flags clear</option>
            <option value="partial">Include partial saturation</option>
            <option value="uniform">Uniform ramp weights with recovered jumps</option>
          </select>
        </label>
        <button className="secondary-button" disabled={!!status.pending || !!activeTask(status)} type="submit">
          {status.pending === "check_images" && <LoaderCircle className="spin" aria-hidden />}Start image check
        </button>
      </form>
    </details>}
    {status.last === "check_images" && !!status.error && <Problem error={status.error} />}
  </section>;
}

function CheckSource({ result, status, submit }: ActionProps & { result: RomanResultDetail }) {
  const canQuery = result.ra_deg != null && result.dec_deg != null && result.data_kind !== "synthetic";
  if (!canQuery && !result.catalogs && !result.localization && !result.historical) return null;
  return <section className={styles.section}>
    <h2>Catalogs and position</h2>
    <CatalogDetails result={result} />
    {canQuery ? <div className={styles.row}>
      <p>This check sends the source coordinates to public catalogs.</p>
      <form onSubmit={event => { event.preventDefault(); void submit({ action: "catalogs" }); }}>
        <JobButton action="catalogs" status={status} label={result.catalogs ? "Check again" : "Check catalogs"} />
      </form>
    </div> : <p>{result.data_kind === "synthetic" ? "Catalog checks are unavailable for simulations." : "Catalog checks require sky coordinates."}</p>}
    <Feedback status={status} action="catalogs" success="Catalog check complete" />
    {canQuery && result.catalogs && <>
      <form className={styles.row} onSubmit={event => { event.preventDefault(); void submit({ action: "historical" }); }}>
        <h3>Historical photometry</h3>
        <JobButton action="historical" status={status} label="Check VIRAC2 epochs" />
      </form>
      <p>Uses the matched VIRAC2 identifier to request historical infrared measurements from ESO.</p>
      <Feedback status={status} action="historical" success="Historical check complete" />
      <HistoricalDetails result={result} />
    </>}
  </section>;
}

function OgleCheck({ result, status, submit }: ActionProps & { result: RomanResultDetail }) {
  if (!result.can_check_ogle && !result.ogle) return null;
  return <section className={styles.section}>
    <div className={styles.row}>
      <h2>OGLE-IV phase comparison</h2>
      {result.can_check_ogle && <form onSubmit={event => { event.preventDefault(); void submit({ action: "ogle" }); }}>
        <JobButton action="ogle" status={status} label={result.ogle ? "Repeat OGLE-IV check" : "Check OGLE-IV"} />
      </form>}
    </div>
    {result.can_check_ogle && <p>This check requests public OGLE-IV I-band photometry using the known binary’s catalog ID.</p>}
    <Feedback action="ogle" status={status} success="OGLE-IV check complete" />
    {result.ogle && <OgleDetails comparison={result.ogle} />}
  </section>;
}

function Details({ result, path, runId, query, onChange }: { result: RomanResultDetail; path: string; runId: string; query: RomanQuery; onChange: (data: RomanResultDetail) => void }) {
  const [request, setStatus] = useState<Status>({});
  const status = { ...request, activity: result.activity };
  const task = activeTask(result);
  const [fitVersion, setFitVersion] = useState(0);
  const lens = result.kind === "microlensing" || result.kind === "short_lens";
  const transit = result.kind === "transit" || result.kind === "single_dip";
  const candidate = (lens || transit) && !!result.signal;
  async function submit(input: Submission) {
    if (status.pending || (task && input.action !== "review")) return;
    const { action } = input;
    setStatus({ pending: action });
    try {
      const payload = input.action === "follow_up" ? { action, light_curve_csv: await readCSV(input.file, "curve") } : input;
      const updated = await romanPost<RomanResultDetail>(path, payload);
      onChange(updated);
      if (action === "fit" && !activeTask(updated)) setFitVersion(v => v + 1);
      setStatus({ last: action });
    } catch (error) {
      setStatus({ last: action, error });
    }
  }
  return <>
    <header className="page-head">
      <div>
        <h1>{result.source_id}</h1>
        <p>{dataKinds[result.data_kind]} · {kinds[result.kind]} · Revision {result.revision}</p>
        {result.ra_deg != null && result.dec_deg != null &&
          <p>ICRS · RA {format(result.ra_deg, 7)}° · Dec {format(result.dec_deg, 7)}°</p>}
      </div>
      <div className={styles.actions}>
        {candidate && <a className={styles.jump} href="#review">Review</a>}
        <ExportButton path={path} label="Download evidence" id={result.id} />
      </div>
    </header>
    {task && <div className={styles.activity} role="status">
      <LoaderCircle size={16} className="spin" aria-hidden />
      {jobs[task.action]} {task.state === "queued" ? "queued" : "running"}. You can leave this page.
    </div>}
    {result.activity?.state === "failed" && <Problem error={result.activity.error ||
      `${jobs[result.activity.action]} failed.`} />}
    <SignalSummary result={result} />
    {result.target_origin && <Link className={styles.text} href={`/roman/${result.target_origin.run_id}/results/${result.target_origin.result_id}`}>Original source</Link>}
    {result.field_refit && <p>Excluded {result.field_refit.excluded} flagged exposures.{" "}
      {result.field_refit.original_results?.length ? result.field_refit.original_results.map(original =>
        <Link key={original.id} className={styles.text} href={`/roman/${result.field_refit!.run_id}/results/${original.id}`}>
          Original result · {kinds[original.kind]}{" "}
        </Link>) : <Link className={styles.text} href={`/roman/${result.field_refit.run_id}?revision=${result.field_refit.revision}`}>Original search</Link>}
    </p>}
    {result.flags.length > 3 ? <details className={styles.diagnostics}><summary>{result.flags.length} diagnostic flags</summary><Notices messages={result.flags} /></details> : <Notices messages={result.flags} />}
    <div className={candidate ? styles.detailGrid : styles.detailSingle}>
      <Figure key={fitVersion} path={path} result={result} />
      {candidate && <aside className={styles.reviewColumn} id="review" aria-label="Signal review">
        <Assessment result={result} />
        <Review result={result} status={status} submit={submit} query={query} runId={runId} />
      </aside>}
      <div className={styles.primary}>
        {!candidate && <SearchDiagnostics result={result} />}
        <PreviousTests result={result} runId={runId} />
        {candidate && transit && <TransitDiagnostics result={result} />}
        {candidate && result.kind === "transit" && result.period_days != null && <>
          <Calibration result={result} submit={submit} status={status} />
          <Predictions result={result} submit={submit} status={status} />
        </>}
        {candidate && lens && <>
          <FitLens result={result} submit={submit} status={status} />
          <Predictions result={result} submit={submit} status={status} />
        </>}
        <CheckImages result={result} status={status} submit={submit} />
        {result.data_kind !== "synthetic" && result.ra_deg != null && result.dec_deg != null &&
          <OtherObservations key={path} origin={{ run_id: runId, result_id: result.id }} ra={result.ra_deg} dec={result.dec_deg} />}
        {candidate && <FieldDetails result={result} runId={runId} />}
        {candidate && <CheckSource status={status} result={result} submit={submit} />}
        <OgleCheck status={status} result={result} submit={submit} />
      </div>
    </div>
  </>;
}

export function ResultView({ runId, resultId, query }: { runId: string; resultId: string; query: RomanQuery }) {
  const path = `/${runId}/results/${resultId}`;
  const { data, error, retry, replace } = useRomanRead<RomanResultDetail>(path, pollActivity);
  return <>
    <Back href={`/roman/${runId}${querySuffix(data?.data_kind === "science" || data?.data_kind === "commissioning" ? { ...query, revision: data.revision } : query)}`}>{data?.run_name || "Search results"}</Back>
    <Problem error={error} retry={retry} />
    {data ? <Details result={data} path={path} runId={runId} query={query} onChange={replace} /> : !error && <Loading>Loading source…</Loading>}
  </>;
}
