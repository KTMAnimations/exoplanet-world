"use client";

import { RotateCcw, TriangleAlert, X } from "lucide-react";
import { frameWarnings, type ObservationFrame } from "@/lib/frame-review";

export type FrameReviewFilter = "selected" | "all" | "flagged" | "excluded";

export function FrameReviewList({ frames, reference, excluded, index, filter, disabled, checksPending = false, onFrame, onFilter, onExclusions }: {
  frames: ObservationFrame[]; reference?: ObservationFrame; excluded: string[]; index: number; disabled: boolean;
  filter: FrameReviewFilter; onFilter: (filter: FrameReviewFilter) => void;
  checksPending?: boolean;
  onFrame: (index: number) => void; onExclusions: (paths: string[]) => void;
}) {
  const activeFilter = filter === "all" ? "selected" : filter;
  const rows = frames.map((frame, index) => ({ frame, index, warnings: frameWarnings(frame, reference) }));
  const flagged = rows.filter((row) => row.warnings.length);
  const pending = flagged.filter((row) => !excluded.includes(row.frame.path));
  const retained = frames.length - excluded.length;
  const visible = rows.filter((row) => activeFilter === "selected" ? !excluded.includes(row.frame.path) : activeFilter === "flagged" ? row.warnings.length : excluded.includes(row.frame.path));

  return <aside className="review-frame-summary" aria-label="Frame exclusion">
    <h3>Observation frames</h3>
    <p aria-live="polite"><strong>{retained} / {frames.length}</strong> selected · <span className={flagged.length ? "frame-review-flagged" : undefined}><strong>{flagged.length}</strong> flagged</span></p>
    {checksPending && <p className="review-help" role="status">Preparing calibration and background checks… You can browse frames while preparation continues.</p>}
    <div className="frame-bulk-actions">
      <button className="secondary-button" disabled={disabled || checksPending || !pending.length || pending.length >= retained}
        onClick={() => onExclusions([...excluded, ...pending.map((row) => row.frame.path)])}><X /> Exclude flagged ({pending.length})</button>
      <button className="text-button" disabled={disabled || !excluded.length} onClick={() => onExclusions([])}><RotateCcw /> Restore all</button>
    </div>
    {pending.length >= retained && <p className="review-help frame-review-flagged">All retained frames are flagged. Keep at least one frame, or upload a different dataset.</p>}
    <div className="record-tabs frame-list-filters" role="group" aria-label="Frame list filter">
      {(["selected", "flagged", "excluded"] as const).map((value) => <button key={value} className={`${activeFilter === value ? "active" : ""}${value === "flagged" && flagged.length ? " frame-review-flagged" : ""}`}
        aria-pressed={activeFilter === value} disabled={disabled} onClick={() => onFilter(value)}>{value === "selected" ? excluded.length ? "Selected" : "All" : value === "flagged" ? "Flagged" : "Excluded"}</button>)}
    </div>
    <ul className="frame-review-list" aria-label="Observation frames">
      {visible.map(({ frame, index: frameIndex, warnings }) => <li key={frame.path} className={`frame-review-row${frameIndex === index ? " active" : ""}${warnings.length ? " flagged" : ""}${excluded.includes(frame.path) ? " excluded" : ""}`}>
        <button className="frame-review-open" disabled={disabled} onClick={() => onFrame(frameIndex)} aria-current={frameIndex === index ? "true" : undefined}
          aria-label={`Preview frame ${frameIndex + 1}: ${frame.name}`}>
          <span className="frame-review-row-head"><span>{String(frameIndex + 1).padStart(2, "0")}</span><strong title={frame.path}>{frame.name}</strong></span>
          <time className="frame-review-row-info">{frame.observed_at?.split("T").at(-1) ?? "Time unavailable"}</time>
          {frame.screening?.background_adu !== undefined && <span className="frame-review-row-info">{frame.screening.pixel_basis === "uploaded" ? "Uploaded background" : "Sky"} {frame.screening.background_adu.toFixed(1)} ADU · noise {frame.screening.background_noise_adu?.toFixed(1)} ADU{frame.screening.background_deviation !== null && frame.screening.background_deviation !== undefined ? ` · ${frame.screening.background_deviation.toFixed(1)} deviations` : " · sequence comparison unavailable"}</span>}
          {!frame.error && !frame.calibration_error && frame.screening?.unavailable && <span className="frame-review-row-info">Background check unavailable: {frame.screening.unavailable}</span>}
          {warnings.map((warning) => <span className="frame-review-warning" key={warning}><TriangleAlert aria-hidden="true" />{warning}</span>)}
        </button>
        <label className="frame-review-include"><input type="checkbox" checked={!excluded.includes(frame.path)}
          aria-label={`Include frame ${frameIndex + 1}: ${frame.name}`} title="Include this frame in EXOTIC"
          disabled={disabled || (!excluded.includes(frame.path) && retained === 1)}
          onChange={() => onExclusions(excluded.includes(frame.path) ? excluded.filter((path) => path !== frame.path) : [...excluded, frame.path])} /></label>
      </li>)}
      {!visible.length && <li className="frame-review-empty">{activeFilter === "flagged" ? "No frames flagged by the automatic checks." : activeFilter === "selected" ? "No selected frames." : "No excluded frames."}</li>}
    </ul>
    <details className="frame-review-help"><summary>About frame checks</summary>
      <p>Background checks use reduction images, comparing at least five frames with matching exposure, detector settings and calibration steps. Flags need review; frames are never excluded automatically.</p>
    </details>
  </aside>;
}
