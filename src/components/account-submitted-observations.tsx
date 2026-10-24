"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ArrowRight, ArrowUpRight, LoaderCircle, RefreshCw } from "lucide-react";
import type { JobRecord } from "@/lib/jobs";
import type { AavsoObservation } from "@/lib/aavso-observations";
import { readApiResponse } from "@/lib/api-response";
import { submittedObservations } from "@/lib/submitted-observations";
import { CitisensSource, CitisensStatus, useCitisens } from "@/components/citisens-status";

export function AccountSubmittedObservations({ jobs }: { jobs: JobRecord[] }) {
  const [history, setHistory] = useState<AavsoObservation[]>([]);
  const [searchUrl, setSearchUrl] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    void fetch("/api/microobservatory/history", { cache: "no-store", signal: controller.signal })
      .then(response => readApiResponse<{ observations: AavsoObservation[]; searchUrl: string }>(response, "Could not check AAVSO history"))
      .then(data => { if (!controller.signal.aborted) { setHistory(data.observations); setSearchUrl(data.searchUrl); setError(false); } })
      .catch(() => { if (!controller.signal.aborted) setError(true); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [attempt]);
  const refresh = () => { setLoading(true); setAttempt(value => value + 1); };
  useEffect(() => {
    const onFocus = () => { setLoading(true); setAttempt(value => value + 1); };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, []);
  const rows = submittedObservations(jobs, history);
  const citisens = useCitisens(rows.map(row => row.receiptUrl));
  return <>
    <p className="citisens-source">Your AAVSO submissions, including observations submitted outside this workspace. Dates show when the observations were taken.</p>
    <div className="submission-history-actions"><button className="text-button" disabled={loading} onClick={refresh}>{loading ? <LoaderCircle className="spin" size={15} /> : <RefreshCw size={15} />} {loading ? "Checking AAVSO…" : "Refresh submissions"}</button>{searchUrl && <a className="text-button" href={searchUrl} target="_blank" rel="noreferrer">View all on AAVSO <ArrowUpRight size={15} /></a>}</div>
    {error && <p role="status">Could not refresh your AAVSO history. Saved observations are still shown. Use Refresh submissions to try again.</p>}
    {rows.length > 0 && <CitisensSource {...citisens} />}
    {!rows.length ? <section className="records-empty records-empty--message"><strong>{loading ? "Loading AAVSO submissions…" : error ? "AAVSO history is temporarily unavailable" : "No submitted observations found in your AAVSO account"}</strong></section>
      : <section className="observation-list" aria-label="Submitted observations">{rows.map(row => {
        const content = <><span className="job-state job-state--succeeded">submitted</span><div><strong>{row.target}</strong><small>{row.job ? row.job.telescope ?? "Saved reduction" : "AAVSO record"}</small><CitisensStatus receiptUrl={row.receiptUrl} snapshot={citisens.snapshot} link={false} /></div><span>{row.job?.frameCount ? `${row.job.frameCount} ${row.job.sourceName.toLowerCase().endsWith(".txt") ? "measurements" : "frames"}` : ""}</span>{row.observedAt ? <time dateTime={row.observedAt}>{row.observedAt.slice(0, 10)}</time> : <span>—</span>}{row.job ? <ArrowRight /> : <ArrowUpRight />}</>;
        return row.job ? <Link key={row.id} className="observation-row" href={`/observations/${encodeURIComponent(row.job.id)}`}>{content}</Link>
          : <a key={row.id} className="observation-row" href={row.receiptUrl} target="_blank" rel="noreferrer" aria-label={`${row.target}, ${row.observedAt}, view AAVSO record in a new tab`}>{content}</a>;
      })}</section>}
  </>;
}
