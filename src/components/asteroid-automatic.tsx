"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { readApiResponse } from "@/lib/api-response";
import { AsteroidAutopilot, type AutopilotState } from "@/lib/asteroid-autopilot";
import styles from "./asteroids.module.css";

type Tracks = Partial<Record<"unmatched" | "ambiguous" | "unchecked" | "catalog_match", number>>;
export type AutomaticSummary = {
  totals: { fields: number; failed: number; unmatched: number; catalog_match: number; detections: number };
  contributors: { key: string; runtime: "browser" | "native" | null; device_name?: string; fields: number; failed: number; unmatched: number;
    median_seconds: number | null; state: string; seen_at: string | null; current: { date: string; ra: number; dec: number } | null }[];
  recent: { state: string; tracks?: Tracks; reason?: string; recorded_at: string; contributor: string; runtime: string | null;
    search: { date: string; ra: number; dec: number } | null; timing?: { seconds?: number } }[];
  survey: { complete: number; automatic: number; planned: number; candidates_waiting: number };
};

// The search continues across Search, Objects and Runs; leaving the site stops it.
let pilot: AsteroidAutopilot | null = null;
let state: AutopilotState = { running: false, message: "" };
const listeners = new Set<() => void>();
const emit = (next: AutopilotState) => { state = next; for (const listener of listeners) listener(); };
const completions = new Set<() => void>();
function autopilot() {
  pilot ??= new AsteroidAutopilot(emit, () => { for (const done of completions) done(); });
  return pilot;
}
const noop = () => () => {};
const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
const minutes = (seconds: number | null | undefined) => seconds == null ? "" : seconds < 90 ? `${Math.round(seconds)} s` : `${(seconds / 60).toFixed(1)} min`;
const fieldName = (search: { date: string; ra: number; dec: number }) => `${search.date} · RA ${search.ra.toFixed(2)}° · Dec ${search.dec.toFixed(2)}°`;

export function AsteroidAutomatic({ onReview, onReviewable }: { onReview: () => void; onReviewable?: () => void }) {
  const current = useSyncExternalStore(subscribe, () => state, () => state);
  const [summary, setSummary] = useState<AutomaticSummary | null>(null);
  const key = useSyncExternalStore(noop, () => autopilot().key, () => "");
  useEffect(() => {
    let active = true;
    const load = async () => {
      try { const next = await readApiResponse<AutomaticSummary>(await fetch("/api/asteroids/auto", { cache: "no-store" }), "Automatic search"); if (active) setSummary(next); }
      catch { /* Shown again on the next refresh. */ }
    };
    const done = () => { void load(); onReviewable?.(); };
    completions.add(done); void load();
    const timer = setInterval(load, 15_000);
    return () => { active = false; completions.delete(done); clearInterval(timer); };
  }, [onReviewable]);
  const others = summary?.contributors.filter(c => c.key !== key && (c.fields || c.failed || c.current)) ?? [];
  const label = (c: AutomaticSummary["contributors"][number]) => c.runtime === "native" ? `${c.device_name ?? "Computer"} · worker ${Number(c.key.split("-").at(-1)) + 1}` : "Another browser";
  const mine = summary?.contributors.find(c => c.key === key);
  const totals = summary?.totals;
  return <section className={styles.task} aria-label="Search automatically">
    <h2>Search automatically</h2>
    <p>Load, analyze and check public DECam fields continuously. Unmatched tracks enter review.</p>
    <p role="status">{current.running ? current.field ? `${current.message} · ${fieldName(current.field)}` : current.message : current.message || "Off in this browser"}</p>
    {current.error && <p className={styles.error} role="alert">{current.error}{current.reload && <> <button className="text-button" onClick={() => location.reload()}>Reload</button></>}</p>}
    <button className={current.running ? "secondary-button" : "primary-button"} onClick={() => void (current.running ? autopilot().stop() : autopilot().start())}>
      {current.running ? "Stop in this browser" : "Start in this browser"}</button>
    {totals && totals.fields + totals.failed > 0 && <p>{totals.fields} {totals.fields === 1 ? "field" : "fields"} searched · {totals.unmatched} unmatched · {totals.catalog_match} known{totals.failed ? ` · ${totals.failed} unusable` : ""}</p>}
    {mine?.median_seconds != null && <p>This browser: {mine.fields} fields · {minutes(mine.median_seconds)} per field</p>}
    {!!others.length && <ul className={styles.yours} aria-label="Other contributors">{others.map(c => <li key={c.key}>
      {label(c)} · {c.fields} fields{c.median_seconds != null ? ` · ${minutes(c.median_seconds)} per field` : ""}{c.current ? " · Searching" : ""}
    </li>)}</ul>}
    {!!summary?.survey.candidates_waiting && <button className="secondary-button" onClick={onReview}>Review {summary.survey.candidates_waiting} {summary.survey.candidates_waiting === 1 ? "candidate" : "candidates"}</button>}
    {!!summary?.recent.length && <details><summary>Recent fields</summary><ul className={styles.yours}>{summary.recent.slice(0, 10).map(entry => <li key={`${entry.contributor}:${entry.recorded_at}`}>
      {entry.search ? fieldName(entry.search) : "Field"} · {entry.state === "searched" ? `${entry.tracks?.unmatched ?? 0} unmatched, ${entry.tracks?.catalog_match ?? 0} known` : entry.reason ?? "Unusable"}{entry.timing?.seconds ? ` · ${minutes(entry.timing.seconds)}` : ""}
    </li>)}</ul></details>}
    <p>Helper computers start this under Asteroids in the helper.</p>
  </section>;
}
