"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ArrowDown, ArrowUpRight, ChevronsUpDown, LoaderCircle } from "lucide-react";
import { rankObservers, type Leaderboard, type Metric, type Period } from "@/lib/leaderboard";
import styles from "./observer-leaderboard.module.css";

const metrics: [Metric, string][] = [["submissions", "Submissions"], ["planets", "Unique planets"], ["frames", "Frames processed"]];
const periods: [Period, string][] = [["week", "This week"], ["month", "This month"], ["year", "This year"], ["all", "All time"]];
const number = new Intl.NumberFormat("en-US");
const count = (value: number, noun: string) => `${number.format(value)} ${noun}${value === 1 ? "" : "s"}`;

export function ObserverLeaderboard({ ownCode }: { ownCode?: string | null }) {
  const [data, setData] = useState<Leaderboard>();
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [metric, setMetric] = useState<Metric>("submissions");
  const [period, setPeriod] = useState<Period>("all");
  useEffect(() => {
    const controller = new AbortController();
    void fetch("/api/gallery?view=leaderboard", { cache: "no-store", signal: controller.signal })
      .then(async response => {
        if (!response.ok) throw new Error("Leaderboard unavailable");
        const result: Leaderboard = await response.json();
        if (!controller.signal.aborted) setData(result);
      })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [attempt]);

  const retry = <button className="text-button" onClick={() => {
    setFailed(false);
    setData(undefined);
    setAttempt(value => value + 1);
  }}>Try again</button>;
  if (failed) return <p role="alert">Could not load the leaderboard. {retry}</p>;
  if (!data) return <section className="records-empty records-empty--message" aria-busy="true">
    <strong role="status"><LoaderCircle className="spin" /> Loading leaderboard</strong>
  </section>;

  const rows = rankObservers(data.periods[period], metric);
  const highest = rows[0]?.[metric] ?? 0;
  const submitted = rows.reduce((sum, row) => sum + row.submissions, 0);
  const incomplete = rows.some(row => row.missingFrames > 0);
  return <section className={styles.board} aria-label="Observer rankings">
    {data.partial && <p role="alert">Some submissions could not be verified. Rankings may be incomplete. {retry}</p>}
    {data.stale && <p role="status">Showing the last verified rankings from {new Date(data.asOf).toLocaleString()}. {retry}</p>}
    <div className={styles.toolbar}>
      <span aria-live="polite">{count(submitted, "submission")} · {count(rows.length, "observer")}</span>
      <select aria-label="Submission period" value={period} onChange={event => setPeriod(event.target.value as Period)}>
        {periods.map(([value, label]) => <option value={value} key={value}>{label}</option>)}
      </select>
    </div>
    {!rows.length ? <p className={styles.empty} role="status">No verified submissions for this period.</p> :
      <div className={styles.frame}>
        <table>
          <caption className="sr-only">Observers ranked by {metrics.find(([key]) => key === metric)?.[1]}</caption>
          <thead><tr>
            <th scope="col">Rank</th><th scope="col">Observer</th>
            {metrics.map(([key, label]) => <th key={key} scope="col" aria-sort={metric === key ? "descending" : undefined}>
              <button onClick={() => setMetric(key)} aria-label={`Rank by ${label.toLowerCase()}`}>
                <span>{label}</span>{metric === key ? <ArrowDown aria-hidden /> : <ChevronsUpDown aria-hidden />}
              </button>
            </th>)}
          </tr></thead>
          <tbody>{rows.map(row => {
            const own = row.observer === ownCode?.toUpperCase();
            return <tr key={row.observer} className={own ? styles.own : undefined}>
              <td><span className={styles.rank} data-rank={row.rank}>{row.rank ?? "—"}</span></td>
              <th scope="row">
                <Link prefetch={false} href={`/gallery?observer=${encodeURIComponent(row.observer)}`}
                  aria-label={`View light curves by ${row.observer}`}>{row.observer}<ArrowUpRight aria-hidden /></Link>
                {own && <small>You</small>}
              </th>
              {metrics.map(([key]) => {
                const value = row[key];
                return <td key={key} className={key === metric ? styles.active : undefined}>
                  {value === null ? "—" : number.format(value)}
                  {key === "frames" && value !== null && row.missingFrames > 0 && <span title="Partial frame count">+</span>}
                  {key === metric && value !== null && highest > 0 && <span className={styles.track} aria-hidden>
                    <span style={{ width: `${100 * value / highest}%` }} />
                  </span>}
                </td>;
              })}
            </tr>;
          })}</tbody>
        </table>
      </div>}
    <div className={styles.notes}>
      {incomplete && <p>Frame totals marked + are partial. A dash means no frame count is available.</p>}
      {period !== "all" && <p>Periods use submission dates in UTC.{period === "week" && " Weeks start on Monday."}
        {data.undated > 0 && ` Only all-time totals include the ${count(data.undated, "submission")} without a submission date.`}</p>}
    </div>
  </section>;
}
