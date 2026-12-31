"use client";

import { useEffect, useState } from "react";
import { readApiResponse } from "@/lib/api-response";
import type { AavsoObservation } from "@/lib/aavso-observations";

export function SubmittedObservationHistory() {
  const [history, setHistory] = useState<AavsoObservation[] | null>(null);
  const [searchUrl, setSearchUrl] = useState("");
  const [error, setError] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    void fetch("/api/microobservatory/history", { cache: "no-store", priority: "low", signal: controller.signal })
      .then(response => readApiResponse<{ observations: AavsoObservation[]; searchUrl:string }>(response, "Could not check history"))
      .then(data => { if (!controller.signal.aborted) { setHistory(data.observations); setSearchUrl(data.searchUrl); setError(false); } })
      .catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [attempt]);
  return <div className="submitted-history">
    {error ? <p role="status">Could not check your submitted observations. <button className="text-button" onClick={() => setAttempt(value => value + 1)}>Retry</button></p>
      : history === null ? <p role="status">Checking your submitted observations…</p>
        : !history.length ? <p>No submissions found in your AAVSO account.</p>
          : <details onToggle={event => setExpanded(event.currentTarget.open)}><summary>Your AAVSO submissions ({history.length})</summary>
            {expanded && <ul>{history.map(item => <li key={item.id}><a href={item.url} target="_blank" rel="noreferrer">{item.target} · {item.observedAt}</a></li>)}</ul>}
            {searchUrl && <a href={searchUrl} target="_blank" rel="noreferrer">View all on AAVSO</a>}
          </details>}
  </div>;
}
