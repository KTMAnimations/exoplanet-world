"use client";

import { useState } from "react";
import { RotateCcw, TriangleAlert, X } from "lucide-react";
import { frameWarnings, type ObservationFrame } from "@/lib/frame-review";

export function FrameReviewList({ frames, reference, excluded, index, disabled, onFrame, onExclusions }: {
  frames: ObservationFrame[]; reference?: ObservationFrame; excluded: string[]; index: number; disabled: boolean;
  onFrame: (index: number) => void; onExclusions: (paths: string[]) => void;
}) {
  const [filter, setFilter] = useState<"all" | "flagged" | "excluded">("all");
  const rows = frames.map((frame, index) => ({ frame, index, warnings: frameWarnings(frame, reference) }));
  const flagged = rows.filter((row) => row.warnings.length);
  const pending = flagged.filter((row) => !excluded.includes(row.frame.path));
  const retained = frames.length - excluded.length;
  const visible = rows.filter((row) => filter === "all" || (filter === "flagged" ? row.warnings.length : excluded.includes(row.frame.path)));

  return <aside className="review-frame-summary" aria-label="Frame exclusion">
    <h3>Observation frames</h3>
    <p aria-live="polite"><strong>{retained}</strong> kept · <strong>{excluded.length}</strong> excluded · <strong>{flagged.length}</strong> flagged</p>
    <div className="frame-bulk-actions">
      <button className="secondary-button" disabled={disabled || !pending.length || pending.length >= retained}
        onClick={() => onExclusions([...excluded, ...pending.map((row) => row.frame.path)])}><X /> Exclude flagged ({pending.length})</button>
      <button className="text-button" disabled={disabled || !excluded.length} onClick={() => onExclusions([])}><RotateCcw /> Restore all</button>
    </div>
    {pending.length >= retained && <p className="review-help">All retained frames are flagged. Keep at least one frame, or upload a different dataset.</p>}
    <div className="record-tabs frame-list-filters" role="group" aria-label="Frame list filter">
      {(["all", "flagged", "excluded"] as const).map((value) => <button key={value} className={filter === value ? "active" : ""}
        aria-pressed={filter === value} disabled={disabled} onClick={() => setFilter(value)}>{value === "all" ? "All" : value === "flagged" ? "Flagged" : "Excluded"} ({value === "all" ? frames.length : value === "flagged" ? flagged.length : excluded.length})</button>)}
    </div>
    <ul className="frame-review-list" aria-label="Observation frames">
      {visible.map(({ frame, index: frameIndex, warnings }) => <li key={frame.path} className={frameIndex === index ? "frame-review-row active" : "frame-review-row"}>
        <div className="frame-review-row-head">
          <button className="frame-review-open" disabled={disabled} onClick={() => onFrame(frameIndex)} aria-current={frameIndex === index ? "true" : undefined}
            aria-label={`Preview frame ${frameIndex + 1}: ${frame.name}`}><span>{String(frameIndex + 1).padStart(2, "0")}</span><strong title={frame.path}>{frame.name}</strong></button>
          <label className="frame-review-exclude"><input type="checkbox" checked={excluded.includes(frame.path)}
            aria-label={`Exclude frame ${frameIndex + 1}: ${frame.name}`} disabled={disabled || (!excluded.includes(frame.path) && retained === 1)}
            onChange={() => onExclusions(excluded.includes(frame.path) ? excluded.filter((path) => path !== frame.path) : [...excluded, frame.path])} /> Exclude</label>
        </div>
        <div className="frame-review-row-info"><time>{frame.observed_at?.split("T").at(-1) ?? "Time unavailable"}</time><span>{excluded.includes(frame.path) ? "Excluded" : warnings.length ? "Flagged · kept" : "Kept"}</span></div>
        {warnings.map((warning) => <p className="frame-review-warning" key={warning}><TriangleAlert aria-hidden="true" />{warning}</p>)}
      </li>)}
      {!visible.length && <li className="frame-review-empty">{filter === "flagged" ? "No frames flagged by the automatic checks." : "No excluded frames."}</li>}
    </ul>
    <p className="review-help">Flags check readable pixels and image dimensions. They do not assess clouds, focus or tracking. No frames are excluded until you choose.</p>
    <h3>First retained frame</h3><p>{reference?.name}</p>
    <p className="review-help">Changing this frame clears your star selections.</p>
  </aside>;
}
