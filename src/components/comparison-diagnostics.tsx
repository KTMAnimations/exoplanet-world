"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Pixel } from "@/lib/reduction-selection";
import { readApiResponse } from "@/lib/api-response";
import type { ReferenceActivity } from "@/lib/reference-aids";

type Result = { state: string; message?: string; completed_frames?: number; total_frames?: number;
  warnings?: string[]; alignment_failures?: number;
  stars?: { label: string; measured_frames: number; total_frames: number; relative_frames: number; relative_scatter_percent: number | null;
    median_fwhm: number | null; median_snr: number | null; saturated_frames: number; unknown_saturation_frames: number; relative_flux: (number | null)[] }[];
  points?: { file: string; observed_at: string | null; stars: { error?: string }[] }[] };

export function ComparisonDiagnostics({ jobId, reference, revision, target, comparisons, comparisonLabels = [], excluded, disabled, onActivity }: {
  jobId: string; reference: string; revision: string; target: Pixel | null; comparisons: Pixel[]; excluded: string[]; disabled: boolean;
  comparisonLabels?: string[]; onActivity?: (activity: ReferenceActivity | null) => void;
}) {
  const selection = JSON.stringify({ reference_file: reference, revision, target, comparisons, excluded_frames: [...excluded].sort() });
  const identity = useRef(selection);
  useLayoutEffect(() => { identity.current = selection; }, [selection]);
  const [saved, setSaved] = useState<{ identity: string; result: Result } | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState("");
  const current = saved?.identity === selection ? saved.result : null;
  const active = starting || current?.state === "queued" || current?.state === "solving";
  const valid = !!target && comparisons.length > 0;

  useEffect(() => {
    if (!valid) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const response = await fetch(`/api/jobs/${jobId}/diagnostics?status=true`, { method: "POST", headers: { "Content-Type": "application/json" }, body: selection, cache: "no-store", signal: controller.signal });
        const result = await readApiResponse<Result>(response, "Could not check comparison diagnostics");
        if (controller.signal.aborted || identity.current !== selection) return;
        setSaved({ identity: selection, result }); setError("");
        if (["queued", "solving"].includes(result.state)) timer = setTimeout(poll, 3000);
      } catch (reason) {
        if (!controller.signal.aborted) { setError(reason instanceof Error ? reason.message : "Could not check comparisons."); timer = setTimeout(poll, 6000); }
      }
    };
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [jobId, selection, valid, starting]);

  const run = async () => {
    setStarting(true); setError("");
    try {
      const response = await fetch(`/api/jobs/${jobId}/diagnostics`, { method: "POST", headers: { "Content-Type": "application/json" }, body: selection, signal: AbortSignal.timeout(30_000) });
      const result = await readApiResponse<Result>(response, "Could not check comparisons");
      if (identity.current === selection) setSaved({ identity: selection, result });
    } catch (reason) {
      if (identity.current === selection) setError(reason instanceof Error ? reason.message : "Could not check comparisons.");
    } finally { setStarting(false); }
  };
  const completed = current?.completed_frames, total = current?.total_frames;
  useEffect(() => {
    onActivity?.(active ? { message: "Checking comparison stars across frames…", completed, total } : null);
  }, [onActivity, active, completed, total]);
  useEffect(() => () => onActivity?.(null), [onActivity]);
  return <section className="comparison-diagnostics" aria-label="Comparison-star diagnostics">
    <h3>Check comparisons across frames</h3>
    <button className="secondary-button" disabled={disabled || !valid || active} onClick={run}>{active ? "Checking comparisons…" : "Check selected comparisons"}</button>
    {current?.message && <p className="review-help" role="status">{current.message}</p>}
    {current?.state === "succeeded" && <>
      <div className="comparison-diagnostics-table"><table><caption>Selected comparison measurements</caption><thead><tr><th>Star</th><th>Measured frames</th><th>Relative scatter</th><th>FWHM</th><th>Estimated SNR</th><th>Saturation flags</th></tr></thead><tbody>{current.stars?.map((star, index) => <tr key={star.label}><th>{comparisonLabels[index] ?? star.label}</th><td>{star.measured_frames}/{star.total_frames}</td><td>{star.relative_scatter_percent === null ? "Unavailable" : `${star.relative_scatter_percent.toFixed(2)}%`}<small> · {star.relative_frames} relative measurements</small></td><td>{star.median_fwhm?.toFixed(2) ?? "—"} px</td><td>{star.median_snr?.toFixed(1) ?? "—"}</td><td>{star.saturated_frames}{star.unknown_saturation_frames > 0 && <small> · limit unknown on {star.unknown_saturation_frames}</small>}</td></tr>)}</tbody></table></div>
      {!!current.alignment_failures && <p className="review-help">Field tracking failed on {current.alignment_failures} frames. Those frames have no measured comparison flux.</p>}
      {current.warnings?.filter((warning) => !warning.startsWith("Diagnostics use fixed apertures") && !warning.startsWith("Relative scatter compares each star")).map((warning) => <p className="review-help" key={warning}>{warning}</p>)}
      <details><summary>Frame-by-frame measurement issues</summary><ul>{current.points?.flatMap((point) => point.stars.map((star, index) => star.error ? <li key={`${point.file}:${index}`}>{point.file} · {comparisonLabels[index] ?? `C${index+1}`}: {star.error}</li> : null))}</ul></details>
    </>}
    {error && <p className="star-error" role="alert">{error}</p>}
  </section>;
}
