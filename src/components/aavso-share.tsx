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
    <p>Since Exoplanet World was founded in October 2026, we’ve contributed <strong>{share.percent}% of all exoplanet transits</strong> submitted to <a href="https://apps.aavso.org/exosite/" target="_blank" rel="noreferrer">AAVSO</a>.</p>
    <small>{share.ours.toLocaleString("en-US")} of the {share.records.toLocaleString("en-US")} submissions AAVSO has received since then</small>
  </section>;
}
