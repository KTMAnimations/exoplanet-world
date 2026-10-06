"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Crosshair, LoaderCircle, SlidersHorizontal } from "lucide-react";
import type { FramePreview } from "@/lib/frames";
import { readApiResponse } from "@/lib/api-response";
import { DetectedSourcesPreview } from "./detected-sources-preview";
import { pixelsForFrame } from "@/lib/fits-display";
import { ComparisonSuggestions, type SuggestedMarker } from "./comparison-suggestions";
import type { Pixel } from "@/lib/reduction-selection";
import { catalogHost, plateSolveActive, solvedTargetPixel, validateAidReference, type CalibrationReport, type CalibratedPreview, type PlateSolution, type PlateSolverName } from "@/lib/reference-aids";

type Reference = { width: number; height: number; reference_file: string; frame_review_revision: string; calibration: CalibrationReport };

export function ReferenceAids({ jobId, reference, planetName, disabled, onPreview, onSolution, target, filterName, onApplySuggestions, onSuggestedMarkers, onApplyTarget, selectedComparisons }: {
  jobId: string; reference: Reference; planetName: string; disabled: boolean;
  onPreview: (preview: FramePreview | null) => void; onSolution: (solution: PlateSolution | null) => void;
  target?: Pixel | null; selectedComparisons?: Pixel[]; filterName?: string; onApplySuggestions?: (pixels: Pixel[]) => void;
  onSuggestedMarkers?: (markers: SuggestedMarker[]) => void;
  onApplyTarget?: (pixel: Pixel) => void;
}) {
  const [calibrated, setCalibrated] = useState<CalibratedPreview | null>(null);
  const [showCalibrated, setShowCalibrated] = useState(false);
  const [calibrating, setCalibrating] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [solution, setSolution] = useState<PlateSolution | null>(null);
  const [starting, setStarting] = useState(false);
  const [solver, setSolver] = useState<PlateSolverName>("auto");
  const [error, setError] = useState("");
  const [statusError, setStatusError] = useState("");
  const [keyError, setKeyError] = useState(false);
  const currentPlanet = useRef(planetName);
  const solveGeneration = useRef(0);
  const restoredPreview = useRef(false);
  const previewKey = `observation-preview:${jobId}:${reference.frame_review_revision}:${reference.reference_file}`;
  const rememberPreview = (value: boolean) => {
    try { localStorage.setItem(previewKey, value ? "calibrated" : "raw"); } catch { /* Storage may be unavailable. */ }
  };
  useLayoutEffect(() => { currentPlanet.current = planetName; }, [planetName]);
  const host = catalogHost(planetName);
  const currentSolution = solution?.planet_name === planetName ? solution : null;
  const solvedTarget = solvedTargetPixel(currentSolution, reference, planetName);
  const targetSelected = !!solvedTarget && target?.[0] === solvedTarget[0] && target?.[1] === solvedTarget[1];
  const active = starting || !!currentSolution && plateSolveActive(currentSolution.state);

  useEffect(() => {
    let choice: string | null = null;
    try { choice = localStorage.getItem(previewKey); } catch { /* Storage may be unavailable. */ }
    if (!choice) return;
    restoredPreview.current = true;
    if (choice !== "calibrated") return;
    const abort = new AbortController();
    void (async () => {
      await Promise.resolve();
      if (abort.signal.aborted) return;
      setCalibrating(true);
      setRestoring(true);
      try {
        const response = await fetch(`/api/jobs/${jobId}/selection/calibrate`, { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reference_file: reference.reference_file, revision: reference.frame_review_revision, calibrated: true }), signal: abort.signal });
        const preview = await readApiResponse<CalibratedPreview>(response, "Could not restore the calibrated preview");
        validateAidReference(preview, reference); pixelsForFrame(preview);
        if (!abort.signal.aborted) { setCalibrated(preview); setShowCalibrated(true); onPreview(preview); }
      } catch (reason) {
        if (!abort.signal.aborted) setError(reason instanceof Error ? reason.message : "Could not restore the calibrated preview.");
      } finally { if (!abort.signal.aborted) { setCalibrating(false); setRestoring(false); } }
    })();
    return () => abort.abort();
  }, [jobId, previewKey, reference, onPreview]);

  useEffect(() => {
    if (starting || !catalogHost(planetName)) return;
    const generation = solveGeneration.current;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const search = new URLSearchParams({ reference_file: reference.reference_file, revision: reference.frame_review_revision, planet_name: planetName });
        const response = await fetch(`/api/jobs/${jobId}/selection/solve?${search}`, { cache: "no-store", signal: abort.signal });
        const next = await readApiResponse<PlateSolution>(response, "Could not check plate-solving status");
        validateAidReference(next, { ...reference, planet_name: planetName });
        if (abort.signal.aborted || generation !== solveGeneration.current) return;
        if (!restoredPreview.current) {
          if (next.state === "succeeded" && next.calibrated) {
            const response = await fetch(`/api/jobs/${jobId}/selection/calibrate`, { method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ reference_file: reference.reference_file, revision: reference.frame_review_revision, calibrated: true }), signal: abort.signal });
            const preview = await readApiResponse<CalibratedPreview>(response, "Could not restore the calibrated preview");
            validateAidReference(preview, reference);
            pixelsForFrame(preview);
            if (abort.signal.aborted || generation !== solveGeneration.current) return;
            setCalibrated(preview); setShowCalibrated(true); onPreview(preview);
          }
          restoredPreview.current = true;
        }
        setStatusError(""); setSolution(next); onSolution(next);
        if (plateSolveActive(next.state)) timer = setTimeout(poll, 3000);
        else if (next.state === "succeeded" && !next.markers?.length && !next.chart_projection_version) timer = setTimeout(poll, 15_000);
      } catch (reason) {
        if (!abort.signal.aborted && generation === solveGeneration.current) { setStatusError(reason instanceof Error ? reason.message : "Could not check plate-solving status."); timer = setTimeout(poll, 6000); }
      }
    };
    void poll();
    return () => { abort.abort(); clearTimeout(timer); };
  }, [jobId, reference, planetName, onSolution, onPreview, starting]);

  const send = async <T,>(aid: string, method: "POST" | "DELETE", body?: unknown): Promise<T> => {
    const search = method === "DELETE" ? `?${new URLSearchParams({ reference_file: reference.reference_file, revision: reference.frame_review_revision, planet_name: planetName })}` : "";
    const response = await fetch(`/api/jobs/${jobId}/selection/${aid}${search}`, { method, headers: { "Content-Type": "application/json" },
      ...(body ? { body: JSON.stringify(body) } : {}), keepalive: aid === "solve" && method === "POST", signal: AbortSignal.timeout(aid === "calibrate" ? 70_000 : 30_000) });
    const result = await readApiResponse<T & Parameters<typeof validateAidReference>[0]>(response, "Could not prepare this image");
    if (aid === "solve" && currentPlanet.current !== planetName) throw new Error("The planet changed. Plate solve again to load its catalog guides.");
    validateAidReference(result, aid === "solve" ? { ...reference, planet_name: planetName } : reference);
    return result;
  };
  const body = { reference_file: reference.reference_file, revision: reference.frame_review_revision, calibrated: showCalibrated };
  const calibrate = async () => {
    setCalibrating(true); setError(""); setKeyError(false);
    try {
      const next = await send<CalibratedPreview>("calibrate", "POST", body);
      pixelsForFrame(next); setCalibrated(next); setShowCalibrated(true); onPreview(next); rememberPreview(true);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not calibrate the preview."); }
    finally { setCalibrating(false); }
  };
  const solve = async () => {
    solveGeneration.current += 1;
    setSolution(null); onSolution(null);
    setStarting(true); setError("");
    try {
      const next = await send<PlateSolution>("solve", "POST", { ...body, planet_name: planetName, solver });
      setSolution(next); onSolution(next);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not start plate solving."); setKeyError(solver !== "astap"); }
    finally { setStarting(false); }
  };
  const stop = async () => {
    setKeyError(false);
    try { const next = await send<PlateSolution>("solve", "DELETE"); setSolution(next); onSolution(next); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not stop plate solving."); }
  };
  const report = calibrated?.calibration ?? reference.calibration;
  const applied = report.applied?.map((step) => `${step[0].toUpperCase()}${step.slice(1)} corrected`).join(" · ");
  return <div className="reference-aids">
    <div className="reference-aid-buttons">
      {!calibrated ? <button className="secondary-button" disabled={disabled || calibrating || !report.available} onClick={calibrate}>{calibrating ? <LoaderCircle className="spin" /> : <SlidersHorizontal />}{restoring ? "Restoring preview…" : calibrating ? "Calibrating…" : "Calibrate preview"}</button>
        : <div className="record-tabs" role="group" aria-label="Reference image calibration"><button disabled={disabled} className={!showCalibrated ? "active" : ""} aria-pressed={!showCalibrated} onClick={() => { setShowCalibrated(false); onPreview(null); rememberPreview(false); }}>Raw</button><button disabled={disabled} className={showCalibrated ? "active" : ""} aria-pressed={showCalibrated} onClick={() => { setShowCalibrated(true); onPreview(calibrated); rememberPreview(true); }}>Calibrated</button></div>}
      <label>Plate solver <select value={solver} disabled={disabled || active} onChange={(event) => setSolver(event.target.value as PlateSolverName)}>
        <option value="auto">Automatic</option><option value="astap" disabled={currentSolution?.astap_configured === false}>ASTAP (server)</option><option value="astrometry.net">Astrometry.net</option>
      </select></label>
      <button className="secondary-button" disabled={disabled || calibrating || active || !host} onClick={solve}>{active ? <LoaderCircle className="spin" /> : <Crosshair />}{active ? "Plate solving…" : currentSolution?.state === "succeeded" ? "Plate solve again" : "Plate solve"}</button>
      {solvedTarget && onApplyTarget && <button className="secondary-button" disabled={disabled || calibrating || active || targetSelected} onClick={() => onApplyTarget(solvedTarget)}><Crosshair />{targetSelected ? "Target selected" : "Use solved target"}</button>}
      {active && <button className="text-button" disabled={disabled} onClick={stop}>Stop</button>}
    </div>
    <p className="reference-aid-note">{showCalibrated ? `${applied}${report.approximate ? " · Temperature mismatch" : ""} · Preview only` : `ZIP: ${report.counts.bias} bias · ${report.counts.dark} dark · ${report.counts.flat} flat`}</p>
    {!host && <p className="reference-aid-note">Enter the full planet name to load catalog guides.</p>}
    {(calibrated || !report.available) && report.warnings.length > 0 && <details className="reference-calibration-details"><summary>Calibration details</summary>{report.warnings.map((warning) => <p key={warning}>{warning}</p>)}</details>}
    {currentSolution?.message && <p className={`reference-solve-status${currentSolution.state === "failed" ? " star-error" : ""}`} role="status">{currentSolution.message}</p>}
    {currentSolution?.detected_sources_image && <DetectedSourcesPreview image={currentSolution.detected_sources_image}
      jobId={currentSolution.detected_sources_job_id} failed={currentSolution.state === "failed"} />}
    {currentSolution?.started_at && <details className="reference-solve-details" open={active}>
      <summary>Plate-solving progress</summary>
      <p className="reference-aid-note">
        {Math.max(0, Math.floor(((currentSolution.last_checked_at ?? currentSolution.started_at) - currentSolution.started_at) / 60))}m {Math.max(0, Math.floor((currentSolution.last_checked_at ?? currentSolution.started_at) - currentSolution.started_at) % 60)}s elapsed at last check
        {currentSolution.submission_id && ` · Submission ${currentSolution.submission_id}`}
        {currentSolution.job_id && ` · Job ${currentSolution.job_id} (${currentSolution.job_status ?? "pending"})`}
      </p>
      {currentSolution.last_checked_at && <p className="reference-aid-note">Last status check: {new Date(currentSolution.last_checked_at * 1000).toLocaleTimeString()}</p>}
      <ol>{currentSolution.progress?.map((entry, index) => <li key={index}><time>{new Date(entry.at * 1000).toLocaleTimeString()}</time> {entry.message}</li>)}</ol>
      {currentSolution.astap_log && <details><summary>ASTAP output before fallback</summary><pre tabIndex={0}>{currentSolution.astap_log}</pre></details>}
      {currentSolution.solver_log ? <><p className="reference-aid-note">{currentSolution.solver === "astap" ? "ASTAP" : "Astrometry.net"} output{currentSolution.log_job_id && ` · Job ${currentSolution.log_job_id}`}{currentSolution.log_updated_at && ` · Updated ${new Date(currentSolution.log_updated_at * 1000).toLocaleTimeString()}`}</p><pre tabIndex={0} aria-label="Plate solver log">{currentSolution.solver_log}</pre></>
        : <p className="reference-aid-note">{currentSolution.solver === "astap" ? "Waiting for ASTAP solver output…" : "Waiting for Astrometry.net to publish solver output. Logs can arrive in batches; percentage complete is unavailable."}</p>}
    </details>}
    {statusError && currentSolution && <p className="reference-solve-status" role="status">Could not refresh plate-solving progress. Reconnecting automatically…</p>}
    {currentSolution?.state === "failed" && currentSolution.solver === "astrometry.net" && <p className="reference-aid-note"><a href="#astrometry-settings">Configure Astrometry.net key</a></p>}
    {error && <p className="star-error" role="alert">{error} {keyError && <a href="#astrometry-settings">Configure Astrometry.net key</a>}</p>}
    {onApplySuggestions && <ComparisonSuggestions jobId={jobId} reference={reference} planetName={planetName} target={target ?? null} selectedComparisons={selectedComparisons} filterName={filterName ?? ""}
      calibrated={showCalibrated} ready={currentSolution?.state === "succeeded" && Boolean(currentSolution.calibrated) === showCalibrated}
      disabled={disabled || calibrating || active} onApply={onApplySuggestions} wcsDigest={currentSolution?.wcs_sha256} onMarkers={onSuggestedMarkers} />}
  </div>;
}
