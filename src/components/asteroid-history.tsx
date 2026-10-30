"use client";

import { useEffect, useRef, useState } from "react";
import { readApiResponse, apiErrorMessage } from "@/lib/api-response";
import type { AsteroidReview } from "@/lib/asteroids";
import styles from "./asteroids.module.css";

type ReviewEntry = { job_id: string; track_id: string; date: string; review: AsteroidReview };
type FieldEntry = { job_id: string; index: number; packet_id: string | null; status: string; search: { date: string; ra: number; dec: number } };
type History = { reviews: ReviewEntry[]; fields: FieldEntry[] };
const labels = { keep: "Yes", artifact: "Artifact", unsure: "Unsure", unreviewed: "Undone" };
export function AsteroidHistory({ busy, onReview, onField }: { busy: boolean; onReview: (entry: ReviewEntry) => void; onField: (entry: FieldEntry) => void }) {
  const [history, setHistory] = useState<History | null>(null), [loading, setLoading] = useState(false), [error, setError] = useState("");
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const load = async () => {
    setLoading(true); setError("");
    try {
      const value = await readApiResponse<History>(await fetch("/api/asteroids/history", { cache: "no-store", signal: AbortSignal.timeout(30_000) }), "Could not load history");
      if (mounted.current) setHistory(value);
    } catch (error) { if (mounted.current) setError(apiErrorMessage(error, "Could not load history")); }
    finally { if (mounted.current) setLoading(false); }
  };
  return <details className={styles.history} onToggle={event => { if (event.target === event.currentTarget && event.currentTarget.open) void load(); }}>
    <summary>History</summary>
    {loading ? <p role="status">Loading…</p> : error ? <p role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button></p> : history && <>
      {history.reviews.length > 0 && <section aria-label="Classification history"><h2>Classifications</h2>{history.reviews.map(entry => <div className={styles.historyRow} key={`${entry.job_id}:${entry.track_id}`}>
        <button className="text-button" disabled={busy} onClick={event => { onReview(entry); const details=event.currentTarget.closest("details"); if(details)details.open=false; }} aria-label={`Open classification ${entry.track_id}`}>{entry.date} · {labels[entry.review.decision]}</button>
        <span>{entry.review.observer_code}</span>
        {!!entry.review.history?.length && <details><summary>Changes</summary>{[...entry.review.history, entry.review].map((review, index) => <p key={index}>{labels[review.decision]} · {review.observer_code ?? "Unattributed"} · {review.updated_at.replace("T", " ").replace("Z", " UTC")}</p>)}</details>}
      </div>)}</section>}
      {history.fields.length > 0 && <section aria-label="Field history"><h2>Fields</h2>{history.fields.map(entry => <div className={styles.historyRow} key={`${entry.job_id}:${entry.index}`}>
        <button className="text-button" disabled={busy || !entry.packet_id} onClick={event => { onField(entry); const details=event.currentTarget.closest("details"); if(details)details.open=false; }} title={entry.packet_id ? "Open saved images" : "Images were not retained"}>{entry.search.date} · {entry.search.ra.toFixed(3)}°, {entry.search.dec.toFixed(3)}°</button>
        <span>{entry.status}{!entry.packet_id ? " · Images unavailable" : ""}</span>
      </div>)}</section>}
      {!history.reviews.length && !history.fields.length && <p>No history yet.</p>}
    </>}
  </details>;
}
