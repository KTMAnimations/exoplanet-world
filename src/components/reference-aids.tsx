"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowUpRight, Crosshair, LoaderCircle, SlidersHorizontal } from "lucide-react";
import type { FramePreview } from "@/lib/frames";
import { readApiResponse } from "@/lib/api-response";
import { DetectedSourcesPreview } from "./detected-sources-preview";
import { pixelsForFrame } from "@/lib/fits-display";
import { catalogHost, plateSolveActive, validateAidReference, type CalibrationReport, type CalibratedPreview, type PlateSolution } from "@/lib/reference-aids";

type Reference = { width: number; height: number; reference_file: string; frame_review_revision: string; calibration: CalibrationReport };

export function ReferenceAids({ jobId, reference, planetName, disabled, onPreview, onSolution }: {
  jobId: string; reference: Reference; planetName: string; disabled: boolean;
  onPreview: (preview: FramePreview | null) => void; onSolution: (solution: PlateSolution | null) => void;
}) {
  const [calibrated, setCalibrated] = useState<CalibratedPreview | null>(null);
  const [showCalibrated, setShowCalibrated] = useState(false);
  const [calibrating, setCalibrating] = useState(false);
  const [solution, setSolution] = useState<PlateSolution | null>(null);
  const [starting, setStarting] = useState(false);
  const [apiKey, setApiKey] = useState("");
  const [error, setError] = useState("");
  const [statusError, setStatusError] = useState("");
  const currentPlanet = useRef(planetName);
  useLayoutEffect(() => { currentPlanet.current = planetName; }, [planetName]);
  const host = catalogHost(planetName);
  const currentSolution = solution?.planet_name === planetName ? solution : null;
  const active = starting || !!currentSolution && plateSolveActive(currentSolution.state);

  useEffect(() => {
    if (!catalogHost(planetName)) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const search = new URLSearchParams({ reference_file: reference.reference_file, revision: reference.frame_review_revision, planet_name: planetName });
        const response = await fetch(`/api/jobs/${jobId}/selection/solve?${search}`, { cache: "no-store", signal: abort.signal });
        const next = await readApiResponse<PlateSolution>(response, "Could not check plate-solving status");
        validateAidReference(next, { ...reference, planet_name: planetName });
        if (abort.signal.aborted) return;
        setStatusError(""); setSolution(next); onSolution(next);
        if (plateSolveActive(next.state)) timer = setTimeout(poll, 3000);
      } catch (reason) {
        if (!abort.signal.aborted) { setStatusError(reason instanceof Error ? reason.message : "Could not check plate-solving status."); timer = setTimeout(poll, 6000); }
      }
    };
    void poll();
    return () => { abort.abort(); clearTimeout(timer); };
  }, [jobId, reference, planetName, onSolution, starting]);

  const send = async <T,>(aid: string, method: "POST" | "DELETE", body?: unknown): Promise<T> => {
    const search = method === "DELETE" ? `?${new URLSearchParams({ reference_file: reference.reference_file, revision: reference.frame_review_revision, planet_name: planetName })}` : "";
    const response = await fetch(`/api/jobs/${jobId}/selection/${aid}${search}`, { method, headers: { "Content-Type": "application/json" },
      ...(body ? { body: JSON.stringify(body) } : {}), signal: AbortSignal.timeout(aid === "calibrate" ? 70_000 : 30_000) });
    const result = await readApiResponse<T & Parameters<typeof validateAidReference>[0]>(response, "Could not prepare this image");
    if (aid === "solve" && currentPlanet.current !== planetName) throw new Error("The planet changed. Plate solve again to load its catalog guides.");
    validateAidReference(result, aid === "solve" ? { ...reference, planet_name: planetName } : reference);
    return result;
  };
  const body = { reference_file: reference.reference_file, revision: reference.frame_review_revision, calibrated: showCalibrated };
  const calibrate = async () => {
    setCalibrating(true); setError("");
    try {
      const next = await send<CalibratedPreview>("calibrate", "POST", body);
      pixelsForFrame(next); setCalibrated(next); setShowCalibrated(true); onPreview(next);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not calibrate the preview."); }
    finally { setCalibrating(false); }
  };
  const solve = async () => {
    setStarting(true); setError("");
    try {
      const next = await send<PlateSolution>("solve", "POST", { ...body, planet_name: planetName, ...(apiKey ? { api_key: apiKey.trim() } : {}) });
      setApiKey(""); setSolution(next); onSolution(next);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not start plate solving."); }
    finally { setStarting(false); }
  };
  const stop = async () => {
    try { const next = await send<PlateSolution>("solve", "DELETE"); setSolution(next); onSolution(next); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Could not stop plate solving."); }
  };
  const report = calibrated?.calibration ?? reference.calibration;
  const applied = report.applied?.map((step) => `${step[0].toUpperCase()}${step.slice(1)} corrected`).join(" · ");
  return <div className="reference-aids">
    <div className="reference-aid-buttons">
      {!calibrated ? <button className="secondary-button" disabled={disabled || calibrating || !report.available} onClick={calibrate}>{calibrating ? <LoaderCircle className="spin" /> : <SlidersHorizontal />}{calibrating ? "Calibrating…" : "Calibrate preview"}</button>
        : <div className="record-tabs" role="group" aria-label="Reference image calibration"><button disabled={disabled} className={!showCalibrated ? "active" : ""} aria-pressed={!showCalibrated} onClick={() => { setShowCalibrated(false); onPreview(null); }}>Raw</button><button disabled={disabled} className={showCalibrated ? "active" : ""} aria-pressed={showCalibrated} onClick={() => { setShowCalibrated(true); onPreview(calibrated); }}>Calibrated</button></div>}
      <button className="secondary-button" disabled={disabled || calibrating || active || !host || !currentSolution || (!currentSolution.configured && !apiKey.trim())} onClick={solve}>{active ? <LoaderCircle className="spin" /> : <Crosshair />}{active ? "Plate solving…" : currentSolution?.state === "succeeded" ? "Plate solve again" : "Plate solve"}</button>
      {active && <button className="text-button" disabled={disabled} onClick={stop}>Stop</button>}
    </div>
    {currentSolution && !currentSolution.configured && <label className="reference-api-key">Astrometry.net API key <input type="password" autoComplete="off" value={apiKey} onChange={(event) => setApiKey(event.target.value)} disabled={disabled || active} /><a href="https://nova.astrometry.net/api_help" target="_blank" rel="noreferrer">Find your key <ArrowUpRight size={12} /></a></label>}
    <p className="reference-aid-note">{showCalibrated ? `${applied}${report.approximate ? " · Temperature mismatch" : ""} · Preview only` : `ZIP: ${report.counts.bias} bias · ${report.counts.dark} dark · ${report.counts.flat} flat`}</p>
    <p className="reference-aid-note">{host ? `Catalog guides for ${host}` : "Enter the full planet name to load catalog guides."}</p>
    {(calibrated || !report.available) && report.warnings.length > 0 && <details className="reference-calibration-details"><summary>Calibration details</summary>{report.warnings.map((warning) => <p key={warning}>{warning}</p>)}<p>Preview only; originals and star coordinates stay unchanged.</p></details>}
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
      {currentSolution.solver_log ? <><p className="reference-aid-note">Solver output · Job {currentSolution.log_job_id}{currentSolution.log_updated_at && ` · Updated ${new Date(currentSolution.log_updated_at * 1000).toLocaleTimeString()}`}</p><pre tabIndex={0} aria-label="Astrometry.net solver log">{currentSolution.solver_log}</pre></>
        : <p className="reference-aid-note">Waiting for Astrometry.net to publish solver output. Logs can arrive in batches; percentage complete is unavailable.</p>}
    </details>}
    {statusError && <p className="reference-solve-status" role="status">{statusError} Reconnecting automatically…</p>}
    {error && <p className="star-error" role="alert">{error}</p>}
  </div>;
}
