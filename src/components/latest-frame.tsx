"use client";

import { useEffect, useRef, useState } from "react";
import { displayLimits, displayRgba, pixelsForFrame, DEFAULT_FITS_DISPLAY, type ViewerFrame } from "@/lib/fits-display";

/** The frame a download or frame check has reached, read from its progress message. */
export function latestFrameIndex(message: string | null | undefined) {
  const found = /^(?:Downloading frames|Verifying imported FITS|Reading FITS headers) (\d+) of (\d+)/.exec(message ?? "");
  return found && Number(found[1]) > 0 ? Number(found[1]) - 1 : null;
}

const INTERVAL = 8_000;

/** The newest original frame of an archive import while the night is still arriving, so the run can be watched. */
export function LatestFrame({ jobId, frame }: { jobId: string; frame: number }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const last = useRef(0);
  const [shown, setShown] = useState<number | null>(null);
  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      last.current = Date.now();
      try {
        const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/import-preview?frame=${frame}`, { cache: "no-store", signal: controller.signal });
        if (!response.ok || cancelled) return;
        const preview = await response.json() as ViewerFrame;
        const element = canvas.current, context = element?.getContext("2d");
        if (!element || !context || cancelled) return;
        const [black, white] = displayLimits(DEFAULT_FITS_DISPLAY, preview);
        element.width = preview.width;
        element.height = preview.height;
        const image = context.createImageData(preview.width, preview.height);
        displayRgba(pixelsForFrame(preview), preview.width, preview.height, black, white, "linear", false, image.data);
        context.putImageData(image, 0, 0);
        setShown(frame);
      } catch { /* The progress above still reports the step; the picture is optional. */ }
    }, Math.max(0, last.current + INTERVAL - Date.now()));
    return () => { cancelled = true; controller.abort(); window.clearTimeout(timer); };
  }, [jobId, frame]);
  return <figure className="latest-frame" hidden={shown === null}>
    <canvas ref={canvas} aria-label={shown === null ? "Latest frame" : `Frame ${shown + 1}`} />
    {shown !== null && <figcaption>Frame {shown + 1}</figcaption>}
  </figure>;
}
