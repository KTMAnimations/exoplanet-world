"use client";
/* eslint-disable @next/next/no-img-element -- Display the original scientific plots. */

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { NavigationProgress } from "@/components/navigation-progress";
import { ArrowUpRight } from "lucide-react";
import { TransitVisualizer } from "@/components/transit-visualizer";
import type { GalleryCard } from "@/lib/gallery";

export function GalleryPlots({ contribution, planetHref }: { contribution: GalleryCard; planetHref?: string }) {
  const graphs = contribution.graphs.filter(graph => graph.url);
  const initial = graphs[0]?.key ?? "lightcurve";
  const [selected, setSelected] = useState<string>(initial);
  const selectedRef = useRef<string>(initial);
  const [visible, setVisible] = useState<string>(initial);
  const [requested, setRequested] = useState<string[]>([initial]);
  const [ready, setReady] = useState<string[]>([]);
  const [failed, setFailed] = useState<string[]>([]);
  const [geometryOpened, setGeometryOpened] = useState(false);
  const [nearby, setNearby] = useState(false);
  const [engaged, setEngaged] = useState(false);
  const container = useRef<HTMLDivElement>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  useEffect(() => {
    const observer = new IntersectionObserver(entries => setNearby(entries.some(entry => entry.isIntersecting)), { rootMargin: "200px" });
    if (container.current) observer.observe(container.current);
    return () => observer.disconnect();
  }, []);
  const preload = (key: string) => setRequested(current => current.includes(key) ? current : [...current, key]);
  // Once someone points at or focuses a card, warm its other plots one image
  // at a time. Scrolling past only loads the light curve.
  useEffect(() => {
    if (!engaged || requested.some(key => {
      const graph = contribution.graphs.find(item => item.key === key);
      return graph?.source === "exotic" && !ready.includes(key) && !failed.includes(key);
    })) return;
    const next = contribution.graphs.find(graph => graph.url && graph.source === "exotic" && !requested.includes(graph.key));
    if (!next) return;
    const timer = window.setTimeout(() => setRequested(keys => keys.includes(next.key) ? keys : [...keys, next.key]), 150);
    return () => window.clearTimeout(timer);
  }, [engaged, requested, ready, failed, contribution.graphs]);
  const choose = (key: string) => {
    selectedRef.current = key;
    setSelected(key);
    if (key === "geometry") { setGeometryOpened(true); return; }
    preload(key);
    const graph = graphs.find(item => item.key === key);
    if (graph?.source !== "exotic" || ready.includes(key)) setVisible(key);
  };
  const current = graphs.find(graph => graph.key === selected);
  const pending = selected !== "geometry" && current?.source === "exotic" && !ready.includes(selected);
  return <>
    <div className="gallery-card__head" onPointerEnter={() => setEngaged(true)} onFocus={() => setEngaged(true)}><h2>{planetHref ? <Link href={planetHref} prefetch={false}>{contribution.target}<NavigationProgress /></Link> : contribution.target}</h2>
      <div className="record-tabs" role="group" aria-label={`Scientific output for ${contribution.target}`}>
        {graphs.map(graph => <button type="button" key={graph.key} aria-pressed={selected === graph.key} className={selected === graph.key ? "active" : ""}
          onPointerEnter={() => preload(graph.key)} onFocus={() => preload(graph.key)} onClick={() => choose(graph.key)}>{graph.label}</button>)}
        <button type="button" aria-pressed={selected === "geometry"} className={selected === "geometry" ? "active" : ""} onClick={() => choose("geometry")}>Geometry</button>
      </div>
    </div>
    <div ref={container} className="gallery-card__plots" hidden={selected === "geometry"} aria-busy={Boolean(pending)} data-loading={pending && !failed.includes(selected) ? "" : undefined}
      onPointerEnter={() => setEngaged(true)} onFocus={() => setEngaged(true)}>
      {graphs.map(graph => graph.source === "exotic" && requested.includes(graph.key)
        ? <a key={graph.key} className="gallery-card__plot" hidden={visible !== graph.key} href={graph.url!} target="_blank" rel="noreferrer">
          <img ref={image => {
              // A plot in the server's HTML can finish loading before this component attaches onLoad.
              if (image?.complete && image.naturalWidth && !ready.includes(graph.key)) setReady(keys => keys.includes(graph.key) ? keys : [...keys, graph.key]);
            }} src={graph.url!} loading={nearby || graph.key !== initial ? "eager" : "lazy"} decoding="async" alt={`EXOTIC ${graph.label.toLowerCase()} for ${contribution.target}`}
            onLoad={async event => {
              const image = event.currentTarget;
              try { await image.decode(); } catch { /* onLoad already confirms a usable image. */ }
              if (alive.current) {
                setReady(keys => keys.includes(graph.key) ? keys : [...keys, graph.key]);
                // A late decode from an older tab must not replace the selection.
                if (selectedRef.current === graph.key) setVisible(graph.key);
              }
            }} onError={() => setFailed(keys => keys.includes(graph.key) ? keys : [...keys, graph.key])} />
        </a>
        : graph.source === "aavso" && <a key={graph.key} hidden={visible !== graph.key} className="gallery-card__plot gallery-card__external" href={contribution.receiptUrl} target="_blank" rel="noreferrer">View light curve in AAVSO <ArrowUpRight /></a>)}
      {pending && <div className={failed.includes(selected) ? "gallery-card__plot-status" : "sr-only"} role="status">{failed.includes(selected)
        ? <>Could not load {current?.label.toLowerCase()}. <button type="button" className="text-button" onClick={() => {
          setFailed(keys => keys.filter(key => key !== selected));
          setRequested(keys => keys.filter(key => key !== selected));
          window.setTimeout(() => preload(selected), 0);
        }}>Retry plot</button></>
        : `Loading ${current?.label.toLowerCase()}…`}</div>}
    </div>
    {geometryOpened && <div className="gallery-card__geometry" hidden={selected !== "geometry"}>
      <TransitVisualizer publicId={contribution.id} planetName={contribution.target} resultReady active={selected === "geometry"} />
    </div>}
  </>;
}
