"use client";

import { useRef, useState } from "react";
import Link from "next/link";
import { ArrowRight, ArrowUpRight, ChevronRight, Download, Images, TableProperties } from "lucide-react";
import { Back } from "./access";
import { Loading, Metrics, Warnings, Problem, dispositions, format, kinds, useRomanRead, withUnit } from "./shared";
import { RunState } from "./runs";
import type { RomanRunDetail, RomanWatchPreview, RomanWatchSignal, RomanWatchStatus } from "@/lib/roman-types";
import styles from "./roman.module.css";

const products = {
  image: { name: "Calibrated images", short: "Images", icon: Images },
  catalog: { name: "Detector catalogs", short: "Catalogs", icon: TableProperties },
};
type Kind = keyof typeof products;
type Preview = RomanWatchPreview | RomanWatchStatus;
type Evidence = { product: Kind; revision: number; signal: RomanWatchSignal };

function poll(run: RomanRunDetail | RomanWatchStatus) {
  if ("status_only" in run) return 20_000;
  return run.state === "running" || run.state === "queued" ? 5000 : run.watch ? 20_000 : 0;
}

function time(iso?: string | null) {
  return iso ? iso.slice(0, 19).replace("T", " ") + " UTC" : undefined;
}

function evidence(product: Kind, run?: Preview | RomanRunDetail): Evidence[] {
  if (!run?.revision || !("results" in run)) return [];
  return run.results.map(signal => ({ product, revision: run.revision, signal }));
}

function Signals({ rows, preview = false }: { rows: Evidence[]; preview?: boolean }) {
  if (!rows.length) return null;
  return <div className={styles.evidence} aria-label={preview ? "First signals from each watch" : "Watch signals"} role="region">
    <div className={styles.evidenceRow} aria-hidden>
      <span>Light curve</span><span>Signal</span><span>Assessment</span><span>S/N</span><span>Period</span><span>Duration</span><span>Evidence</span>
    </div>
    {rows.map(({ product, revision, signal }) => {
      const url = `/api/roman/watch?product=${product}&revision=${revision}&result=${signal.id}`;
      const urgent = signal.disposition === "anomaly" || signal.disposition === "rising";
      return <div key={product + signal.id} className={styles.evidenceRow}>
        <div className={styles.source}>
          <a className={styles.plotLink} href={url + "&file=plot"} target="_blank" rel="noreferrer"
            aria-label={`Open light curve for ${signal.source_id} from ${products[product].short}`}>
            {signal.source_id}<ArrowUpRight size={15} aria-hidden />
          </a>
          {preview && <small>{products[product].short} · Revision {revision}</small>}
        </div>
        <span>{kinds[signal.kind]}{signal.kind === "transit" && signal.event_count > 0 && <small> · {signal.event_count} {signal.event_count === 1 ? "event" : "events"}</small>}</span>
        <span className={urgent ? styles.priority : undefined}>{signal.disposition ? dispositions[signal.disposition] : "—"}</span>
        <span><small>S/N </small>{format(signal.snr, 1)}</span>
        <span><small>Period </small>{withUnit(signal.period_days, "d", 5)}</span>
        <span><small>Duration </small>{withUnit(signal.duration_hours, "h")}</span>
        <a className={styles.zip} href={url + "&file=zip"} aria-label={`Download evidence for ${signal.source_id} from ${products[product].short}`}>
          <Download size={14} aria-hidden />ZIP
        </a>
      </div>;
    })}
  </div>;
}

const previewInterval = () => 30_000;

function WatchRow({ kind, reading }: { kind: Kind; reading: ReturnType<typeof useRomanRead<Preview>> }) {
  const { error, retry } = reading;
  const data = error ? undefined : reading.data;
  const { name, icon: Icon } = products[kind];
  const href = "/roman/watch?product=" + kind;
  const last = time(data?.last_archive_check);
  const next = time(data?.next_check);
  const sameDay = last && next && last.slice(0, 10) === next.slice(0, 10);
  return <div className={styles.watchRow}>
    <Link href={href} prefetch={false} className={styles.watchLink}>
      <div className={styles.productName}>
        <Icon size={20} aria-hidden />
        <div>
          <strong>{name}</strong>
          {error ? <span className={styles.issue}>Status unavailable</span> : data?.has_error ?
            <span className={styles.issue}>Last check failed</span> : data ? <RunState run={data} /> : <span>Checking…</span>}
        </div>
      </div>
      {data && <>
        <dl className={styles.checkTime}>
          <div><dt>Last check</dt><dd>{last ?? "—"}</dd></div>
          {next && <div><dt>Next check</dt><dd>{sameDay ? next.slice(11) : next}</dd></div>}
        </dl>
        <dl className={styles.watchCounts}>
          <div><dt>Exposures</dt><dd>{data.counts.exposures.toLocaleString("en-US")}</dd></div>
          <div><dt>Stars searched</dt><dd>{data.counts.searched.toLocaleString("en-US")}</dd></div>
          <div><dt>Signals</dt><dd className={data.total_results > 0 ? styles.highlight : undefined}>{data.counts.searched ? data.total_results : "—"}</dd></div>
        </dl>
      </>}
      <ChevronRight size={17} aria-hidden />
    </Link>
    {error ? <Problem error={error} retry={retry} /> : data && "warnings" in data && data.warnings > 0 &&
      <Link className={styles.warningLink} href={href} prefetch={false}>{data.warnings} coverage or quality {data.warnings === 1 ? "warning" : "warnings"}</Link>}
  </div>;
}

export function WatchSummary() {
  const image = useRomanRead<Preview>("/watch?product=image&preview=1", previewInterval);
  const catalog = useRomanRead<Preview>("/watch?product=catalog&preview=1", previewInterval);
  const rows = [
    ...evidence("image", image.error ? undefined : image.data),
    ...evidence("catalog", catalog.error ? undefined : catalog.data),
  ];
  const remote = [image, catalog].some(({ error, data }) => !error && data && "status_only" in data);
  const more = [image, catalog].some(({ error, data }) => !error && data && "results" in data && data.total_results > data.results.length);
  return <section className={styles.watch} aria-labelledby="program-watch">
    <div className={styles.watchHead}>
      <div>
        <h2 id="program-watch">Program 1420 watch</h2>
        <p>Galactic bulge · F146 · Transits and microlensing · Up to 1,000 stars in one field per product</p>
      </div>
      <Link className={styles.watchDetails} href="/roman/watch" prefetch={false}>{more ? "All signals" : "Watch details"}<ArrowRight size={15} aria-hidden /></Link>
    </div>
    <WatchRow kind="image" reading={image} />
    <WatchRow kind="catalog" reading={catalog} />
    {remote && <p className={styles.remote}>Only status is shared here. Plots and downloads stay on the watch server.</p>}
    <Signals rows={rows} preview />
  </section>;
}

function Product({ kind }: { kind: Kind }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const path = "/watch?product=" + kind + (revision ? "&revision=" + revision : "");
  const { data: run, error, retry } = useRomanRead<RomanRunDetail | RomanWatchStatus>(path + "&offset=" + offset, poll);
  const link = "/api/roman/watch?product=" + kind + "&revision=" + run?.revision;
  function open(value: number) { setRevision(value); setOffset(0); }
  const page = (start: number) => {
    // Keep a multi-page review on the revision the user opened.
    if (run) setRevision(run.revision);
    setOffset(start);
    heading.current?.focus({ preventScroll: true });
    heading.current?.scrollIntoView({ block: "start" });
  };
  const { name, icon: Icon } = products[kind];
  return <section className={styles.section} aria-label={name}>
    <div className={styles.row}>
      <div className={styles.actions}>
        <Icon size={19} aria-hidden /><h2 ref={heading} tabIndex={-1}>{name}</h2>
        {run && !revision && <RunState run={run} />}
      </div>
      {revision > 0 && <button className={styles.text} onClick={() => open(0)}>Show latest</button>}
    </div>
    <Problem error={error} retry={retry} />
    {!run && !error && <Loading>Checking watch…</Loading>}
    {run && !error && <>
      <Metrics items={{
        "Last archive check": time(run.last_archive_check), "Next check": time(run.next_check),
        "Detector": "config" in run && run.config.ra_deg != null ? run.config.detector : undefined,
        "Exposures": run.counts.exposures.toLocaleString("en-US"), "Stars searched": run.counts.searched.toLocaleString("en-US"),
        "Signals": run.counts.searched ? run.total_results : "—",
      }} />
      {"status_only" in run ? <>
        {run.has_error && <p role="alert">The last check reported an error.</p>}
        {run.revision > 0 && <p>Revision {run.revision} · Evidence is on the watch server.</p>}
      </> : <>
        {(!run.revision || run.error || !["complete", "waiting"].includes(run.state)) && run.message && <p>{run.message}</p>}
        {run.error && <p className={styles.problem} role="alert">{run.error}</p>}
        <Warnings messages={run.warnings} />
        {run.revision > 0 && <>
          <div className={styles.row}>
            <div className={styles.actions}>
              {run.revision > 1 && <button className={styles.text} onClick={() => open(run.revision - 1)}>Previous revision</button>}
              <strong>Revision {run.revision} of {run.latest_revision}</strong>
              {run.revision < run.latest_revision && <button className={styles.text} onClick={() => open(run.revision + 1)}>Next revision</button>}
            </div>
            <a className={styles.zip} href={link + "&file=zip"}><Download size={15} aria-hidden />Search ZIP</a>
          </div>
          <Signals rows={evidence(kind, run)} />
          {(offset > 0 || run.total_results > 25) && <div className={styles.pagination}>
            <span>{offset + 1}–{offset + run.results.length} of {run.total_results}</span>
            {offset > 0 && <button className="secondary-button" onClick={() => page(offset - 25)}>Previous</button>}
            {offset + 25 < run.total_results && <button className="secondary-button" onClick={() => page(offset + 25)}>Next</button>}
          </div>}
        </>}
      </>}
    </>}
  </section>;
}

export function ReleaseWatch({ catalogFirst }: { catalogFirst: boolean }) {
  const order: Kind[] = catalogFirst ? ["catalog", "image"] : ["image", "catalog"];
  return <div className={`product-page page-enter ${styles.page}`}>
    <Back />
    <header className="page-head"><div>
      <h1>Program 1420 watch</h1>
      <p>F146 · Transits and microlensing · One field per product, up to 1,000 stars each</p>
    </div></header>
    {order.map(kind => <Product key={kind} kind={kind} />)}
  </div>;
}
