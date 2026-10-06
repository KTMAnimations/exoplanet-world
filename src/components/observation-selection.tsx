"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, ArrowRight, ArrowUpRight, FlaskConical, LoaderCircle, Radio, Trash2 } from "lucide-react";
import type { JobRecord } from "@/lib/jobs";
import type { ObservationReview, ObservationSettings, Pixel, ReductionSelection } from "@/lib/reduction-selection";
import type { FramePreview } from "@/lib/frames";
import type { PlateSolution } from "@/lib/reference-aids";
import { FramePreviewCache, framePreviewKey } from "@/lib/frame-preview-cache";
import { pixelsForFrame, type FitsDisplaySettings } from "@/lib/fits-display";
import { FitsFrameViewer } from "@/components/fits-frame-viewer";
import { ReferenceAids } from "@/components/reference-aids";
import { FrameReviewList, type FrameReviewFilter } from "@/components/frame-review";
import { FrameReviewConfirmation } from "@/components/frame-review-confirmation";
import { readApiResponse } from "@/lib/api-response";
import { frameWarnings } from "@/lib/frame-review";

type Props = {
  job: JobRecord;
  connected: boolean;
  disabled: boolean;
  onConnect: () => void;
  onStart: (selection: ReductionSelection) => Promise<void>;
};

export function ObservationSelection({ job, connected, disabled, onConnect, onStart }: Props) {
  const [review, setReview] = useState<ObservationReview | null>(null);
  const [settings, setSettings] = useState<ObservationSettings | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [frameLoadAttempt, setFrameLoadAttempt] = useState(0);
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [step, setStep] = useState<"frames" | "stars">("frames");
  const [framesReviewed, setFramesReviewed] = useState(false);
  const [starsOpened, setStarsOpened] = useState(false);
  const [index, setIndex] = useState(0);
  const [excluded, setExcluded] = useState<string[]>([]);
  const [frameFilter, setFrameFilter] = useState<FrameReviewFilter>("all");
  const [unseenFlagged, setUnseenFlagged] = useState<number[] | null>(null);
  const [targetInputs, setTargetInputs] = useState<[string, string]>(["", ""]);
  const [comparisonInputs, setComparisonInputs] = useState<[string, string]>(["", ""]);
  const [comparisons, setComparisons] = useState<Pixel[]>([]);
  const [mode, setMode] = useState<"target" | "comparison">("target");
  const [confirmed, setConfirmed] = useState(false);
  const [preview, setPreview] = useState<FramePreview | null>(null);
  const [referencePreview, setReferencePreview] = useState<FramePreview | null>(null);
  const [calibrated, setCalibrated] = useState<FramePreview | null>(null);
  const [solution, setSolution] = useState<PlateSolution | null>(null);
  const [frameError, setFrameError] = useState("");
  const [display, setDisplay] = useState<FitsDisplaySettings>({ mode: "auto", limits: null, stretch: "linear", inverted: false, zoom: 1 });
  const cache = useRef(new FramePreviewCache());
  const viewedFrames = useRef(new Set<string>());
  const previewPanel = useRef<HTMLDivElement>(null);
  const currentFrame = review?.frames[index];
  const referencePath = review?.frames.find((item) => !excluded.includes(item.path))?.path;

  useEffect(() => {
    const frameCache = cache.current;
    return () => frameCache.clear();
  }, [job.id]);

  useEffect(() => {
    if (!review || !currentFrame || currentFrame.error) return;
    const abort = new AbortController();
    const key = framePreviewKey(job.id, review.revision, loadAttempt, index);
    void cache.current.load(key, async () => {
      const response = await fetch(`/api/jobs/${job.id}/frames/${index}?format=pixels`, { cache: "no-store", signal: abort.signal });
      const payload = await readApiResponse<FramePreview>(response, "Could not preview this frame");
      if (payload.file !== currentFrame.path || payload.frame_review_revision !== review.revision) throw new Error("The observation changed. Reload its review.");
      pixelsForFrame(payload);
      return payload;
    }).then((next) => {
      if (abort.signal.aborted) return;
      setPreview(next); setFrameError("");
      if (next.file === referencePath) setReferencePreview(next);
    }).catch((reason) => {
      if (!abort.signal.aborted) setFrameError(reason instanceof Error ? reason.message : "Could not preview this frame.");
    });
    return () => abort.abort();
  }, [job.id, review, currentFrame, index, referencePath, loadAttempt, frameLoadAttempt]);

  useEffect(() => {
    if (step !== "frames" || !review || !currentFrame) return;
    if (currentFrame.error || (preview?.file === currentFrame.path && preview.frame_review_revision === review.revision)) {
      viewedFrames.current.add(framePreviewKey(job.id, review.revision, 0, index));
    }
  }, [job.id, review, currentFrame, preview, index, step]);

  const aidReference = useMemo(() => referencePreview && referencePreview.file === referencePath && referencePreview.frame_review_revision === review?.revision
    ? { width: referencePreview.width, height: referencePreview.height, reference_file: referencePreview.file,
      frame_review_revision: referencePreview.frame_review_revision, calibration: referencePreview.calibration } : null,
  [referencePreview, referencePath, review?.revision]);
  const receivePreview = useCallback((next: FramePreview | null) => setCalibrated(next), []);
  const receiveSolution = useCallback((next: PlateSolution | null) => setSolution(next), []);

  useEffect(() => {
    const controller = new AbortController();
    void fetch(`/api/jobs/${job.id}/review`, { cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        const payload = await readApiResponse<ObservationReview>(response, "Could not load observation images");
        if (!controller.signal.aborted) {
          setReview(payload);
          setSettings(payload.settings);
          setLoadError("");
        }
      }).catch((reason) => {
        if (!controller.signal.aborted) setLoadError(reason instanceof Error ? reason.message : "Could not load observation images.");
      });
    return () => controller.abort();
  }, [job.id, loadAttempt]);

  if (!review || !settings) return <section className="single-task"><span className="micro-label">OBSERVATION REVIEW</span><h2>{loadError ? "Images unavailable" : "Loading observation images"}</h2>{loadError ? <><p className="field-note field-note--error">{loadError}</p><button className="secondary-button" onClick={() => setLoadAttempt((value) => value + 1)}>Try again</button></> : <LoaderCircle className="spin" />}</section>;

  const frame = review.frames[index];
  const retained = review.frames.filter((item) => !excluded.includes(item.path));
  const reference = retained[0];
  const isReference = frame.path === reference?.path;
  const rawPreview = preview?.file === frame.path && preview.frame_review_revision === review.revision ? preview : null;
  const displayedPreview = step === "stars" && isReference && calibrated && calibrated.file === referencePath && calibrated.frame_review_revision === review.revision ? calibrated : rawPreview;
  const canSelect = step === "stars" && framesReviewed && isReference && !frame.error && !!displayedPreview && !disabled;
  const frameReviewError = retained.some((item) => item.error)
    ? "Exclude frames marked unreadable before continuing."
    : retained.some((item) => item.width !== reference?.width || item.height !== reference?.height)
      ? "Retained science frames must have matching image dimensions. Exclude mismatched frames before continuing."
      : "";
  const parsePixel = (values: [string, string]): Pixel | null => values.every((value) => /^\d+$/.test(value))
    && Number(values[0]) < (reference?.width ?? 0) && Number(values[1]) < (reference?.height ?? 0)
    ? [Number(values[0]), Number(values[1])] : null;
  const target = parsePixel(targetInputs);
  const same = (left: Pixel, right: Pixel) => left[0] === right[0] && left[1] === right[1];

  const addComparison = (point: Pixel | null) => {
    setConfirmed(false);
    if (!point) { setError("Enter both comparison coordinates inside the reference image."); return; }
    if (comparisons.length === 10) { setError("EXOTIC accepts up to ten comparison stars."); return; }
    if ((target && same(point, target)) || comparisons.some((item) => same(item, point))) {
      setError("Select a different star for each comparison."); return;
    }
    setComparisons([...comparisons, point]);
    setComparisonInputs(["", ""]);
    setError("");
  };

  const changeExclusions = (paths: string[]) => {
    const next = review.frames.filter((item) => paths.includes(item.path)).map((item) => item.path);
    const nextReference = review.frames.find((item) => !next.includes(item.path));
    if (!nextReference) { setError("Keep at least one science frame."); return; }
    setExcluded(next);
    setFramesReviewed(false);
    setConfirmed(false);
    setError("");
    if (nextReference?.path !== reference?.path) {
      setTargetInputs(["", ""]);
      setComparisons([]);
      setComparisonInputs(["", ""]);
      setMode("target");
      setCalibrated(null); setSolution(null);
      if (targetInputs.some(Boolean) || comparisons.length) setError("The first retained frame changed. Your previous star selections were cleared.");
    }
  };

  const moveToFrame = (next: number) => {
    if (next === index && frameError) setFrameLoadAttempt((attempt) => attempt + 1);
    setIndex(next); setFrameError("");
  };

  const proceedToStars = () => {
    if (!reference || frameReviewError || disabled) return;
    setUnseenFlagged(null);
    setIndex(review.frames.indexOf(reference));
    setFrameError("");
    setFramesReviewed(true);
    setStarsOpened(true);
    setStep("stars");
    setConfirmed(false);
    setError("");
  };

  const continueToStars = () => {
    if (!reference || frameReviewError || disabled || step === "stars") return;
    const unseen = review.frames.flatMap((item, frameIndex) => !excluded.includes(item.path) && frameWarnings(item, reference).length
      && !viewedFrames.current.has(framePreviewKey(job.id, review.revision, 0, frameIndex)) ? [frameIndex] : []);
    if (unseen.length) { setUnseenFlagged(unseen); return; }
    proceedToStars();
  };

  const returnToFrames = () => {
    setStep("frames");
    setConfirmed(false);
    setError("");
  };

  const changeSetting = (name: keyof ObservationSettings, value: string | number | null) => {
    if (name === "planet_name") setSolution(null);
    setSettings({ ...settings, [name]: value, ...(name === "filter_name" && review.filters.includes(String(value)) ? { filter_min_nm: null, filter_max_nm: null } : {}) });
    setConfirmed(false);
  };

  const start = async () => {
    if (step !== "stars" || !framesReviewed) { setError("Review the frames before starting EXOTIC."); return; }
    if (!target || !reference || !comparisons.length) { setError("Select the target and at least one comparison star."); return; }
    if (comparisons.some((point) => same(point, target))) { setError("The target cannot also be a comparison star."); return; }
    if (retained.some((item) => item.error)) { setError("Exclude frames marked unreadable before starting EXOTIC."); return; }
    if (!/^.+ [b-z]$/.test(settings.planet_name.trim()) || !/^[1-9]\d*x[1-9]\d*$/.test(settings.pixel_binning)) {
      setError("Confirm the full planet name (including b, c, etc.) and image binning."); return;
    }
    if ([settings.latitude, settings.longitude, settings.elevation].some((value) => value === null)) {
      setError("Confirm the observatory latitude, longitude, and elevation."); return;
    }
    if (!settings.filter_name || (!review.filters.includes(settings.filter_name) && (!settings.filter_min_nm || !settings.filter_max_nm))) {
      setError("Choose an EXOTIC filter, or enter both measured wavelength bounds for your custom filter."); return;
    }
    setError("");
    try {
      await onStart({ ...settings, reference_frame: reference.path, target, comparisons, excluded_frames: excluded });
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not start EXOTIC."); }
  };

  return <section className="observation-review">
    <div className="review-heading">
      <nav className="record-tabs review-steps" aria-label="Reduction steps">
        <button className={step === "frames" ? "active" : ""} aria-current={step === "frames" ? "step" : undefined} disabled={disabled} onClick={returnToFrames}>1. Exclude frames</button>
        <button className={step === "stars" ? "active" : ""} aria-current={step === "stars" ? "step" : undefined} disabled={disabled || !framesReviewed} onClick={continueToStars}>2. Select stars</button>
      </nav>
      <h2>{step === "frames" ? "Review your frames" : "Choose your stars"}</h2>
      {step === "stars" && <><p>Use an AAVSO finder chart to identify the target and stable comparison stars.</p><a className="text-button" href="https://apps.aavso.org/vsp/" target="_blank" rel="noreferrer">Open AAVSO finder charts <ArrowUpRight /></a></>}
    </div>
    <div className="review-layout">
      <div ref={previewPanel} className="review-images" role="region" aria-label="Selected frame preview" tabIndex={-1}>
        {step === "frames" && <div className="review-frame-nav"><button className="icon-button" aria-label="Previous frame" disabled={index === 0 || disabled} onClick={() => moveToFrame(index - 1)}><ArrowLeft /></button><label>Frame <select value={index} disabled={disabled} onChange={(event) => moveToFrame(Number(event.target.value))}>{review.frames.map((item, i) => <option key={item.path} value={i}>{i + 1} · {item.name}</option>)}</select></label><button className="icon-button" aria-label="Next frame" disabled={index === review.frames.length - 1 || disabled} onClick={() => moveToFrame(index + 1)}><ArrowRight /></button></div>}
        <div className="review-image-wrap">
          {frame.error ? <p className="review-image-error">This frame cannot be read: {frame.error}</p>
            : displayedPreview ? <FitsFrameViewer preview={displayedPreview} display={display} onDisplayChange={setDisplay} frameCount={review.frames.length} frameIndex={index}
              onFrame={moveToFrame} disabled={disabled} excluded={excluded.includes(frame.path)} loading={false}
              loadError={frameError} showFrameNavigation={false}
              selectionLabel={step === "frames" ? `Review frame ${index + 1}` : mode === "target" ? "Select target star on reference image" : "Select comparison star on reference image"}
              onSelectPixel={canSelect ? (point) => {
                if (mode === "target") { setTargetInputs(point.map(String) as [string, string]); setConfirmed(false); setMode("comparison"); setError(""); }
                else addComparison(point);
              } : undefined}
              markers={step === "stars" && isReference ? [
                ...(target ? [{ pixel: target, label: "T", kind: "target" as const }] : []),
                ...comparisons.map((pixel, i) => ({ pixel, label: `C${i + 1}`, kind: "comparison" as const })),
                ...(solution && solution.planet_name === settings.planet_name.trim() && solution.reference_file === referencePath && solution.frame_review_revision === review.revision ? solution.markers ?? [] : []),
              ] : []} />
              : frameError ? <p className="review-image-error" role="alert">{frameError}</p>
                : <span className="review-preview-status"><LoaderCircle className="spin" /> Loading frame</span>}
        </div>
        {rawPreview?.fits_header && <details className="review-settings"><summary>FITS header · {frame.name}</summary><pre className="fits-header">{rawPreview.fits_header}</pre></details>}
        {step === "stars" && <div className="review-frame-facts"><span>Reference: {frame.name}</span></div>}
        {starsOpened && aidReference && <div hidden={step !== "stars"}><ReferenceAids key={`${referencePath}:${review.revision}`} jobId={job.id} reference={aidReference} planetName={settings.planet_name.trim()}
          disabled={disabled || !isReference || step !== "stars"} onPreview={receivePreview} onSolution={receiveSolution} /></div>}
      </div>
      {step === "frames" ? <FrameReviewList frames={review.frames} reference={reference} excluded={excluded} index={index} filter={frameFilter} disabled={disabled}
        onFrame={moveToFrame} onFilter={setFrameFilter} onExclusions={changeExclusions} /> : <div className="review-stars">
        <div className="record-tabs" role="group" aria-label="Star selection mode"><button aria-pressed={mode === "target"} className={mode === "target" ? "active" : ""} disabled={!isReference || disabled} onClick={() => setMode("target")}>Target star</button><button aria-pressed={mode === "comparison"} className={mode === "comparison" ? "active" : ""} disabled={!isReference || disabled} onClick={() => setMode("comparison")}>Comparison stars</button></div>
        <p className="review-help">Click a star or enter zero-based X/Y coordinates.</p>
        <fieldset disabled={disabled || !isReference || Boolean(reference?.error)} className="review-coordinate-fields"><legend>Target star</legend>{(["X", "Y"] as const).map((label, i) => <label key={label}>{label}<input type="number" min={0} max={(i === 0 ? reference?.width : reference?.height) ? (i === 0 ? reference.width : reference.height) - 1 : 0} value={targetInputs[i]} onChange={(event) => { const next: [string, string] = [...targetInputs]; next[i] = event.target.value; setTargetInputs(next); setConfirmed(false); }} /></label>)}</fieldset>
        <fieldset disabled={disabled || !isReference || Boolean(reference?.error)} className="review-coordinate-fields"><legend>Add a comparison star</legend>{(["X", "Y"] as const).map((label, i) => <label key={label}>{label}<input type="number" min={0} value={comparisonInputs[i]} onChange={(event) => { const next: [string, string] = [...comparisonInputs]; next[i] = event.target.value; setComparisonInputs(next); }} /></label>)}<button className="secondary-button" type="button" onClick={() => addComparison(parsePixel(comparisonInputs))}>Add</button></fieldset>
        <ul className="review-star-list">{comparisons.map((point, i) => <li key={`${point[0]}-${point[1]}`}><span>C{i + 1} <strong>{point[0]}, {point[1]}</strong></span><button className="icon-button" aria-label={`Remove comparison star ${i + 1}`} disabled={disabled} onClick={() => { setComparisons(comparisons.filter((_, item) => item !== i)); setConfirmed(false); }}><Trash2 /></button></li>)}</ul>
      </div>}
    </div>
    {step === "stars" && <details className="review-settings" open><summary>Confirm observation settings · {review.telescope}</summary><p className="review-help">Values are filled from the first readable FITS header where available, with defaults for recognized observatories. Confirm missing values, the planet suffix, and the filter against your dataset README.</p><div className="review-setting-grid">
      <label>Planet name<input value={settings.planet_name} onChange={(event) => changeSetting("planet_name", event.target.value)} placeholder="HAT-P-32 b" /></label>
      <label>Image binning<input value={settings.pixel_binning} onChange={(event) => changeSetting("pixel_binning", event.target.value)} placeholder="From header, e.g. 2x2" /></label>
      <label>Filter<select value={review.filters.includes(settings.filter_name) ? settings.filter_name : "custom"} onChange={(event) => changeSetting("filter_name", event.target.value === "custom" ? "" : event.target.value)}><option value="custom">Custom / confirm filter</option>{review.filters.map((filter) => <option key={filter}>{filter}</option>)}</select></label>
      {!review.filters.includes(settings.filter_name) && <><label>Custom filter name<input value={settings.filter_name} onChange={(event) => changeSetting("filter_name", event.target.value)} /></label>{(["filter_min_nm", "filter_max_nm"] as const).map((name, i) => <label key={name}>{i === 0 ? "Minimum" : "Maximum"} wavelength (nm)<input type="number" min={1} step="any" value={settings[name] ?? ""} onChange={(event) => changeSetting(name, event.target.value === "" ? null : Number(event.target.value))} /></label>)}</>}
      {(["latitude", "longitude", "elevation"] as const).map((name) => <label key={name}>{name === "latitude" ? "Latitude (°)" : name === "longitude" ? "Longitude (°, west is negative)" : "Elevation (m)"}<input type="number" step="any" value={settings[name] ?? ""} onChange={(event) => changeSetting(name, event.target.value === "" ? null : Number(event.target.value))} /></label>)}
    </div><p className="review-help">Calibration folders: {Object.entries(review.calibrations).filter(([, present]) => present).map(([name]) => name).join(", ") || "none"}</p></details>}
    <div className="review-start">
      {step === "frames" ? <>
        {(error || frameReviewError) && <p role="alert" className="field-note field-note--error">{error || frameReviewError}</p>}
        <button className="primary-button" disabled={disabled || !!frameReviewError || !reference} onClick={continueToStars}>Continue to star selection <ArrowRight /></button>
      </> : <>
        <strong>{retained.length} of {review.frames.length} frames selected</strong>
        <label><input type="checkbox" checked={confirmed} disabled={disabled} onChange={(event) => setConfirmed(event.target.checked)} /> I matched the target and comparison stars to the finder chart and checked the observation settings.</label>
        {error && <p role="alert" className="field-note field-note--error">{error}</p>}
        {connected ? <button className="primary-button" disabled={disabled || !framesReviewed || !confirmed || !target || !comparisons.length || !retained.length} onClick={() => void start()}>{disabled ? <LoaderCircle className="spin" /> : <FlaskConical />}{disabled ? "Starting EXOTIC" : "Start EXOTIC"}<ArrowRight /></button> : <button className="primary-button" onClick={onConnect}><Radio /> Connect AAVSO <ArrowRight /></button>}
      </>}
    </div>
    {unseenFlagged && <FrameReviewConfirmation count={unseenFlagged.length} onClose={() => setUnseenFlagged(null)}
      onContinue={proceedToStars} onReview={() => {
        setFrameFilter("flagged"); moveToFrame(unseenFlagged[0]); setUnseenFlagged(null);
        requestAnimationFrame(() => { previewPanel.current?.focus({ preventScroll: true }); previewPanel.current?.scrollIntoView({ block: "start" }); });
      }} />}
  </section>;
}
