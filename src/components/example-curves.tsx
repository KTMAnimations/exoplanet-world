"use client";

import Image from "next/image";
import Link from "next/link";
import { useEffect, useState } from "react";
import { ArrowRight, ArrowUpRight, ChevronLeft, ChevronRight } from "lucide-react";
import styles from "@/app/home.module.css";

// Original EXOTIC plots from submitted observations; see public/contributions/README.md.
const CURVES = [
  { planet: "WASP-39 b", date: "7 June 2024", measurements: 558, record: 18957, file: "exotic-wasp-39b-2024-06-07-submitted.png", width: 611 },
  { planet: "WASP-10 b", date: "14 October 2010", measurements: 1188, record: 20134, file: "exotic-wasp-10b-2010-10-14-submitted.png", width: 619 },
  { planet: "TrES-1 b", date: "22 July 2026", measurements: 330, record: 18973, file: "exotic-tres-1b-2026-07-22-submitted.png", width: 618 },
  { planet: "TOI-3486 b", date: "6 July 2026", measurements: 105, record: 19073, file: "exotic-toi-3486b-2026-07-06-submitted.png", width: 624 },
];

/** Homepage example: submitted light curves in turn, with the name and counts following the plot. */
export function ExampleCurves({ headingId }: { headingId: string }) {
  const [active, setActive] = useState(0);
  const [paused, setPaused] = useState(false);
  useEffect(() => {
    if (paused || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const timer = setInterval(() => setActive(value => (value + 1) % CURVES.length), 6000);
    return () => clearInterval(timer);
  }, [paused]);
  const curve = CURVES[active];
  const step = (change: number) => setActive(value => (value + change + CURVES.length) % CURVES.length);
  return <div className={styles.workGrid} onMouseEnter={() => setPaused(true)} onMouseLeave={() => setPaused(false)}
    onFocus={() => setPaused(true)} onBlur={() => setPaused(false)}>
    <div className={styles.workCopy}>
      <h2 id={headingId} aria-live="polite">{curve.planet} on {curve.date}</h2>
      <p>Each point on this plot comes from an observation of the star. The {curve.measurements.toLocaleString("en-US")} measurements show the dip as {curve.planet} crossed in front of it.</p>
      <div className={styles.researchSteps}>
        <h4>Access to telescope data</h4><p>Use public telescope data or upload observations of your own. You can start without owning a telescope.</p>
        <h4>Data analysis and submission</h4><p>Review frames and use <a href="https://github.com/rzellem/EXOTIC" target="_blank" rel="noreferrer">EXOTIC</a> to produce light curves in our browser workspace. After reviewing your results, submit them to AAVSO for astronomers to use in their research.</p>
      </div>
      <Link className={styles.textLink} href="/observations/new">Analyze an observation <ArrowUpRight size={17} aria-hidden="true" /></Link>
    </div>
    <figure className={styles.curveFigure}>
      <div className={styles.curveImage}>
        {CURVES.map((item, index) => <Image key={item.file} className={index === active ? styles.curveActive : undefined} aria-hidden={index !== active}
          src={`/contributions/${item.file}`} width={item.width} height={429} sizes="(max-width: 760px) 100vw, 50vw" loading={index ? "lazy" : undefined}
          alt={`Light curve of ${item.planet} showing the star’s brightness decreasing during a planetary transit, with measurement uncertainties and fit residuals.`} />)}
      </div>
      <div className={styles.curveControls}>
        <button type="button" aria-label="Previous light curve" onClick={() => step(-1)}><ChevronLeft size={18} aria-hidden="true" /></button>
        <span>{active + 1} of {CURVES.length}</span>
        <button type="button" aria-label="Next light curve" onClick={() => step(1)}><ChevronRight size={18} aria-hidden="true" /></button>
      </div>
      <Link className={styles.curveLink} href={`https://apps.aavso.org/exosite/g/${curve.record}/`}>View the {curve.planet} observation at AAVSO <ArrowRight size={17} aria-hidden="true" /></Link>
    </figure>
  </div>;
}
