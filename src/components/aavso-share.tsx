"use client";

import { useEffect, useState } from "react";
import styles from "@/app/home.module.css";

type Share = { percent: number; ours: number; records: number; since?: string };

// Verified against /api/aavso-share on December 3, 2026.
const december3Share: Share = { percent: 12, ours: 214, records: 1760, since: "2026-10-09" };

export function AavsoShare() {
  const [liveShare, setLiveShare] = useState<Share | null>(null);
  const share = liveShare ?? december3Share;
  useEffect(() => {
    const abort = new AbortController();
    void fetch("/api/aavso-share", { signal: abort.signal }).then(async response => {
      const payload = await response.json() as Partial<Share>;
      if (response.ok && Number.isFinite(payload.percent) && payload.ours && payload.records) setLiveShare(payload as Share);
    }).catch(() => { /* Keep the dated count when the live source is unavailable. */ });
    return () => abort.abort();
  }, []);
  const date = share.since ? new Date(`${share.since}T00:00:00Z`) : null;
  const since = date && Number.isFinite(date.getTime()) ? date.toLocaleDateString("en-US", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }) : null;
  return <section className={styles.share} aria-label="Exoplanet World submissions">
    <p>{liveShare ? "Since launch, Exoplanet World has contributed" : "From launch through December 3, 2026, Exoplanet World contributed"} <strong className={styles.shareFigure} tabIndex={0} aria-describedby="aavso-share-detail">{share.percent}% of <u>global</u> light curve submissions
      <span id="aavso-share-detail" role="tooltip" className={styles.shareDetail}>
        <span><b>{share.ours.toLocaleString("en-US")}</b> from Exoplanet World</span>
        <span><b>{share.records.toLocaleString("en-US")}</b> received by AAVSO’s Exoplanet Database</span>
        {since && <span>Since {since}</span>}
      </span></strong> to AAVSO’s Exoplanet Database.</p>
  </section>;
}
