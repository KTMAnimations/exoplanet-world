"use client";

import { useObservationFetch } from "@/lib/execution-context";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { LoaderCircle } from "lucide-react";
import type { Pixel } from "@/lib/reduction-selection";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { validateAidReference, type ReferenceActivity } from "@/lib/reference-aids";
import { useSpreadFrames } from "@/lib/star-check-frames";
import { backgroundTimeout } from "@/lib/background-timer";

type SuggestedStar = { pixel: Pixel; label: string; source: string; fwhm: number | null; snr: number | null; masked_majority?: boolean;
  magnitude: number | null; magnitude_band: string | null; reasons: string[] };
type Suggestions = { state: "idle" | "queued" | "solving" | "succeeded" | "failed" | "cancelled";
  reference_file: string; frame_review_revision: string; planet_name: string; width: number; height: number;
  target: Pixel; filter_name: string; calibrated: boolean; method: string; message: string;
  completed_frames?: number; total_frames?: number; started_at?: number;
  stars: SuggestedStar[]; warnings?: string[]; rejected?: { label: string; reason: string; pixel?: Pixel }[] };
//source name unless label has it
const starName = (star: SuggestedStar) => !star.source || star.label.toLowerCase().startsWith(star.source.toLowerCase().split(" ")[0]) ? star.label : `${star.source} ${star.label}`;
//one line per star
function starDetail(star: SuggestedStar) {
  const reasons = (star.reasons ?? []).filter(reason => reason !== "Passes preview checks")
    .map(reason => reason.replace(/^Preview measurement unavailable: /, "Unmeasured: "));
  return [
    typeof star.snr === "number" ? `SNR ${Math.round(star.snr)}${typeof star.fwhm === "number" ? ` · FWHM ${star.fwhm.toFixed(1)} px` : ""}`
      : reasons.some(reason => reason.startsWith("Unmeasured")) ? null : "Signal unmeasured",
    typeof star.magnitude === "number" ? `${star.magnitude_band} ${star.magnitude.toFixed(1)}` : null,
    ...reasons,
  ].filter(Boolean).join(" · ");
}
type Reference = { reference_file: string; frame_review_revision: string; width: number; height: number };
export type SuggestedMarker = { pixel: Pixel; label: string; kind: "suggested-comparison" };
export type SuggestionRequest = Pick<Reference, "reference_file" | "frame_review_revision"> & {
  planet_name: string; calibrated: boolean; wcsDigest?: string; target: Pixel;
};

export function ComparisonSuggestions({ jobId, reference, planetName, target, filterName, calibrated, ready, disabled, onApply, wcsDigest, onMarkers, selectedComparisons = [], comparisonLabels = [], onRemove, onActivity, autoRequest, auto = false }: {
  jobId: string; reference: Reference; planetName: string; target: Pixel | null; filterName: string; calibrated: boolean;
  ready: boolean; disabled: boolean; onApply: (pixels: Pixel[]) => void;
  selectedComparisons?: Pixel[];
  comparisonLabels?: string[]; onRemove?: (pixel: Pixel) => void; onActivity?: (activity: ReferenceActivity | null) => void;
  wcsDigest?: string; onMarkers?: (markers: SuggestedMarker[]) => void;
  autoRequest?: SuggestionRequest | null;
  //auto mode checks a spread of frames
  auto?: boolean;
}) {
  const fetch = useObservationFetch();
  const { spreadFrames, setSpreadFrames } = useSpreadFrames(auto);
  const [method, setMethod] = useState("hybrid");
  const [result, setResult] = useState<Suggestions | null>(null);
  const [resultIdentity, setResultIdentity] = useState("");
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState("");
  const [submission, setSubmission] = useState<{ key: string; attempts: number; problem?: string } | null>(null);
  const identity = JSON.stringify([jobId, reference.reference_file, reference.frame_review_revision, planetName, target, filterName, calibrated, method, wcsDigest, spreadFrames]);
  const currentIdentity = useRef(identity);
  const consumedRequest = useRef<SuggestionRequest | null>(null);
  const pendingAcceptance = useRef<string | null>(null);
  useLayoutEffect(() => { currentIdentity.current = identity; }, [identity]);
  const matches = (next: Suggestions) => next.target[0] === target?.[0] && next.target[1] === target?.[1]
    && next.filter_name === filterName && next.calibrated === calibrated && next.method === method
    && next.reference_file === reference.reference_file && next.frame_review_revision === reference.frame_review_revision && next.planet_name === planetName;
  const current = ready && resultIdentity === identity && result && matches(result) ? result : null;
  const isSelected = (pixel: Pixel) => selectedComparisons.some(point => Math.hypot(point[0] - pixel[0], point[1] - pixel[1]) < 6);
  const selectedLabel = (pixel: Pixel) => {
    const index = selectedComparisons.findIndex(point => Math.hypot(point[0] - pixel[0], point[1] - pixel[1]) < 6);
    return index < 0 ? null : comparisonLabels[index] ?? `C${index + 1}`;
  };
  const toggle = (pixel: Pixel) => { if (isSelected(pixel)) onRemove?.(pixel); else onApply([pixel]); };
  const remaining = current?.stars.filter(star => !isSelected(star.pixel)) ?? [];
  const running = current?.state === "queued" || current?.state === "solving" ? current : null;
  const active = starting || !!running;
  const canSuggest = ready && target && filterName.trim();
  const prerequisite = !target ? "Select a target first." : !ready ? "Plate solve the displayed frame first." : !filterName.trim() ? "Set the observation filter first." : "";
  const targetX = target?.[0], targetY = target?.[1];

  useEffect(() => {
    onMarkers?.(current?.state === "succeeded" ? current.stars.map((star, index) => ({ pixel: star.pixel, label: `S${index + 1}`, kind: "suggested-comparison" })) : []);
    return () => onMarkers?.([]);
  }, [current, onMarkers]);

  useEffect(() => {
    if (!ready || targetX === undefined || targetY === undefined || !filterName.trim()) return;
    const abort = new AbortController();
    let cancelPoll: (() => void) | undefined;
    const poll = async () => {
      try {
        const search = new URLSearchParams({ reference_file: reference.reference_file, revision: reference.frame_review_revision,
          planet_name: planetName, target_x: String(targetX), target_y: String(targetY), filter_name: filterName,
          calibrated: String(calibrated), method, ...(wcsDigest ? { wcs_digest: wcsDigest } : {}), ...(spreadFrames ? { spread_frames: "true" } : {}) });
        const response = await fetch(`/api/jobs/${jobId}/selection/suggestions?${search}`, { cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(45_000)]) });
        const next = await readApiResponse<Suggestions>(response, "Could not check star suggestions");
        validateAidReference(next, { ...reference, planet_name: planetName });
        if (abort.signal.aborted || currentIdentity.current !== identity) return;
        setResult(next); setResultIdentity(identity); setError("");
        if (next.state === "queued" || next.state === "solving") {
          if (response.whenUpdated) response.whenUpdated(abort.signal, poll, 3000);
          else cancelPoll = backgroundTimeout(poll, 3000);
        }
      } catch (reason) {
        if (!abort.signal.aborted) {
          setError(apiErrorMessage(reason, "Could not check star suggestions"));
          cancelPoll = backgroundTimeout(poll, 6000);
        }
      }
    };
    void poll();
    return () => { abort.abort(); cancelPoll?.(); };
  }, [fetch, jobId, reference, planetName, targetX, targetY, filterName, calibrated, method, wcsDigest, spreadFrames, ready, identity, active]);

  const suggest = useCallback(async () => {
    if (!canSuggest) return;
    pendingAcceptance.current = identity;
    if (auto) setSubmission(previous => ({ key: identity, attempts: previous?.key === identity ? previous.attempts + 1 : 1 }));
    setStarting(true); setError("");
    try {
      const response = await fetch(`/api/jobs/${jobId}/selection/suggestions`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reference_file: reference.reference_file, revision: reference.frame_review_revision, planet_name: planetName,
          target, filter_name: filterName, calibrated, method, ...(wcsDigest ? { wcs_digest: wcsDigest } : {}), ...(spreadFrames ? { spread_frames: true } : {}) }), signal: AbortSignal.timeout(30_000), keepalive: true });
      const next = await readApiResponse<Suggestions>(response, "Could not suggest comparison stars");
      validateAidReference(next, { ...reference, planet_name: planetName });
      if (currentIdentity.current === identity) { setResult(next); setResultIdentity(identity); }
    } catch (reason) {
      if (currentIdentity.current === identity) {
        const message = apiErrorMessage(reason, "Could not suggest comparison stars");
        if (auto) setSubmission(previous => previous?.key === identity ? { ...previous, problem: message } : previous);
        else pendingAcceptance.current = null;
        setError(message);
      }
    } finally { setStarting(false); }
  }, [auto, fetch, canSuggest, jobId, reference, planetName, target, filterName, calibrated, method, wcsDigest, spreadFrames, identity]);

  useEffect(() => {
    if (!autoRequest || consumedRequest.current === autoRequest || disabled || starting || !canSuggest || (!current && !error)
      || autoRequest.reference_file !== reference.reference_file || autoRequest.frame_review_revision !== reference.frame_review_revision
      || autoRequest.planet_name !== planetName || autoRequest.calibrated !== calibrated || autoRequest.wcsDigest !== wcsDigest
      || autoRequest.target[0] !== targetX || autoRequest.target[1] !== targetY) return;
    //join work started on exclude frames
    if (current && ["succeeded", "queued", "solving"].includes(current.state)) {
      consumedRequest.current = autoRequest;
      pendingAcceptance.current = identity;
      return;
    }
    //wait for parent to accept target
    let cancelled = false;
    void Promise.resolve().then(() => {
      if (cancelled || consumedRequest.current === autoRequest) return;
      consumedRequest.current = autoRequest;
      void suggest();
    });
    return () => { cancelled = true; };
  }, [autoRequest, disabled, starting, current, error, identity, canSuggest, reference, planetName, calibrated, wcsDigest, targetX, targetY, suggest]);
  useEffect(() => {
    if (starting || disabled || current?.state !== "succeeded" || pendingAcceptance.current !== identity) return;
    pendingAcceptance.current = null;
    //prefer measurements spanning the night
    const usable = auto && autoRequest && !selectedComparisons.length ? current.stars.filter(star => !star.masked_majority) : current.stars;
    const pixels = (usable.length >= 2 ? usable : current.stars).filter(star => !selectedComparisons.some(point => Math.hypot(point[0] - star.pixel[0], point[1] - star.pixel[1]) < 6))
      .slice(0, Math.max(0, 10 - selectedComparisons.length)).map(star => star.pixel);
    if (pixels.length) onApply(pixels);
  }, [auto, current, identity, starting, disabled, selectedComparisons, onApply, autoRequest]);

  const requestMatches = auto && !!autoRequest && autoRequest.reference_file === reference.reference_file
    && autoRequest.frame_review_revision === reference.frame_review_revision && autoRequest.planet_name === planetName
    && autoRequest.calibrated === calibrated && autoRequest.wcsDigest === wcsDigest
    && autoRequest.target[0] === targetX && autoRequest.target[1] === targetY;
  const sent = submission?.key === identity ? submission : null;
  const empty = requestMatches && current?.state === "succeeded" && !current.stars.length;
  const catalogIssue = empty && current?.warnings?.find(text => /lookup failed|lookup is unavailable/i.test(text));
  const failed = requestMatches && !active && !disabled && canSuggest && current?.state !== "cancelled"
    && (current?.state === "failed" || current?.state !== "succeeded" && sent?.problem);
  const attempts = sent?.attempts ?? 0;
  const retry = Boolean(failed && attempts < 3);
  useEffect(() => {
    if (!retry || consumedRequest.current !== autoRequest) return;
    return backgroundTimeout(() => {
      if (currentIdentity.current === identity && consumedRequest.current === autoRequest) void suggest();
    }, attempts < 2 ? 3000 : 10_000);
  }, [retry, attempts, autoRequest, identity, suggest]);
  const completed = running?.completed_frames, total = running?.total_frames;
  const startedAt = running?.started_at === undefined ? undefined : running.started_at * 1000;
  const activityMessage = total && total > 0 && completed !== undefined ? "Checking comparison stars…"
    : running?.message || "Checking comparison stars…";
  const problem = catalogIssue || (failed && !retry ? sent?.problem || current?.message || "Comparison-star check failed." : "");
  useEffect(() => {
    onActivity?.(active ? { message: activityMessage, completed, total, blocking: false, startedAt }
      : retry ? { message: "Retrying comparison-star check…", blocking: false }
      : problem ? { message: problem, comparison: "failed", blocking: false }
      : empty ? { message: "No comparison stars passed the checks.", comparison: "empty", blocking: false } : null);
  }, [onActivity, active, activityMessage, completed, total, startedAt, retry, problem, empty]);
  useEffect(() => () => onActivity?.(null), [onActivity]);

  //star caveats already shown on its row
  const notes = (current?.warnings ?? []).filter(warning => ![
    "This filter has no exact catalog-band mapping. Catalog magnitudes will not be treated as measurements in your filter.",
    "Observation date is missing; Gaia proper-motion correction was skipped.",
  ].includes(warning) && !(current?.stars ?? []).some(star => warning.startsWith(`${star.label}: `)));
  return <div className="comparison-suggestions">
    <div className="reference-aid-buttons">
      <label>Suggestions <select value={method} disabled={disabled || active} onChange={(event) => setMethod(event.target.value)}>
        <option value="hybrid">AAVSO + Gaia</option><option value="aavso">AAVSO</option><option value="gaia">Gaia</option>
      </select></label>
      <button className="secondary-button" disabled={disabled || !canSuggest || active} onClick={suggest}>{active && <LoaderCircle className="spin" />}{active ? "Checking comparison stars…" : "Suggest comparison stars"}</button>
      <label className="reference-aid-toggle"><input type="checkbox" checked={spreadFrames} disabled={disabled || active || auto}
        onChange={event => setSpreadFrames(event.target.checked)} />Check a spread of frames</label>
    </div>
    {prerequisite && <p className="reference-aid-note">{prerequisite}</p>}
    {current?.message && <p role="status" className="reference-aid-note">{current.message}</p>}
    {current?.state === "succeeded" && current.stars.length > 0 && <>
      <p className="reference-aid-note">Suggested comparisons · purple circles before selection, yellow after selection</p>
      <ul className="review-star-list" aria-label="Suggested comparison stars">{current.stars.map((star, index) => <li key={`${star.pixel[0]}-${star.pixel[1]}`}>
        <span><span className="comparison-star-name"><strong className={`comparison-star-id${isSelected(star.pixel) ? "" : " comparison-star-id--suggested"}`}>{selectedLabel(star.pixel) ?? `S${index + 1}`}</strong><span>{starName(star)}</span></span><small>{starDetail(star)}</small>
          </span>
        <button className="secondary-button" aria-pressed={isSelected(star.pixel)} aria-label={isSelected(star.pixel) ? `Remove comparison star ${selectedLabel(star.pixel)}: ${star.label}` : `Add suggested star S${index + 1}: ${star.label}`} disabled={disabled || (isSelected(star.pixel) ? !onRemove : selectedComparisons.length >= 10)} onClick={() => toggle(star.pixel)}>{isSelected(star.pixel) ? `Remove ${selectedLabel(star.pixel)}` : "Add"}</button>
      </li>)}</ul>
      <button className="secondary-button" disabled={disabled || !remaining.length} onClick={() => onApply(remaining.map((star) => star.pixel))}>{remaining.length ? "Add suggested stars" : "Suggested stars added"}</button>
    </>}
    {notes.length > 0 && <details><summary>Notes ({notes.length})</summary>{notes.map(warning => <p className="reference-aid-note" key={warning}>{warning}</p>)}</details>}
    {!!current?.rejected?.length && <details className="comparison-rejected"><summary>Other candidates ({current.rejected.length})</summary><p className="reference-aid-note">Additional candidates and coordinate checks. EXOTIC accepts up to ten comparisons.</p><ul className="review-star-list" aria-label="Other catalog candidates">{current.rejected.map((star, index) => <li key={index}><span><span className="comparison-star-name">{star.pixel && selectedLabel(star.pixel) && <strong className="comparison-star-id">{selectedLabel(star.pixel)}</strong>}<span>{star.label}</span></span><small>{star.reason}</small>{star.pixel && <small>X {star.pixel[0]} · Y {star.pixel[1]}</small>}</span>{star.pixel && <button className="secondary-button" aria-pressed={isSelected(star.pixel)} aria-label={isSelected(star.pixel) ? `Remove comparison star ${selectedLabel(star.pixel)}: ${star.label}` : `Add alternative: ${star.label}`} disabled={disabled || (isSelected(star.pixel) ? !onRemove : selectedComparisons.length >= 10)} onClick={() => toggle(star.pixel!)}>{isSelected(star.pixel) ? `Remove ${selectedLabel(star.pixel)}` : "Add alternative"}</button>}</li>)}</ul></details>}
    {error && <p className="star-error" role="alert">{error}</p>}
  </div>;
}
