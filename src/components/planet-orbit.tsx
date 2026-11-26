"use client";

import { Fragment, useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { unitParts, type PlanetFacts } from "@/lib/planet-fact-text";
import { orbitRows, orbitSystem, type OrbitSystem } from "@/lib/planet-orbit";
import styles from "./planet-orbit.module.css";

const SUMMARY = "planet-orbit-facts";
/** The dark picture area and the space its controls take, held open until the viewer's code arrives. */
const Placeholder = () => <><div className={styles.stage} /><div className={styles.controls} /></>;
const Viewer = dynamic(() => import("./planet-orbit-viewer"), { ssr: false, loading: Placeholder });

/** Loads and mounts the viewer when its place comes within 300 pixels of the screen. Until then the page holds only the text. */
function OrbitMount({ system, name, star }: { system: OrbitSystem; name: string; star: string }) {
  const place = useRef<HTMLDivElement>(null);
  const [near, setNear] = useState(false);
  useEffect(() => {
    const element = place.current;
    if (!element || near) return;
    const observer = new IntersectionObserver(entries => { if (entries.some(entry => entry.isIntersecting)) setNear(true); }, { rootMargin: "300px" });
    observer.observe(element);
    return () => observer.disconnect();
  }, [near]);
  return <div ref={place}>{near ? <Viewer system={system} name={name} star={star} summaryId={SUMMARY} /> : <Placeholder />}</div>;
}

/**
 * The "Orbit" section of a planet's page: the star, the orbit and the planet drawn at one
 * scale, with the same facts as text. Renders nothing when the archive lacks the orbit's
 * size, the star's radius or the period. Every planet with a page has transit light curves,
 * so an orbit without an archive inclination is drawn edge-on and the text says so.
 */
export function PlanetOrbit({ name, facts }: { name: string; facts?: PlanetFacts | null }) {
  const system = orbitSystem(facts, true);
  if (!facts || !system) return null;
  return <section className={styles.section} aria-labelledby="planet-orbit-heading">
    <h2 className={styles.heading} id="planet-orbit-heading">Orbit</h2>
    <div className={styles.card}>
      <OrbitMount key={facts.name} system={system} name={name} star={facts.host ?? "Star"} />
      <div className={styles.text} id={SUMMARY}>
        <p className={styles.note}>Drawn to scale: star, orbit and planet share one scale.</p>
        <dl className={styles.facts}>{orbitRows(facts, system).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{unitParts(value).map((part, index) =>
          typeof part === "string" ? part : <Fragment key={index}><span aria-hidden="true">{part.letter}<sub>{part.sub}</sub></span><span className="sr-only">{part.words}</span></Fragment>)}</dd></div>)}</dl>
      </div>
    </div>
  </section>;
}
