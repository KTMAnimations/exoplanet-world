"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { readApiResponse } from "@/lib/api-response";
import type { ObservationHistory } from "@/lib/microobservatory";

export function SubmittedObservationHistory() {
  const [history, setHistory] = useState<Omit<ObservationHistory, "files">[] | null>(null);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    void fetch("/api/microobservatory/history", { cache: "no-store", signal: controller.signal })
      .then(response => readApiResponse<{ observations: Omit<ObservationHistory, "files">[] }>(response, "Could not check history"))
      .then(data => { if (!controller.signal.aborted) { setHistory(data.observations); setError(false); } })
      .catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [attempt]);
  return <div className="submitted-history">
    {error ? <p role="status">Could not check your submitted observations. <button className="text-button" onClick={() => setAttempt(value => value + 1)}>Retry</button></p>
      : history === null ? <p role="status">Checking your submitted observations…</p>
        : !history.length ? <p>No observations submitted through this site under this account yet.</p>
          : <details><summary>Your submitted observations ({history.length})</summary><p>Check the target, telescope and date before requesting more data. NASA chooses the checkout dataset; archive imports show matching frames directly.</p>
            <ul>{history.map(item => <li key={item.id}><Link href={`/observations/${item.id}`}>{item.target ?? "Observation"} · {item.observedAt?.slice(0, 10) ?? "Date unavailable"} · {item.telescope ?? "Telescope unavailable"}</Link></li>)}</ul>
          </details>}
    <small>History covers your latest 1,000 runs on this site, including NASA ZIP uploads. Submissions made elsewhere are not checked.</small>
  </div>;
}
