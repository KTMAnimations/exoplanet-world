"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Pixel } from "@/lib/reduction-selection";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import type { ReferenceActivity } from "@/lib/reference-aids";

type Result = { state: string; message?: string; completed_frames?: number; total_frames?: number;
  screening?: { retained: Pixel[]; removed: { label: string; pixel: Pixel; reason: string }[]; warnings: string[] };
  warnings?: string[]; alignment_failures?: number;
  stars?: { label: string; measured_frames: number; total_frames: number; relative_frames: number; relative_scatter_percent: number | null;
    median_fwhm: number | null; median_snr: number | null; saturated_frames: number; unknown_saturation_frames: number; relative_flux: (number | null)[] }[];
  points?: { file: string; observed_at: string | null; stars: { error?: string }[] }[] };

export function ComparisonDiagnostics({ jobId, reference, revision, target, comparisons, comparisonLabels = [], excluded, disabled, onActivity, onCull }: {
  jobId: string; reference: string; revision: string; target: Pixel | null; comparisons: Pixel[]; excluded: string[]; disabled: boolean;
  comparisonLabels?: string[]; onActivity?: (activity: ReferenceActivity | null) => void;
  onCull?: (retained: Pixel[]) => void;
}) {
  const selection = JSON.stringify({ reference_file: reference, revision, target, comparisons, excluded_frames: [...excluded].sort() });
  const scope = JSON.stringify({ jobId, reference, revision, target, excluded: [...excluded].sort() });
  const identity = useRef(selection);
  const automaticChecks = useRef(new Set<string>());
  const appliedChecks = useRef(new Set<string>());
  useLayoutEffect(() => { identity.current = selection; }, [selection]);
  const [saved, setSaved] = useState<{ scope: string; identity: string; result: Result; notice?: string } | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState("");
  const valid = !!target && comparisons.length > 0;
  const covered = saved?.scope === scope && comparisons.every(point => (JSON.parse(saved.identity).comparisons as Pixel[]).some(previous => previous[0] === point[0] && previous[1] === point[1]));
  const exact = saved?.scope === scope && saved.identity === selection;
  const current = valid && saved && (exact || covered && (saved.result.state === "queued" || saved.result.state === "solving")) ? saved.result : null;
  const updatingSummary = valid && covered && !exact && saved.result.state === "succeeded";
  const active = valid && (starting || current?.state === "queued" || current?.state === "solving" || !current && !error && !updatingSummary);

  useEffect(() => {
    const screening = current?.screening;
    if (disabled || !exact || current?.state !== "succeeded" || !screening || !onCull
      || !screening.removed.length || !screening.retained.length || identity.current !== selection
      || appliedChecks.current.has(`${scope}:${selection}`)) return;
    // Only apply a nonempty subset of the exact selection that was checked.
    if (screening.retained.length >= comparisons.length || !screening.retained.every(pixel => comparisons.some(point => point[0] === pixel[0] && point[1] === pixel[1]))) return;
    appliedChecks.current.add(`${scope}:${selection}`);
    onCull(screening.retained);
  }, [current, exact, disabled, onCull, selection, scope, comparisons, comparisonLabels]);

  useEffect(() => {
    if (!valid) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const response = await fetch(`/api/jobs/${jobId}/diagnostics?status=true`, { method: "POST", headers: { "Content-Type": "application/json" }, body: selection, cache: "no-store", signal: controller.signal });
        let result = await readApiResponse<Result>(response, "Could not check comparison diagnostics");
        if (controller.signal.aborted || identity.current !== selection) return;
        const checkKey = `${jobId}:${selection}`;
        if (result.state === "idle" && !disabled && !automaticChecks.current.has(checkKey)) {
          automaticChecks.current.add(checkKey);
          const started = await fetch(`/api/jobs/${jobId}/diagnostics`, { method: "POST", headers: { "Content-Type": "application/json" }, body: selection, signal: controller.signal });
          result = await readApiResponse<Result>(started, "Could not check comparisons");
        }
        if (controller.signal.aborted || identity.current !== selection) return;
        setSaved(previous => ({ scope, identity: selection, result, notice: removalNotice(result) ?? (previous?.scope === scope ? previous.notice : undefined) })); setError("");
        if (["queued", "solving"].includes(result.state)) timer = setTimeout(poll, 3000);
      } catch (reason) {
        if (!controller.signal.aborted) { setError(apiErrorMessage(reason, "Could not check comparisons")); timer = setTimeout(poll, 6000); }
      }
    };
    timer = setTimeout(() => { void poll(); }, 500);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [jobId, scope, selection, valid, starting, disabled]);

  const run = async () => {
    setStarting(true); setError("");
    try {
      const response = await fetch(`/api/jobs/${jobId}/diagnostics`, { method: "POST", headers: { "Content-Type": "application/json" }, body: selection, signal: AbortSignal.timeout(30_000) });
      const result = await readApiResponse<Result>(response, "Could not check comparisons");
      if (identity.current === selection) setSaved(previous => ({ scope, identity: selection, result, notice: removalNotice(result) ?? (previous?.scope === scope ? previous.notice : undefined) }));
    } catch (reason) {
      if (identity.current === selection) setError(apiErrorMessage(reason, "Could not check comparisons"));
    } finally { setStarting(false); }
  };
  const stop = async () => {
    automaticChecks.current.add(`${jobId}:${selection}`);
    setStarting(true);
    try {
      const response = await fetch(`/api/jobs/${jobId}/diagnostics?stop=true`, { method: "POST", headers: { "Content-Type": "application/json" }, body: selection, signal: AbortSignal.timeout(30_000) });
      const result = await readApiResponse<Result>(response, "Could not stop comparison check");
      if (identity.current === selection) { setSaved({ scope, identity: selection, result }); setError(""); }
    } catch (reason) {
      if (identity.current === selection) setError(apiErrorMessage(reason, "Could not stop comparison check"));
    } finally { setStarting(false); }
  };
  const completed = current?.completed_frames, total = current?.total_frames;
  useEffect(() => {
    onActivity?.(active ? { message: "Checking comparison stars across frames…", completed, total } : null);
  }, [onActivity, active, completed, total]);
  useEffect(() => () => onActivity?.(null), [onActivity]);
  const issues = current?.points?.flatMap((point) => point.stars.flatMap((star, index) => star.error
    ? [{ file: point.file, label: comparisonLabels[index] ?? `C${index + 1}`, error: star.error }]
    : [])) ?? [];
  return <section className="comparison-diagnostics" aria-label="Comparison-star diagnostics">
    <div className="comparison-diagnostics-header">
      <h3>Across frames</h3>
      <button className="secondary-button" aria-label={`${active ? "Checking" : current?.state === "succeeded" ? "Recheck" : "Check"} comparisons across frames`} disabled={disabled || !valid || active || updatingSummary} onClick={run}>{active ? "Checking…" : updatingSummary ? "Updating…" : current?.state === "succeeded" ? "Recheck" : "Check"}</button>
      {active && <button data-review-ui className="text-button" disabled={disabled || starting} onClick={() => void stop()}>Stop</button>}
    </div>
    <p className="review-help">Clear measurement and saturation failures are removed automatically. The best available candidate remains if every star fails. Raw relative scatter is informational; EXOTIC chooses the final fit.</p>
    {saved?.scope === scope && saved.notice && <p className="comparison-diagnostics-warning" role="status">{saved.notice}</p>}
    {updatingSummary && valid && <p className="review-help" role="status">Updating the summary from saved measurements…</p>}
    {current?.message && current.state !== "succeeded" && <p className="review-help" role="status">{current.message}</p>}
    {current?.state === "succeeded" && <>
      {current.screening?.warnings.map(warning => <p className="comparison-diagnostics-warning" key={warning}>{warning.replace(/\bC(\d+)\b/g, (label, number) => comparisonLabels[Number(number) - 1] ?? label)}</p>)}
      <div className="comparison-diagnostics-table"><table aria-label="Selected comparison measurements">
        <thead><tr><th scope="col">Star</th><th scope="col">Frames</th><th scope="col">Relative scatter</th></tr></thead>
        <tbody>{current.stars?.map((star, index) => <tr key={star.label}>
          <th scope="row">{comparisonLabels[index] ?? star.label}</th>
          <td>{star.measured_frames}/{star.total_frames}</td>
          <td>{star.relative_scatter_percent === null ? "—" : `${star.relative_scatter_percent.toFixed(2)}%`}</td>
        </tr>)}</tbody>
      </table></div>
      {current.stars?.map((star, index) => star.saturated_frames > 0 && <p className="comparison-diagnostics-warning" key={star.label}>
        {comparisonLabels[index] ?? star.label}: saturation flagged in {star.saturated_frames} {star.saturated_frames === 1 ? "frame" : "frames"}.
      </p>)}
      {!!current.alignment_failures && <p className="comparison-diagnostics-warning">Tracking failed in {current.alignment_failures} {current.alignment_failures === 1 ? "frame" : "frames"}.</p>}
      {current.warnings?.filter((warning) => !warning.startsWith("Diagnostics use fixed apertures") && !warning.startsWith("Relative scatter compares each star")).map((warning) => <p className="review-help" key={warning}>{warning}</p>)}
      <details className="comparison-diagnostics-details"><summary>Measurement details</summary>
        {current.stars?.map((star, index) => <div className="comparison-diagnostics-star" key={star.label}>
          <h4>{comparisonLabels[index] ?? star.label}</h4>
          <dl>
            <div><dt>FWHM</dt><dd>{star.median_fwhm === null ? "—" : `${star.median_fwhm.toFixed(2)} px`}</dd></div>
            <div><dt>Estimated SNR</dt><dd>{star.median_snr?.toFixed(1) ?? "—"}</dd></div>
            <div><dt>Relative measurements</dt><dd>{star.relative_frames}</dd></div>
            <div><dt>Saturation flags</dt><dd>{star.saturated_frames}{star.unknown_saturation_frames > 0 && <small>Limit unknown in {star.unknown_saturation_frames} frames</small>}</dd></div>
          </dl>
        </div>)}
      </details>
      <details className="comparison-diagnostics-details comparison-diagnostics-issues"><summary>Frame issues · {issues.length}</summary>{issues.length ? <ul>{issues.map((issue) => <li key={`${issue.file}:${issue.label}`}><strong>{issue.label}</strong>: {issue.error}<small>{issue.file}</small></li>)}</ul> : <p className="review-help">No frame measurement issues.</p>}</details>
    </>}
    {error && <p className="star-error" role="alert">{error}</p>}
  </section>;
}

function removalNotice(result: Result) {
  const screening = result.state === "succeeded" && result.screening;
  return screening && screening.removed.length && screening.retained.length
    ? `Automatic selection: removed ${screening.removed.map(star => `${star.label} (X ${star.pixel[0]}, Y ${star.pixel[1]}): ${star.reason}`).join("; ")}. Kept ${screening.retained.length} comparison${screening.retained.length === 1 ? "" : "s"}.`
    : undefined;
}
