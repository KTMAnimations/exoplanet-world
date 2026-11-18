"use client";

import { memo, useEffect, useLayoutEffect, useMemo, useRef, type ReactNode, type RefObject } from "react";
import { RotateCcw, TriangleAlert, X } from "lucide-react";
import { frameReviewIndices, frameWarnings, type FrameReviewFilter, type ObservationFrame } from "@/lib/frame-review";

export type { FrameReviewFilter } from "@/lib/frame-review";

/** Shared guard: page-wide frame keys must not take over text entry, sliders or dialogs. */
export function ignoresFrameKeys(event: KeyboardEvent): boolean {
  if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing) return true;
  const target = event.target instanceof Element ? event.target : null;
  if (target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"], [role="slider"], [role="combobox"], dialog, [role="dialog"]')) return true;
  return Boolean(document.querySelector('dialog[open], [aria-modal="true"]'));
}

const noTransits: Record<string, string> = {};

type RowActions = { onFrame: (index: number) => void; toggle: (path: string) => void };

const FrameRow = memo(function FrameRow({ frame, frameIndex, warnings, active, activeRow, excluded, lastRetained, disabled, purpose, actions }: {
  frame: ObservationFrame; frameIndex: number; warnings: string[]; active: boolean; activeRow: RefObject<HTMLLIElement | null>;
  excluded: boolean; lastRetained: boolean; disabled: boolean; purpose: string; actions: RefObject<RowActions>;
}) {
  return <li ref={active ? activeRow : undefined} className={`frame-review-row${active ? " active" : ""}${warnings.length ? " flagged" : ""}${excluded ? " excluded" : ""}`}>
    <button className="frame-review-open" disabled={disabled} onClick={() => actions.current.onFrame(frameIndex)} aria-current={active ? "true" : undefined}
      aria-label={`Preview frame ${frameIndex + 1}: ${frame.name}`}>
      <span className="frame-review-row-head"><span>{String(frameIndex + 1).padStart(2, "0")}</span><strong title={frame.path}>{frame.name}</strong></span>
      <time className="frame-review-row-info">{frame.observed_at?.split("T").at(-1) ?? "Time unavailable"}</time>
      {frame.screening?.background_adu !== undefined && <span className="frame-review-row-info">{frame.screening.pixel_basis === "uploaded" ? "Uploaded background" : "Sky"} {frame.screening.background_adu.toFixed(1)} · noise {frame.screening.background_noise_adu?.toFixed(1)} {frame.screening.unit || "image units"}{frame.screening.background_deviation !== null && frame.screening.background_deviation !== undefined ? ` · ${frame.screening.background_deviation.toFixed(1)} deviations` : " · sequence comparison unavailable"}</span>}
      {!frame.error && !frame.calibration_error && frame.screening?.unavailable && <span className="frame-review-row-info">Background check unavailable: {frame.screening.unavailable}</span>}
      {warnings.map((warning) => <span className="frame-review-warning" key={warning}><TriangleAlert aria-hidden="true" />{warning}</span>)}
    </button>
    <label className="frame-review-include"><input type="checkbox" checked={!excluded}
      aria-label={`Include frame ${frameIndex + 1}: ${frame.name}`} title={`Include this frame in ${purpose}`}
      disabled={disabled || (!excluded && lastRetained)}
      onChange={() => actions.current.toggle(frame.path)} /></label>
  </li>;
});

export function FrameReviewList({ frames, reference, excluded, transits = noTransits, index, filter, disabled, checksPending = false, checksCompleted = 0, minimumRetained = 1, purpose = "EXOTIC", showChecks = true, keyboardShortcuts = true, title = "Observation frames", children, onFrame, onFilter, onExclusions, onSpace, spaceHelp }: {
  frames: ObservationFrame[]; reference?: ObservationFrame; excluded: string[]; transits?: Record<string, string>; index: number; disabled: boolean;
  filter: FrameReviewFilter; onFilter: (filter: FrameReviewFilter) => void;
  checksPending?: boolean;
  checksCompleted?: number;
  minimumRetained?: number; purpose?: string; showChecks?: boolean; keyboardShortcuts?: boolean; title?: string; children?: ReactNode;
  onFrame: (index: number) => void; onExclusions: (paths: string[]) => void;
  /** Space does this instead of toggling the current frame; spaceHelp describes it in the hint. */
  onSpace?: () => void; spaceHelp?: string;
}) {
  const activeFilter = filter === "all" ? "selected" : filter;
  const rows = useMemo(() => frames.map((frame, index) => ({ frame, index, warnings: frameWarnings(frame, reference, transits[frame.path]) })), [frames, reference, transits]);
  const flagged = rows.filter((row) => row.warnings.length);
  const pending = flagged.filter((row) => !excluded.includes(row.frame.path));
  const retained = frames.length - excluded.length;
  const visibleIndices = useMemo(() => frameReviewIndices(frames, reference, excluded, activeFilter, transits), [frames, reference, excluded, activeFilter, transits]);
  const visible = visibleIndices.map(i => rows[i]);
  const activeRow = useRef<HTMLLIElement>(null);
  const toggle = (path: string) => onExclusions(excluded.includes(path) ? excluded.filter(item => item !== path) : [...excluded, path]);
  const actions = useRef<RowActions>({ onFrame, toggle });
  // A playhead change only changes the previous and next active rows. Keep
  // their event handlers connected to the latest committed review choices.
  useLayoutEffect(() => { actions.current = { onFrame, toggle }; });

  useLayoutEffect(() => {
    // Scroll only the list. Moving the page would carry the image out of view during playback.
    const row = activeRow.current, list = row?.parentElement;
    if (!row || !list) return;
    const visible = list.getBoundingClientRect(), bounds = row.getBoundingClientRect();
    if (bounds.top < visible.top) list.scrollTop -= visible.top - bounds.top;
    else if (bounds.bottom > visible.bottom) list.scrollTop += bounds.bottom - visible.bottom;
  }, [index, activeFilter, excluded]);

  useEffect(() => {
    if (disabled || !keyboardShortcuts) return;
    const reviewKeys = (event: KeyboardEvent) => {
      if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", " "].includes(event.key) || ignoresFrameKeys(event)) return;
      const target = event.target instanceof Element ? event.target : null;
      if (event.key === " ") {
        // Preserve Space activation for other buttons, but toggle the displayed
        // frame when focus is on a frame row or the preview itself.
        if (target?.closest('button, a, summary') && !target.closest('.frame-review-open, .frame-list-filters')) return;
        event.preventDefault();
        if (event.repeat) return;
        if (onSpace) { onSpace(); return; }
        const frame = frames[index];
        if (!frame) return;
        const isExcluded = excluded.includes(frame.path);
        if (!isExcluded && retained <= minimumRetained) return;
        onExclusions(isExcluded ? excluded.filter(path => path !== frame.path) : [...excluded, frame.path]);
        return;
      }
      const previous = event.key === "ArrowLeft" || event.key === "ArrowUp";
      const next = previous ? visibleIndices.findLast(i => i < index) : visibleIndices.find(i => i > index);
      event.preventDefault();
      if (next !== undefined) onFrame(next);
    };
    window.addEventListener("keydown", reviewKeys);
    return () => window.removeEventListener("keydown", reviewKeys);
  }, [disabled, keyboardShortcuts, minimumRetained, frames, excluded, retained, index, visibleIndices, onFrame, onExclusions, onSpace]);

  return <aside className="review-frame-summary" aria-label="Frame exclusion">
    <h3>{title}</h3>
    <p aria-live="polite"><strong>{retained} / {frames.length}</strong> selected{showChecks && <> · <span className={flagged.length ? "frame-review-flagged" : undefined}><strong>{flagged.length}</strong> flagged</span></>}</p>
    {checksPending && <p className="review-help" role="status">Checking frames {checksCompleted} / {frames.length}…</p>}
    <div className="frame-bulk-actions">
      {showChecks && <button className="secondary-button" disabled={disabled || checksPending || !pending.length || retained - pending.length < minimumRetained}
        onClick={() => onExclusions([...excluded, ...pending.map((row) => row.frame.path)])}><X /> Exclude flagged ({pending.length})</button>}
      <button className="text-button" disabled={disabled || !excluded.length} onClick={() => onExclusions([])}><RotateCcw /> Restore all</button>
    </div>
    {showChecks && pending.length >= retained && <p className="review-help frame-review-flagged">All retained frames are flagged. Keep at least one frame, or upload a different dataset.</p>}
    <div className="record-tabs frame-list-filters" role="group" aria-label="Frame list filter">
      {(showChecks ? ["selected", "flagged", "excluded"] as const : ["selected", "excluded"] as const).map((value) => <button key={value} className={`${activeFilter === value ? "active" : ""}${value === "flagged" && flagged.length ? " frame-review-flagged" : ""}`}
        aria-pressed={activeFilter === value} disabled={disabled} onClick={() => onFilter(value)}>{value === "selected" ? excluded.length ? "Selected" : "All" : value === "flagged" ? "Flagged" : "Excluded"}</button>)}
    </div>
    {keyboardShortcuts && <p className="review-help">Arrow keys browse this list. {spaceHelp ?? "Space toggles the current frame."}</p>}
    <ul className="frame-review-list" aria-label="Observation frames">
      {visible.map(({ frame, index: frameIndex, warnings }) => <FrameRow key={frame.path}
        frame={frame} frameIndex={frameIndex} warnings={warnings} active={frameIndex === index} activeRow={activeRow}
        excluded={excluded.includes(frame.path)} lastRetained={retained <= minimumRetained} disabled={disabled}
        purpose={purpose} actions={actions} />)}
      {!visible.length && <li className="frame-review-empty">{activeFilter === "flagged" ? "No frames flagged by the automatic checks." : activeFilter === "selected" ? "No selected frames." : "No excluded frames."}</li>}
    </ul>
    {showChecks && <details className="frame-review-help"><summary>About frame checks</summary>
      <p>Background checks use reduction images, comparing at least five frames with matching exposure, detector settings and calibration steps. Flags need review. Frames are excluded automatically only when another planet in the system may be in transit and its dip cannot overlap your planet’s.</p>
    </details>}
    {children}
  </aside>;
}
