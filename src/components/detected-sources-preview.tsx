"use client";

import { useState } from "react";
import styles from "./detected-sources-preview.module.css";

export function DetectedSourcesPreview({ image, jobId, failed }: { image: string; jobId?: number; failed: boolean }) {
  const [unavailable, setUnavailable] = useState<string | null>(null);
  if (!image.startsWith("data:image/png;base64,")) return null;
  return <details className={styles.preview} open={failed}>
    <summary>Detected sources{jobId ? ` · Job ${jobId}` : ""}</summary>
    <p>Red circles mark detections, not identified stars. Orientation matches the FITS viewer; contrast may differ.</p>
    {unavailable === image ? <p>Source preview unavailable.</p> :
      // Diagnostic PNG returned by the authenticated worker; no image optimization needed.
      // eslint-disable-next-line @next/next/no-img-element
      <img src={image} alt="Astrometry.net reference image with detected sources circled in red" onError={() => setUnavailable(image)} />}
  </details>;
}
