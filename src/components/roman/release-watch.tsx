"use client";

import { useState } from "react";
import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { Back, Loading, Metrics, Notices, Problem, dispositions, format, kinds, useRomanRead } from "./shared";
import { RunState } from "./runs";
import type { RomanRun, RomanRunDetail, RomanWatchStatus } from "@/lib/roman-types";
import styles from "./roman.module.css";

function poll(run: RomanRunDetail | RomanWatchStatus) {
  if ("status_only" in run) return 20_000;
  return run.state === "running" || run.state === "queued" ? 5000 : run.watch ? 20_000 : 0;
}

function time(iso?: string | null) {
  return iso ? iso.slice(0, 19).replace("T", " ") + " UTC" : undefined;
}

type Summary = Record<"image" | "catalog", Pick<RomanRun, "state" | "revision" | "progress">>;
const summaryInterval = () => 30_000;

export function WatchSummary() {
  const { data, error } = useRomanRead<Summary>("/watch?summary=1", summaryInterval);
  return <Link href="/roman/watch" className={`${styles.row} ${styles.watch}`} prefetch={false}>
    <strong className={styles.actions}>Program 1420 watch <ArrowRight size={16} aria-hidden /></strong>
    {error ? <span>Status unavailable</span> : data ? <>
      <span className={styles.actions}>Images <RunState run={data.image} /></span>
      <span className={styles.actions}>Catalogs <RunState run={data.catalog} /></span>
    </> : <span>Checking status…</span>}
  </Link>;
}

function Product({ kind }: { kind: "image" | "catalog" }) {
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const path = "/watch?product=" + kind + (revision ? "&revision=" + revision : "");
  const { data: run, error, retry } = useRomanRead<RomanRunDetail | RomanWatchStatus>(path + "&offset=" + offset, poll);
  const link = "/api/roman/watch?product=" + kind + "&revision=" + run?.revision;
  function open(value: number) { setRevision(value); setOffset(0); }
  return <section className={styles.section}>
    <div className={styles.row}>
      <h2>{kind === "image" ? "Calibrated images" : "Detector catalogs"}</h2>
      {run && (revision ? <button className={styles.text} onClick={() => open(0)}>Show latest</button> : <RunState run={run} />)}
    </div>
    <Problem error={error} retry={retry} />
    {!run && !error && <Loading>Checking watch…</Loading>}
    {run && <>
      <Metrics items={{
        "Last archive check": time(run.last_archive_check), "Next check": time(run.next_check),
        "Detector": "config" in run && run.config.ra_deg != null ? run.config.detector : undefined,
        "Exposures": run.counts.exposures, "Stars searched": run.counts.searched,
        "Signals": run.total_results,
      }} />
      {"status_only" in run ? <>
        {run.has_error && <p role="alert">The last check reported an error.</p>}
        {run.revision > 0 && <p>Revision {run.revision} · Evidence is on the watch server.</p>}
      </> : <>
        <p>{run.message}</p>
        {run.error && <p role="alert">{run.error}</p>}
      </>}
      {"results" in run && run.revision > 0 && <>
        <div className={styles.row}>
          <div className={styles.actions}>
            {run.revision > 1 && <button className={styles.text} onClick={() => open(run.revision - 1)}>Previous</button>}
            <strong>Revision {run.revision}</strong>
            {run.revision < run.latest_revision && <button className={styles.text} onClick={() => open(run.revision + 1)}>Next</button>}
          </div>
          <a className={styles.text} href={link + "&file=zip"}>Search ZIP</a>
        </div>
        {run.total_results > 0 && <>
          <div className={styles.tableWrap}><table>
            <thead><tr><th>Star</th><th>Signal</th><th>Assessment</th><th>S/N</th><th>Evidence</th></tr></thead>
            <tbody>{run.results.map(row => {
              const url = link + "&result=" + row.id;
              return <tr key={row.id}>
                <td><a className={styles.text} href={url + "&file=plot"} target="_blank" rel="noreferrer">{row.source_id}</a></td>
                <td>{kinds[row.kind]}</td><td>{row.disposition ? dispositions[row.disposition] : "—"}</td>
                <td>{format(row.snr, 1)}</td><td><a className={styles.text} href={url + "&file=zip"}>Result ZIP</a></td>
              </tr>;
            })}</tbody>
          </table></div>
          {(offset > 0 || run.total_results > 25) && <div className={styles.actions}>
            {offset > 0 && <button className={styles.text} onClick={() => setOffset(0)}>First signals</button>}
            {offset + 25 < run.total_results && <button className={styles.text} onClick={() => setOffset(offset + 25)}>More signals</button>}
          </div>}
        </>}
        <Notices messages={run.warnings} />
      </>}
    </>}
  </section>;
}

export function ReleaseWatch() {
  return <div className={`product-page page-enter ${styles.page}`}>
    <Back />
    <header className="page-head"><div>
      <h1>Program 1420</h1>
      <p>F146 · Transit and microlensing searches · One field per product, up to 1,000 stars each.</p>
    </div></header>
    <Product kind="image" />
    <Product kind="catalog" />
  </div>;
}
