"use client";

import { useEffect, useState } from "react";
import styles from "@/app/home.module.css";

type Share = { percent: number; ours: number; records: number };

/** Exoplanet World's part of AAVSO's exoplanet records since launch. Hidden until the count loads. */
export function AavsoShare() {
  const [share, setShare] = useState<Share | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    void fetch("/api/aavso-share", { signal: abort.signal }).then(async response => {
      const payload = await response.json() as Partial<Share>;
      if (response.ok && Number.isFinite(payload.percent) && payload.ours && payload.records) setShare(payload as Share);
    }).catch(() => { /* The statistic is optional. */ });
    return () => abort.abort();
  }, []);
  if (!share) return null;
  return <section className={styles.share} aria-label="Exoplanet World submissions to AAVSO">
    <strong>{share.percent}%</strong>
    <p>of the exoplanet light curves submitted to <a href="https://apps.aavso.org/exosite/" target="_blank" rel="noreferrer">AAVSO</a> since October 2026 came from Exoplanet World.
      <small>{share.ours.toLocaleString("en-US")} of {share.records.toLocaleString("en-US")} submissions</small></p>
  </section>;
}
