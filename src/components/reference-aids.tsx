"use client";

import { useObservationFetch } from "@/lib/execution-context";

import Link from "next/link";
import { useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ExecutionContext } from "@/lib/execution-context";
import { Crosshair, LoaderCircle, SlidersHorizontal } from "lucide-react";
import type { FramePreview } from "@/lib/frames";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { DetectedSourcesPreview } from "./detected-sources-preview";
import { pixelsForFrame } from "@/lib/fits-display";
import { backgroundTimeout } from "@/lib/background-timer";
import { useSpreadFrames } from "@/lib/star-check-frames";
import { ComparisonSuggestions, type SuggestedMarker, type SuggestionRequest } from "./comparison-suggestions";
import type { Pixel } from "@/lib/reduction-selection";
import { catalogHost, needsAstrometryKey, plateSolutionMessage, plateSolveActive, solvedTargetPixel, validateAidReference, type CalibrationReport, type CalibratedPreview, type PlateSolution, type PlateSolverName, type ReferenceActivity } from "@/lib/reference-aids";

type Reference = { width: number; height: number; reference_file: string; frame_review_revision: string; calibration: CalibrationReport };
type ActionError = { action: "calibrate" | "solve" | "stop" | "catalog"; message: string };

function checkPreview(preview: CalibratedPreview, reference: Reference, compact: boolean) {
  //solve coordinates always use source pixels
  validateAidReference(compact && preview.resolution === "preview"
    ? { ...preview, width: preview.source_width ?? 0, height: preview.source_height ?? 0 } : preview, reference);
  pixelsForFrame(preview);
}

export function ReferenceAids({ jobId, reference, planetName, disabled, auto = false, autoStart = false, preparingDuringReview = false, suggestDuringReview = false, compactPreview = false, excludedFrames, pixelScale, preparedPreview, onPreview, onSolution, target, filterName, onApplySuggestions, onSuggestedMarkers, onApplyTarget, selectedComparisons, comparisonLabels, onRemoveComparison, onActivity, visibleGuideCount }: {
  jobId: string; reference: Reference; planetName: string; disabled: boolean;
  //auto mode is reviewing this observation
  auto?: boolean;
  compactPreview?: boolean;
  autoStart?: boolean; preparingDuringReview?: boolean; suggestDuringReview?: boolean; pixelScale?: number | null;
  excludedFrames?: string[];
  preparedPreview?: CalibratedPreview | null;
  onPreview: (preview: FramePreview | null) => void; onSolution: (solution: PlateSolution | null) => void;
  target?: Pixel | null; selectedComparisons?: Pixel[]; filterName?: string; onApplySuggestions?: (pixels: Pixel[]) => void;
  onSuggestedMarkers?: (markers: SuggestedMarker[]) => void;
  onApplyTarget?: (pixel: Pixel) => void; visibleGuideCount?: number;
  comparisonLabels?: string[]; onRemoveComparison?: (pixel: Pixel) => void;
  onActivity?: (activity: ReferenceActivity | null) => void;
}) {
  const fetch = useObservationFetch();
  const { spreadFrames } = useSpreadFrames(auto);
  const browser = useContext(ExecutionContext) === "browser";
  const automaticIoo = browser && auto && reference.width === 2048 && reference.height === 2056;
  const automaticSoi = browser && auto && reference.width === 2048 && reference.height === 2028
    && reference.reference_file.startsWith("science/noirlab-");
  const automaticLco = browser && auto && /^science\/[A-Za-z0-9-]+-e91\.fits\.fz$/i.test(reference.reference_file);
  const warmComparisons = browser && auto && !selectedComparisons?.length;
  const lightweightStatus = browser && preparingDuringReview && !suggestDuringReview;
  const [calibrated, setCalibrated] = useState<CalibratedPreview | null>(null);
  const [showCalibrated, setShowCalibrated] = useState(false);
  const [calibrating, setCalibrating] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [solution, setSolution] = useState<PlateSolution | null>(null);
  const [starting, setStarting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [solver, setSolver] = useState<PlateSolverName>("auto");
  const [error, setError] = useState<ActionError | null>(null);
  const [statusError, setStatusError] = useState("");
  const [keyError, setKeyError] = useState(false);
  const [statusAttempts, setStatusAttempts] = useState(0);
  const [retryVersion, setRetryVersion] = useState(0);
  const [catalogStarting, setCatalogStarting] = useState(false);
  const [suggestionRequest, setSuggestionRequest] = useState<SuggestionRequest | null>(null);
  const [suggestionActivity, setSuggestionActivity] = useState<ReferenceActivity | null>(null);
  const automaticAttempt = useRef<string | null>(null);
  const catalogRetried = useRef<string | null>(null);
  const earlyRequest = useRef<AbortController | null>(null);
  const currentPlanet = useRef(planetName);
  const solveGeneration = useRef(0);
  const restoredPreview = useRef(false);
  const restoredCalibrationKey = useRef<string | null>(null);
  const calibrationSettled = useRef(false);
  const calibrationAvailable = reference.calibration.available || !!reference.calibration.existing_calibration
    || !!preparedPreview?.calibration.existing_calibration;
  const previewKey = `observation-preview:${jobId}:${reference.frame_review_revision}:${reference.reference_file}`;
  const rememberPreview = (value: boolean) => {
    try { localStorage.setItem(previewKey, value ? "calibrated" : "raw"); } catch { /*storage may be unavailable*/ }
  };
  useLayoutEffect(() => {
    if (currentPlanet.current !== planetName) setStarting(false);
    currentPlanet.current = planetName;
  }, [planetName]);
  useLayoutEffect(() => () => {
    solveGeneration.current++;
    earlyRequest.current?.abort();
  }, [jobId, reference.reference_file, reference.frame_review_revision, planetName]);
  const host = catalogHost(planetName);
  const currentSolution = solution?.planet_name === planetName ? solution : null;
  //calibration keeps pixels so solution stays valid
  const otherVersion = !!currentSolution && Boolean(currentSolution.calibrated) !== showCalibrated;
  const reusable = otherVersion && currentSolution?.state === "succeeded" && currentSolution.geometry_preserved === true;
  const solvedTarget = currentSolution && (!otherVersion || reusable) ? solvedTargetPixel(currentSolution, reference, planetName) : null;
  const adoptedTargets = useRef(new Set<string>());
  const solvedX = solvedTarget?.[0], solvedY = solvedTarget?.[1];
  const targetX = target?.[0], targetY = target?.[1];

  const remoteActive = !!currentSolution && plateSolveActive(currentSolution.state);
  const active = starting || stopping || remoteActive && statusAttempts < 6;
  const solveMessage = currentSolution?.state === "failed" ? apiErrorMessage(new Error(currentSolution.message), "Plate solving failed")
    : currentSolution ? plateSolutionMessage(currentSolution, showCalibrated, visibleGuideCount ?? currentSolution.markers?.length ?? 0) : "";

  useEffect(() => {
    //saved choice cannot add missing calibration frames
    if (!calibrationAvailable) {
      restoredPreview.current = true;
      calibrationSettled.current = true;
      return;
    }
    let choice: string | null = null;
    try { choice = localStorage.getItem(previewKey); } catch { /*storage may be unavailable*/ }
    const automatic = !choice && autoStart && !disabled;
    if (!choice && !automatic) { calibrationSettled.current = true; return; }
    restoredPreview.current = true;
    if (choice === "raw") { calibrationSettled.current = true; return; }
    if (restoredCalibrationKey.current === previewKey) { calibrationSettled.current = true; return; }
    calibrationSettled.current = false;
    const abort = new AbortController();
    void (async () => {
      await Promise.resolve();
      if (abort.signal.aborted) return;
      setCalibrating(true);
      setRestoring(!automatic);
      try {
        if (preparedPreview) {
          checkPreview(preparedPreview, reference, compactPreview);
          restoredCalibrationKey.current = previewKey;
          setCalibrated(preparedPreview); setShowCalibrated(true); onPreview(preparedPreview);
          setError(current => current?.action === "calibrate" ? null : current);
          try { localStorage.setItem(previewKey, "calibrated"); } catch { /*storage may be unavailable*/ }
          return;
        }
        const response = await fetch(`/api/jobs/${jobId}/selection/calibrate`, { method: "POST", priority: "low", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reference_file: reference.reference_file, revision: reference.frame_review_revision, calibrated: true,
            ...(compactPreview ? { resolution: "preview" } : {}) }), signal: AbortSignal.any([abort.signal, AbortSignal.timeout(70_000)]) });
        const preview = await readApiResponse<CalibratedPreview>(response, "Could not restore the calibrated preview");
        checkPreview(preview, reference, compactPreview);
        if (!abort.signal.aborted) { restoredCalibrationKey.current = previewKey; setCalibrated(preview); setShowCalibrated(true); onPreview(preview);
          setError(current => current?.action === "calibrate" ? null : current);
          try { localStorage.setItem(previewKey, "calibrated"); } catch { /*storage may be unavailable*/ }
        }
      } catch (reason) {
        if (!abort.signal.aborted) setError({ action: "calibrate", message: apiErrorMessage(reason, "Could not restore the calibrated preview") });
      } finally { if (!abort.signal.aborted) { calibrationSettled.current = true; setCalibrating(false); setRestoring(false); } }
    })();
    return () => abort.abort();
  }, [fetch, jobId, previewKey, reference, onPreview, autoStart, disabled, preparedPreview, calibrationAvailable, compactPreview]);

  useEffect(() => {
    if (stopping || starting && !browser || !catalogHost(planetName)) return;
    const generation = solveGeneration.current;
    const abort = new AbortController();
    let cancelPoll: (() => void) | undefined;
    let failures = 0;
    const poll = async () => {
      try {
        const search = new URLSearchParams({ reference_file: reference.reference_file, revision: reference.frame_review_revision, planet_name: planetName,
          ...(browser ? { calibrated: String(showCalibrated) } : {}), ...(lightweightStatus ? { background: "true" } : {}),
          ...(automaticIoo ? { automatic_ioo: "true" } : {}), ...(automaticSoi ? { automatic_soi: "true" } : {}),
          ...(automaticLco ? { automatic_lco: "true" } : {}), ...(warmComparisons ? { warm_comparisons: "true" } : {}) });
        const response = await fetch(`/api/jobs/${jobId}/selection/solve?${search}`, { cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(browser ? 90_000 : 20_000)]) });
        const next = await readApiResponse<PlateSolution>(response, "Could not check plate-solving status");
        validateAidReference(next, { ...reference, planet_name: planetName });
        if (abort.signal.aborted || generation !== solveGeneration.current) return;
        failures = 0; setStatusAttempts(0); setStatusError(""); setSolution(next); onSolution(next);
        //clear only errors that status proves recovered
        setError(current => current && (
          current.action === "solve" && (plateSolveActive(next.state) || next.state === "succeeded" && next.solver !== "header")
          || current.action === "stop" && !plateSolveActive(next.state)
          || current.action === "catalog" && next.catalog_state === "ready"
        ) ? null : current);
        if (!restoredPreview.current) {
          restoredPreview.current = true;
          if (calibrationAvailable && next.state === "succeeded" && next.calibrated) {
            void (async () => {
              try {
              const response = await fetch(`/api/jobs/${jobId}/selection/calibrate`, { method: "POST", priority: "low", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ reference_file: reference.reference_file, revision: reference.frame_review_revision, calibrated: true,
                  ...(compactPreview ? { resolution: "preview" } : {}) }), signal: AbortSignal.any([abort.signal, AbortSignal.timeout(70_000)]) });
              const preview = await readApiResponse<CalibratedPreview>(response, "Could not restore the calibrated preview");
              checkPreview(preview, reference, compactPreview);
              if (abort.signal.aborted || generation !== solveGeneration.current) return;
              setCalibrated(preview); setShowCalibrated(true); onPreview(preview);
              setError(current => current?.action === "calibrate" ? null : current);
              } catch (reason) {
                if (!abort.signal.aborted) setError({ action: "calibrate", message: apiErrorMessage(reason, "Could not restore the calibrated preview") });
              }
            })();
          }
        }
        if (starting || plateSolveActive(next.state) || next.catalog_state === "pending") cancelPoll = backgroundTimeout(poll, 3000);
        else if (next.state === "failed" && next.submission_id && ["submission_status", "job_status", "wcs_download"].includes(next.error_stage ?? "")) cancelPoll = backgroundTimeout(poll, 5000);
        else if (!lightweightStatus && next.state === "succeeded" && (next.catalog_retry_at || !next.chart_projection_version)) cancelPoll = backgroundTimeout(poll, 5000);
      } catch (reason) {
        if (!abort.signal.aborted && generation === solveGeneration.current) {
          failures += 1; setStatusAttempts(failures);
          setStatusError(apiErrorMessage(reason, "Could not check plate-solving status"));
          if (failures < 6) cancelPoll = backgroundTimeout(poll, 6000);
        }
      }
    };
    void poll();
    return () => { abort.abort(); cancelPoll?.(); };
  }, [fetch, jobId, reference, planetName, onSolution, onPreview, starting, stopping, retryVersion, calibrationAvailable, browser, showCalibrated, lightweightStatus, automaticIoo, automaticSoi, automaticLco, warmComparisons, compactPreview]);

  useEffect(() => {
    if (disabled || calibrating || starting || !onApplyTarget || solvedX === undefined || solvedY === undefined
      || (!auto && targetX !== undefined && (targetX !== solvedX || targetY !== solvedY))) return;
    const pixel: Pixel = targetX !== undefined && targetY !== undefined ? [targetX, targetY] : [solvedX, solvedY];
    const key = JSON.stringify([jobId, reference.reference_file, reference.frame_review_revision, planetName, showCalibrated,
      currentSolution?.wcs_sha256, ...pixel]);
    if (adoptedTargets.current.has(key)) return;
    let cancelled = false;
    void Promise.resolve().then(() => {
      if (cancelled || adoptedTargets.current.has(key)) return;
      adoptedTargets.current.add(key);
      if (targetX === undefined) onApplyTarget(pixel);
      if (!selectedComparisons?.length) setSuggestionRequest({ reference_file: reference.reference_file, frame_review_revision: reference.frame_review_revision,
        planet_name: planetName, calibrated: showCalibrated, wcsDigest: currentSolution?.wcs_sha256, target: pixel });
    });
    return () => { cancelled = true; };
  }, [auto, disabled, calibrating, starting, onApplyTarget, solvedX, solvedY, targetX, targetY, selectedComparisons?.length, jobId, reference, planetName, showCalibrated, currentSolution?.wcs_sha256]);

  const send = useCallback(async <T,>(aid: string, method: "POST" | "DELETE", body?: unknown, signal?: AbortSignal): Promise<T> => {
    const search = method === "DELETE" ? `?${new URLSearchParams({ reference_file: reference.reference_file, revision: reference.frame_review_revision, planet_name: planetName,
      ...(browser ? { calibrated: String(showCalibrated) } : {}) })}` : "";
    const timeout = AbortSignal.timeout(browser && aid === "solve" ? 300_000 : browser || aid === "calibrate" ? 90_000 : 30_000);
    const response = await fetch(`/api/jobs/${jobId}/selection/${aid}${search}`, { method, headers: { "Content-Type": "application/json" },
      ...(body ? { body: JSON.stringify(body) } : {}), keepalive: !browser && aid === "solve" && method === "POST", signal: signal ? AbortSignal.any([signal, timeout]) : timeout });
    const result = await readApiResponse<T & Parameters<typeof validateAidReference>[0]>(response, "Could not prepare this image");
    if (aid === "solve" && currentPlanet.current !== planetName) throw new Error("The planet changed. Retry the catalog lookup.");
    validateAidReference(result, aid === "solve" ? { ...reference, planet_name: planetName } : reference);
    return result;
  }, [fetch, jobId, planetName, reference, browser, showCalibrated]);
  const body = { reference_file: reference.reference_file, revision: reference.frame_review_revision, calibrated: showCalibrated };
  const calibrate = async () => {
    if (!calibrationAvailable) return;
    setCalibrating(true); setError(current => current?.action === "calibrate" ? null : current); setKeyError(false);
    try {
      const next = await send<CalibratedPreview>("calibrate", "POST", body);
      pixelsForFrame(next); setCalibrated(next); setShowCalibrated(true); onPreview(next); rememberPreview(true);
      setError(current => current?.action === "calibrate" ? null : current);
    } catch (reason) { setError({ action: "calibrate", message: apiErrorMessage(reason, "Could not calibrate the preview") }); }
    finally { setCalibrating(false); }
  };
  const solve = useCallback(async (selectedSolver: PlateSolverName = solver, force = true, keepCurrent = false, background = false, idleReview = false) => {
    const generation = ++solveGeneration.current;
    const controller = background ? new AbortController() : null;
    earlyRequest.current = controller;
    //relabeled solution stays on screen
    if (!keepCurrent) { setSolution(null); onSolution(null); setStarting(true); }
    setError(current => current?.action === "solve" || current?.action === "stop" ? null : current); setKeyError(false); setStatusError(""); setStatusAttempts(0);
    try {
      const next = await send<PlateSolution>("solve", "POST", { reference_file: reference.reference_file, revision: reference.frame_review_revision,
        calibrated: showCalibrated, planet_name: planetName, solver: selectedSolver, force,
        ...(automaticIoo && !force ? { automatic_ioo: true } : {}),
        ...(automaticSoi && !force ? { automatic_soi: true } : {}),
        ...(automaticLco && !force ? { automatic_lco: true } : {}),
        ...(warmComparisons && !force ? { warm_comparisons: true } : {}),
        ...(browser && background ? { background: true } : {}),
        ...(browser && idleReview ? { review_idle: true } : {}),
        ...(browser && pixelScale && Number.isFinite(pixelScale) && pixelScale > 0 && pixelScale < 1000 ? { pixel_scale: pixelScale } : {}) }, controller?.signal);
      if (generation !== solveGeneration.current) return;
      setSolution(next); onSolution(next);
    } catch (reason) { if (generation !== solveGeneration.current) return; const message = apiErrorMessage(reason, "Could not start plate solving"); setError({ action: "solve", message }); setKeyError(needsAstrometryKey(message)); }
    finally {
      if (earlyRequest.current === controller) earlyRequest.current = null;
      if (generation === solveGeneration.current) setStarting(false);
      //resume status checks after new request
      if (keepCurrent && generation === solveGeneration.current) setRetryVersion(value => value + 1);
    }
  }, [solver, reference, showCalibrated, planetName, send, onSolution, browser, pixelScale, automaticIoo, automaticSoi, automaticLco, warmComparisons]);
  const needsSolve = currentSolution?.state === "idle" || currentSolution?.solver === "header" || currentSolution?.superseded === true
    || !!currentSolution && Boolean(currentSolution.calibrated) !== showCalibrated;
  const automaticIdentity = JSON.stringify([jobId, reference.reference_file, reference.frame_review_revision, planetName, showCalibrated, solver]);
  const automaticKey = preparingDuringReview ? `${browser && suggestDuringReview ? "idle" : "review"}:${automaticIdentity}` : automaticIdentity;
  //header coordinates still owe an automatic solve
  // eslint-disable-next-line react-hooks/refs
  const headerSolvePending = Boolean(autoStart && !disabled && currentSolution?.solver === "header" && currentSolution.configured && automaticAttempt.current !== automaticKey);
  useEffect(() => {
    //restore status then solve if mismatched
    if (!autoStart || disabled || !calibrationSettled.current || calibrating || starting || stopping || !currentSolution
      || !currentSolution.configured && !(browser && preparingDuringReview)) return;
    const identity = automaticIdentity;
    const attempt = automaticKey;
    const previous = automaticAttempt.current;
    const retryEarlyFailure = currentSolution.state === "failed" && previous !== attempt
      && (previous === `review:${identity}` || !preparingDuringReview && previous === `idle:${identity}`);
    //retry a restored automatic failure once
    const retryRestored = auto && browser && solver === "auto" && previous === null && currentSolution.state === "failed"
      && !currentSolution.submission_id && !preparingDuringReview;
    if (!needsSolve && !retryEarlyFailure && !retryRestored) return;
    if (plateSolveActive(currentSolution.state) && !otherVersion && !currentSolution.superseded) return;
    if (currentSolution.solver === "header" && automaticAttempt.current !== attempt) onSolution(null);
    //paced from worker so hidden tabs work
    return backgroundTimeout(() => {
      if (automaticAttempt.current === attempt) return;
      automaticAttempt.current = attempt;
      void solve(solver, false, reusable, preparingDuringReview, preparingDuringReview && suggestDuringReview);
    }, 500);
  }, [auto, browser, autoStart, preparingDuringReview, suggestDuringReview, disabled, calibrating, starting, stopping, solver, currentSolution, jobId, reference, planetName, showCalibrated, solve, needsSolve, reusable, otherVersion, automaticIdentity, automaticKey, onSolution]);
  const stop = async () => {
    solveGeneration.current += 1;
    setKeyError(false); setStopping(true); setStarting(false);
    try { const next = await send<PlateSolution>("solve", "DELETE"); setSolution(next); onSolution(next); setError(current => current?.action === "stop" ? null : current); }
    catch (reason) { setError({ action: "stop", message: apiErrorMessage(reason, "Could not stop plate solving") }); }
    finally { setStopping(false); setRetryVersion(value => value + 1); }
  };
  const retryCatalog = useCallback(async () => {
    setCatalogStarting(true); setError(current => current?.action === "catalog" ? null : current);
    try {
      const next = await send<PlateSolution>("catalog", "POST", { reference_file: reference.reference_file,
        revision: reference.frame_review_revision, calibrated: showCalibrated, planet_name: planetName });
      if (currentPlanet.current !== planetName || next.planet_name !== planetName) return;
      setSolution(next); onSolution(next); setRetryVersion((value) => value + 1);
      setError(current => current?.action === "catalog" ? null : current);
    } catch (reason) { setError({ action: "catalog", message: apiErrorMessage(reason, "Could not retry catalog lookup") }); }
    finally { setCatalogStarting(false); }
  }, [send, reference, showCalibrated, planetName, onSolution]);
  useEffect(() => {
    if (!auto || preparingDuringReview || disabled || active || calibrating || catalogStarting || otherVersion
      || target || solvedTarget || currentSolution?.state !== "succeeded" || currentSolution.solver === "header"
      || currentSolution.catalog_state !== "unavailable" || currentSolution.catalog_retry_at) return;
    const key = JSON.stringify([automaticIdentity, currentSolution.wcs_sha256]);
    if (catalogRetried.current === key) return;
    return backgroundTimeout(() => {
      catalogRetried.current = key;
      void retryCatalog();
    }, 3000);
  }, [auto, preparingDuringReview, disabled, active, calibrating, catalogStarting, otherVersion,
    target, solvedTarget, currentSolution, automaticIdentity, retryCatalog]);
  const activityMessage = disabled ? "" : calibrating ? restoring ? "Restoring calibrated reference frame…" : "Calibrating reference frame…"
    : starting || active || headerSolvePending ? "Plate solving reference frame…"
      : catalogStarting || !statusError && currentSolution?.state === "succeeded" && currentSolution.catalog_state === "pending" ? solvedTarget ? "Loading comparison stars…" : "Looking up target and catalog stars…"
        : suggestionActivity?.message ?? "";
  const activityBlocking = Boolean(calibrating || starting || active || headerSolvePending);
  const completed = activityMessage === suggestionActivity?.message ? suggestionActivity.completed : undefined;
  const total = activityMessage === suggestionActivity?.message ? suggestionActivity.total : undefined;
  //solve clock must not restart here
  const startedAt = activityMessage === suggestionActivity?.message ? suggestionActivity.startedAt
    : active && !calibrating && currentSolution?.started_at ? Math.round(currentSolution.started_at * 1000) : undefined;
  const comparison = activityMessage === suggestionActivity?.message ? suggestionActivity.comparison : undefined;
  useEffect(() => { onActivity?.(activityMessage ? { message: activityMessage, blocking: activityBlocking, completed, total, startedAt,
    ...(comparison ? { comparison } : {}) } : null); }, [onActivity, activityMessage, activityBlocking, completed, total, startedAt, comparison]);
  useEffect(() => () => onActivity?.(null), [onActivity]);
  //warm the result select stars requests
  const earlySuggestions = useRef<string | null>(null);
  const solutionReady = currentSolution?.state === "succeeded" && Boolean(currentSolution.calibrated) === showCalibrated;
  useEffect(() => {
    const pixel: Pixel | null = targetX !== undefined && targetY !== undefined ? [targetX, targetY]
      : solvedX !== undefined && solvedY !== undefined ? [solvedX, solvedY] : null;
    if (!suggestDuringReview || disabled || calibrating || !solutionReady || currentSolution?.solver === "header"
      || !pixel || selectedComparisons?.length || !filterName?.trim()) return;
    const key = JSON.stringify([jobId, reference.reference_file, reference.frame_review_revision, planetName, showCalibrated,
      currentSolution?.wcs_sha256, pixel, filterName, excludedFrames, spreadFrames]);
    if (earlySuggestions.current === key) return;
    earlySuggestions.current = key;
    void fetch(`/api/jobs/${jobId}/selection/suggestions`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reference_file: reference.reference_file, revision: reference.frame_review_revision, planet_name: planetName,
        target: pixel, filter_name: filterName, calibrated: showCalibrated, method: "hybrid",
        ...(browser ? { wcs_digest: currentSolution?.wcs_sha256 } : {}), ...(spreadFrames ? { spread_frames: true } : {}) }), signal: AbortSignal.timeout(30_000), keepalive: true })
      .then(response => response.body?.cancel(), () => { /*select stars starts the check itself*/ });
  }, [fetch, suggestDuringReview, browser, disabled, calibrating, solutionReady, targetX, targetY, solvedX, solvedY, selectedComparisons?.length,
    filterName, jobId, reference, planetName, showCalibrated, currentSolution?.wcs_sha256, currentSolution?.solver, excludedFrames, spreadFrames]);
  const report = calibrated?.calibration ?? reference.calibration;
  const applied = report.applied?.map((step) => `${step[0].toUpperCase()}${step.slice(1)} corrected`).join(" · ");
  return <div className="reference-aids">
    <div className="reference-aid-buttons">
      {!calibrated ? <button className="secondary-button" disabled={disabled || active || calibrating || !calibrationAvailable} title={!calibrationAvailable ? "No compatible calibration available" : undefined} onClick={calibrate}>{calibrating ? <LoaderCircle className="spin" /> : <SlidersHorizontal />}{restoring ? "Restoring preview…" : calibrating ? "Calibrating…" : "Calibrate preview"}</button>
        : <div className="record-tabs" role="group" aria-label="Reference image calibration"><button disabled={disabled || active} className={!showCalibrated ? "active" : ""} aria-pressed={!showCalibrated} onClick={() => { setShowCalibrated(false); onPreview(null); rememberPreview(false); }}>Raw</button><button disabled={disabled || active || !calibrationAvailable} className={showCalibrated ? "active" : ""} aria-pressed={showCalibrated} onClick={() => { setShowCalibrated(true); onPreview(calibrated); rememberPreview(true); }}>Calibrated</button></div>}
      <label>Plate solver <select value={solver} disabled={disabled || active} onChange={(event) => setSolver(event.target.value as PlateSolverName)}>
        <option value="auto">Automatic</option><option value="astap" disabled={currentSolution?.astap_configured === false}>ASTAP (installed)</option><option value="local-astrometry.net" disabled={currentSolution?.local_astrometry_configured === false}>Astrometry.net (installed)</option><option value="astrometry.net" disabled={browser}>Astrometry.net (online)</option>
      </select></label>
      <button className="secondary-button" disabled={disabled || calibrating || active || !host} onClick={() => void solve()}>{active ? <LoaderCircle className="spin" /> : <Crosshair />}{active ? "Plate solving…" : currentSolution?.state === "succeeded" && currentSolution.solver !== "header" ? "Plate solve again" : "Plate solve"}</button>

      {(remoteActive || browser && starting || stopping) && <button data-review-ui className="text-button" disabled={disabled || stopping} onClick={stop}>{stopping ? "Stopping…" : "Stop"}</button>}
    </div>
    {showCalibrated && applied && <p className="reference-aid-note">{applied}{!report.applied?.includes("flat") && !report.existing_steps?.includes("flat") ? " · No flat correction" : ""}{report.approximate ? " · Temperature mismatch" : ""}</p>}
    {!host && <p className="reference-aid-note"><a href="#observation-planet-name">Enter the full planet name</a> to start plate solving and load catalog guides.</p>}
    {(calibrated || !report.available) && report.warnings.length > 0 && <details className="reference-calibration-details"><summary>Calibration details</summary>{report.warnings.map((warning) => <p key={warning}>{warning}</p>)}</details>}
    {solveMessage && <p className={`reference-solve-status${currentSolution?.state === "failed" || currentSolution?.catalog_state === "unavailable" ? " star-error" : ""}`} role="status">{solveMessage}</p>}
    {currentSolution?.state === "succeeded" && !target && !solvedTarget && currentSolution.catalog_state !== "pending" && currentSolution.catalog_state !== "unavailable" && Boolean(currentSolution.calibrated) === showCalibrated && <p className="star-error" role="alert">{currentSolution.solver === "header" ? "Target not verified. Plate solve or select the target manually." : "Target not located. Check the selected planet and reference frame, retry the catalog lookup, or select the target manually."}</p>}
    {currentSolution?.state === "succeeded" && (catalogStarting || !solvedTarget || currentSolution.catalog_state === "pending" || currentSolution.catalog_state === "unavailable" || currentSolution.catalog_state === "partial" || !currentSolution.catalog_state && !currentSolution.chart_projection_version) && <button className="secondary-button" disabled={disabled || catalogStarting || currentSolution.catalog_state === "pending"} onClick={retryCatalog}>{catalogStarting || currentSolution.catalog_state === "pending" ? "Loading catalog positions…" : "Retry catalog lookup"}</button>}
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
      {currentSolution.local_astrometry_log && <details><summary>Local Astrometry.net output before fallback</summary><pre tabIndex={0}>{currentSolution.local_astrometry_log}</pre></details>}
      {currentSolution.solver_log ? <><p className="reference-aid-note">{currentSolution.solver === "gaia-pattern" ? "Browser solver" : currentSolution.solver === "astap" ? "ASTAP" : "Astrometry.net"} output{currentSolution.log_job_id && ` · Job ${currentSolution.log_job_id}`}{currentSolution.log_updated_at && ` · Updated ${new Date(currentSolution.log_updated_at * 1000).toLocaleTimeString()}`}</p><pre tabIndex={0} aria-label="Plate solver log">{currentSolution.solver_log}</pre></>
        : currentSolution.solver !== "gaia-pattern" && <p className="reference-aid-note">{currentSolution.solver === "astap" ? "Waiting for ASTAP solver output…" : currentSolution.solver === "local-astrometry.net" ? "Waiting for local Astrometry.net solver output…" : "Waiting for Astrometry.net output…"}</p>}
    </details>}
    {statusError && <div className="star-error" role="alert"><p>{statusError} {statusAttempts < 6 ? "Retrying automatically." : "Automatic retries stopped."}</p><button className="secondary-button" onClick={() => { setStatusAttempts(0); setStatusError(""); setRetryVersion((value) => value + 1); }}>Retry status</button></div>}
    {currentSolution?.state === "failed" && needsAstrometryKey(currentSolution.message) && <p className="reference-aid-note"><Link href="/settings#astrometry-settings">Configure Astrometry.net key</Link></p>}
    {error && error.message !== solveMessage && <p className="star-error" role="alert">{error.message} {error.action === "solve" && keyError && <Link href="/settings#astrometry-settings">Configure Astrometry.net key</Link>}</p>}
    {onApplySuggestions && !preparingDuringReview && <ComparisonSuggestions jobId={jobId} reference={reference} planetName={planetName} target={target ?? null} selectedComparisons={selectedComparisons} comparisonLabels={comparisonLabels} onRemove={onRemoveComparison} onActivity={setSuggestionActivity} filterName={filterName ?? ""}
      calibrated={showCalibrated} ready={currentSolution?.state === "succeeded" && Boolean(currentSolution.calibrated) === showCalibrated}
      disabled={disabled || calibrating || active} onApply={pixels => { setSuggestionRequest(null); onApplySuggestions(pixels); }}
      wcsDigest={currentSolution?.wcs_sha256} onMarkers={onSuggestedMarkers} autoRequest={selectedComparisons?.length ? null : suggestionRequest} auto={auto} />}
  </div>;
}
