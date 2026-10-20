"use client";

import { useEffect, useState } from "react";
import { LoaderCircle, RefreshCw } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";

type Review = { required: boolean; revision: string; filter: string; bounds: number[] };

export function LcoFilterRefit({ jobId, previousError }: { jobId: string; previousError?: string | null }) {
  const [review, setReview] = useState<Review | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    const abort = new AbortController();
    fetch(`/api/jobs/${jobId}/refit-filter`, { cache: "no-store", signal: abort.signal })
      .then(response => readApiResponse<Review>(response, "Could not check the filter"))
      .then(setReview).catch(() => { /* Other LCO cameras have no documented correction. */ });
    return () => abort.abort();
  }, [jobId]);
  if (!review?.required) return null;
  async function start() {
    setBusy(true); setError("");
    try {
      await readApiResponse(await fetch(`/api/jobs/${jobId}/refit-filter`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ revision: review!.revision }),
      }), "Could not start the filter refit");
      window.location.reload();
    } catch (reason) { setError(apiErrorMessage(reason, "Could not start the filter refit")); setBusy(false); }
  }
  return <div>
    <p className="field-note">{review.filter}: {review.bounds.join("–")} nm. Refit using saved measurements.</p>
    <button className="secondary-button result-submit" disabled={busy} onClick={() => void start()}>
      {busy ? <LoaderCircle className="spin" /> : <RefreshCw />} {busy ? "Starting refit…" : "Refit with correct filter"}
    </button>
    {(error || previousError) && <p className="submission-state submission-state--error" role="alert">{error || previousError}</p>}
  </div>;
}
