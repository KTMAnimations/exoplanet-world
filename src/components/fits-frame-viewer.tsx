"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent, type ReactNode } from "react";
import { ChevronLeft, ChevronRight, LoaderCircle, Maximize, ZoomIn, ZoomOut } from "lucide-react";
import type { FramePreview } from "@/lib/frames";
import { pixelsForFrame, displayRgba, fitsClickPixel, fitsPointerDragged, fitsMarkerPosition, type DisplayStretch, type FitsDisplaySettings } from "@/lib/fits-display";

const number = (value: number) => Number.isFinite(value) ? new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 }).format(value) : "—";

function CutoffInput({ label, value, disabled, onCommit }: {
  label: string; value: number; disabled: boolean; onCommit: (value: number) => boolean;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const commit = () => {
    const parsed = draft?.trim() ? Number(draft) : NaN;
    if (Number.isFinite(parsed) && onCommit(parsed)) { setDraft(null); return; }
    setDraft(null);
  };
  return <label>{label}<input type="number" step="any" aria-label={`${label} pixel value`} disabled={disabled}
    value={draft ?? String(Number(value.toPrecision(12)))} onFocus={() => setDraft(String(value))}
    onChange={(event) => setDraft(event.target.value)} onBlur={() => { if (draft !== null) commit(); }}
    onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); commit(); } if (event.key === "Escape") setDraft(null); }} /></label>;
}

export function FitsFrameViewer({ preview, display, onDisplayChange, frameCount, frameIndex, onFrame, disabled: locked, excluded, loading, loadError,
  onSelectPixel, markers = [], selectionLabel, showFrameNavigation = true, viewportAspectRatio, preserveWhileLoading = false, children,
}: {
  preview: FramePreview; display: FitsDisplaySettings; onDisplayChange: (settings: FitsDisplaySettings) => void;
  frameCount: number; frameIndex: number;
  onFrame: (index: number) => void; disabled: boolean; excluded: boolean; loading: boolean; loadError: string;
  onSelectPixel?: (pixel: [number, number]) => void;
  markers?: { pixel: [number, number]; label: string; kind: "target" | "comparison" | "catalog-target" | "catalog-comparison" | "suggested-comparison" }[];
  selectionLabel?: string; showFrameNavigation?: boolean; viewportAspectRatio?: number; preserveWhileLoading?: boolean;
  children?: ReactNode;
}) {
  const disabled = locked || loading || !!loadError;
  const canvas = useRef<HTMLCanvasElement>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x: number; y: number; left: number; top: number; moved: boolean } | null>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const { mode, stretch, inverted, zoom } = display;
  const changeDisplay = (changes: Partial<FitsDisplaySettings>) => onDisplayChange({ ...display, ...changes });
  const [cursor, setCursor] = useState<{ preview: FramePreview; x: number; y: number; value: number; left: number; top: number; clientX: number; clientY: number } | null>(null);
  const [error, setError] = useState("");
  const decoded = useMemo(() => {
    try {
      return { pixels: pixelsForFrame(preview), error: "" };
    } catch (reason) { return { pixels: null, error: reason instanceof Error ? reason.message : "Could not decode this FITS frame." }; }
  }, [preview]);
  const limits: [number, number] = mode === "full" ? [preview.minimum, preview.maximum] : mode === "fixed" && display.limits ? display.limits : preview.auto_limits;
  const [black, white] = limits;

  useLayoutEffect(() => {
    if (!decoded.pixels || !canvas.current) return;
    const context = canvas.current.getContext("2d");
    if (!context) return;
    const image = context.createImageData(preview.width, preview.height);
    image.data.set(displayRgba(decoded.pixels, preview.width, preview.height, black, white, stretch, inverted));
    context.putImageData(image, 0, 0);
  }, [decoded, preview.width, preview.height, black, white, stretch, inverted]);

  useEffect(() => {
    const element = viewport.current;
    if (!element) return;
    const observer = new ResizeObserver(() => setSize({ width: element.clientWidth, height: element.clientHeight }));
    observer.observe(element);
    return () => observer.disconnect();
  }, [decoded.error]);

  const edit = (next: [number, number]) => {
    if (!next.every(Number.isFinite) || next[0] >= next[1]) { setError("Black must be lower than white."); return false; }
    changeDisplay({ limits: next, mode: "fixed" }); setError(""); return true;
  };
  const span = preview.maximum - preview.minimum;
  const step = Math.max(span / 10000, Number.EPSILON * Math.max(1, Math.abs(preview.maximum)) * 8);
  const fraction = (value: number) => span ? Math.max(0, Math.min(1, (value - preview.minimum) / span)) : .5;
  const histogramPeak = Math.max(1, ...preview.histogram.counts);
  const selectedStyle = { left: `${fraction(black) * 100}%`, width: `${Math.max(0, fraction(white) - fraction(black)) * 100}%` };
  const fit = size.width && size.height ? Math.min(size.width / preview.width, size.height / preview.height) : 1;
  const imageStyle: CSSProperties = size.width ? { width: preview.width * fit * zoom, height: preview.height * fit * zoom } : { width: "100%" };
  const averagedPreview = preview.sample_method === "mean" && (preview.sample_stride ?? 1) > 1;
  const updateCursor = (clientX: number, clientY: number) => {
    if (!decoded.pixels || loading || loadError || !canvas.current) return;
    const bounds = canvas.current.getBoundingClientRect();
    const point = fitsClickPixel(decoded.pixels, preview.width, preview.height, bounds, clientX, clientY);
    const stride = preview.sample_stride ?? 1;
    setCursor(point ? { preview, ...point, x: point.x * stride, y: point.y * stride, left: clientX - bounds.left, top: clientY - bounds.top, clientX, clientY } : null);
  };
  const movePointer = (event: PointerEvent<HTMLCanvasElement>) => {
    if (!decoded.pixels || loading || loadError) return;
    if (drag.current) {
      drag.current.moved ||= fitsPointerDragged(drag.current, event.clientX, event.clientY);
      if (zoom > 1 && drag.current.moved && viewport.current) {
        viewport.current.scrollLeft = drag.current.left - (event.clientX - drag.current.x);
        viewport.current.scrollTop = drag.current.top - (event.clientY - drag.current.y);
      }
    }
    updateCursor(event.clientX, event.clientY);
  };
  const releasePointer = (event: PointerEvent<HTMLCanvasElement>) => {
    const start = drag.current;
    drag.current = null;
    movePointer(event);
    if (!start || start.moved || fitsPointerDragged(start, event.clientX, event.clientY)
      || disabled || preview.resolution === "preview" || !decoded.pixels || !onSelectPixel) return;
    const point = fitsClickPixel(decoded.pixels, preview.width, preview.height,
      event.currentTarget.getBoundingClientRect(), event.clientX, event.clientY);
    if (point) onSelectPixel([point.x, point.y]);
  };
  const visibleCursor = !loading && !loadError && cursor?.preview === preview ? cursor : null;
  // Overview blocks are averaged for display; their values are not individual
  // source pixels. Keep the pointer visible without presenting an exact readout.
  const currentCursor = !averagedPreview ? visibleCursor : null;

  return <div className="fits-viewer" aria-label="FITS image display" aria-busy={loading}>
    <div className="fits-readout"><span>{preview.source_width ?? preview.width} × {preview.source_height ?? preview.height}{preview.resolution === "preview" && <small> Preview</small>}</span><span>X <output>{currentCursor?.x ?? "—"}</output></span><span>Y <output>{currentCursor?.y ?? "—"}</output></span><span>Value <output>{currentCursor ? number(currentCursor.value) : "—"}</output>{preview.unit && <small>{preview.unit}</small>}</span></div>
    <div data-review-ui className="fits-display-toolbar" role="group" aria-label="Image display controls">
      <button disabled={disabled} aria-pressed={mode === "auto"} title="Set black and white levels for each frame, keeping the sky dark and preserving star detail" onClick={() => { changeDisplay({ mode: "auto" }); setError(""); }}>Auto</button>
      <button disabled={disabled} aria-pressed={mode === "full"} title="Use each frame's minimum and maximum pixel values" onClick={() => { changeDisplay({ mode: "full" }); setError(""); }}>Full range</button>
      <button disabled={disabled || black >= white} aria-pressed={mode === "fixed"} title="Use the same black and white levels across frames" onClick={() => edit([black, white])}>Manual</button>
      <label>Scale<select aria-label="Intensity scale" value={stretch} disabled={disabled} onChange={(event) => changeDisplay({ stretch: event.target.value as DisplayStretch })}><option value="linear">Linear</option><option value="sqrt">Sqrt</option><option value="log">Log</option><option value="asinh">Asinh</option></select></label>
      <button disabled={disabled} aria-pressed={inverted} onClick={() => changeDisplay({ inverted: !inverted })}>Invert</button>
      <div className="fits-zoom"><button disabled={disabled || zoom <= 1} aria-label="Zoom out" onClick={() => changeDisplay({ zoom: Math.max(1, zoom / 2) })}><ZoomOut /></button><button disabled={disabled} aria-label="Fit image to window" onClick={() => { changeDisplay({ zoom: 1 }); viewport.current?.scrollTo(0, 0); }}><Maximize />Fit</button><button disabled={disabled || zoom >= 8} aria-label="Zoom in" onClick={() => changeDisplay({ zoom: Math.min(8, zoom * 2) })}><ZoomIn /></button></div>
    </div>
    <div ref={viewport} className={`fits-viewport${zoom > 1 ? " fits-viewport--zoomed" : ""}`} style={{ aspectRatio: viewportAspectRatio ?? preview.width / preview.height }}
      onScroll={() => { if (visibleCursor) updateCursor(visibleCursor.clientX, visibleCursor.clientY); }}>
      {decoded.error ? <p role="alert">{decoded.error}</p> : <div className={`fits-image${visibleCursor ? " fits-image--cursor" : ""}${onSelectPixel ? " fits-image--selectable" : zoom === 1 ? " fits-image--overview" : ""}`} style={imageStyle} aria-hidden={loading || !!loadError}>
        <canvas ref={canvas} width={preview.width} height={preview.height} role="img" aria-label={selectionLabel ?? `FITS frame ${preview.index + 1}`}
        onPointerEnter={movePointer} onPointerMove={movePointer} onPointerLeave={() => setCursor(null)}
        onPointerDown={(event) => { if (!disabled && event.button === 0 && event.isPrimary && viewport.current) {
          drag.current = { x: event.clientX, y: event.clientY, left: viewport.current.scrollLeft, top: viewport.current.scrollTop, moved: false };
          event.currentTarget.setPointerCapture(event.pointerId);
        } }}
        onPointerUp={releasePointer} onPointerCancel={() => { drag.current = null; setCursor(null); }} onLostPointerCapture={() => { drag.current = null; }} />
        {visibleCursor && <span className="fits-crosshair" aria-hidden="true"><svg style={{ left: visibleCursor.left, top: visibleCursor.top }} width="33" height="33" viewBox="0 0 33 33" focusable="false">
          <circle cx="16.5" cy="16.5" r="11" />
          <path d="M 0.5 16.5 H 32.5 M 16.5 0.5 V 32.5" />
        </svg></span>}
        {markers.map((marker) => <span key={`${marker.kind}:${marker.pixel.join(",")}`} className={`fits-star-marker fits-star-marker--${marker.kind}${marker.pixel[0] > preview.width * .75 ? " fits-star-marker--label-left" : ""}${marker.pixel[1] > preview.height * .92 ? " fits-star-marker--label-below" : ""}`} style={fitsMarkerPosition(marker.pixel, preview.width, preview.height)} aria-hidden="true"><span>{marker.label}</span></span>)}
      </div>}
      {(loading || loadError) && <div className={`fits-loading${loading && preserveWhileLoading && !loadError ? " fits-loading--buffering" : ""}`} role={loadError ? "alert" : "status"}>{loadError || <><LoaderCircle className="spin" aria-hidden="true" />Loading frame {frameIndex + 1}</>}</div>}
      {excluded && !loading && !loadError && <span className="frame-excluded-label">Excluded</span>}
    </div>
    {children}
    {showFrameNavigation && <div className="fits-stack"><button aria-label="Previous frame" disabled={locked || frameIndex === 0} onClick={() => onFrame(frameIndex - 1)}><ChevronLeft /></button><input type="range" aria-label="Observation frame" min={1} max={frameCount} step={1} value={frameIndex + 1} disabled={locked} onChange={(event) => onFrame(Number(event.target.value) - 1)} /><button aria-label="Next frame" disabled={locked || frameIndex === frameCount - 1} onClick={() => onFrame(frameIndex + 1)}><ChevronRight /></button><output>{frameIndex + 1} / {frameCount}</output></div>}
    <div data-review-ui className="fits-contrast" role="group" aria-label="Brightness and contrast">
      <div className={`fits-colorbar${inverted ? " fits-colorbar--inverted" : ""}`} aria-hidden="true" />
      <div className="fits-histogram" aria-label={`Pixel histogram, ${number(preview.minimum)} to ${number(preview.maximum)}`}>
        <svg viewBox="0 0 128 52" preserveAspectRatio="none" role="img" aria-label="Histogram of displayed FITS pixel values; logarithmic count axis">
          {preview.histogram.counts.map((count, index) => { const height = Math.log1p(count) / Math.log1p(histogramPeak) * 50; return <rect key={index} x={preview.constant ? 63.5 : index * 128 / preview.histogram.counts.length} y={52 - height} width={preview.constant ? 1 : 128 / preview.histogram.counts.length} height={height} />; })}
        </svg>
        <div className="fits-histogram-window" style={selectedStyle} aria-hidden="true" />
        <input className="fits-cutoff fits-cutoff--black" type="range" aria-label="Black display cutoff" min={preview.minimum} max={preview.maximum} step="any" value={Math.max(preview.minimum, Math.min(preview.maximum, black))} disabled={disabled || !span || !!decoded.error}
          onChange={(event) => edit([Math.min(Number(event.target.value), white - step), white])} />
        <input className="fits-cutoff fits-cutoff--white" type="range" aria-label="White display cutoff" min={preview.minimum} max={preview.maximum} step="any" value={Math.max(preview.minimum, Math.min(preview.maximum, white))} disabled={disabled || !span || !!decoded.error}
          onChange={(event) => edit([black, Math.max(Number(event.target.value), black + step)])} />
      </div>
      <div className="fits-histogram-limits"><span>{number(preview.minimum)}</span><span>{number(preview.maximum)}</span></div>
      <div className="fits-cutoff-fields"><CutoffInput label="Black" value={black} disabled={disabled || !!decoded.error} onCommit={(value) => edit([value, white])} /><span>Mean <output>{number(preview.mean)}</output></span><CutoffInput label="White" value={white} disabled={disabled || !!decoded.error} onCommit={(value) => edit([black, value])} /></div>
      {error && <div className="fits-display-error" role="alert">{error}</div>}
    </div>
  </div>;
}
