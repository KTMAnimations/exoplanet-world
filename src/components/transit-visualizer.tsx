"use client";

import { useEffect, useId, useMemo, useState } from "react";
import { transitPosition, validTransitGeometry, type TransitGeometry } from "@/lib/transit-geometry";
import { catalogHost } from "@/lib/reference-aids";
import { readApiResponse } from "@/lib/api-response";

export function TransitVisualizer({ planetName, jobId }: { planetName?: string | null; jobId?: string }) {
  const [opened, setOpened] = useState(true);
  return <details data-review-ui className="review-settings" open={opened} onToggle={(event) => setOpened(event.currentTarget.open)}><summary>Transit geometry visualizer{planetName ? ` · ${planetName}` : ""}</summary><div hidden={!opened}><GeometryControls key={`${jobId}:${planetName}`} jobId={jobId} planetName={planetName} /></div></details>;
}

function GeometryControls({ jobId, planetName }: { jobId?: string; planetName?: string | null }) {
  const [model, setModel] = useState<TransitGeometry>({ radiusRatio: .1, scaledAxis: 8, inclination: 89, u1: .3, u2: .2 });
  const [phase, setPhase] = useState(-.05);
  const [playing, setPlaying] = useState(false);
  const [source, setSource] = useState("Example settings");
  const [loading, setLoading] = useState(Boolean(jobId && catalogHost(planetName ?? "")));
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!jobId || !planetName || !catalogHost(planetName)) return;
    const abort = new AbortController();
    void (async () => {
      await Promise.resolve();
      if (abort.signal.aborted) return;
      setLoading(true); setError("");
      try {
        const response = await fetch(`/api/jobs/${jobId}/transit-model?${new URLSearchParams({ planet_name: planetName })}`, {
          cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(30_000)]),
        });
        const result = await readApiResponse<{ radiusRatio: number; scaledAxis: number; inclination: number }>(response, "Could not load NASA parameters");
        const geometry = { radiusRatio: result.radiusRatio, scaledAxis: result.scaledAxis, inclination: result.inclination };
        if (!validTransitGeometry({ ...geometry, u1: .3, u2: .2 })) throw new Error("NASA parameters are missing or outside the visualizer’s supported range. Enter verified values manually.");
        if (abort.signal.aborted) return;
        setModel((current) => ({ ...current, ...geometry }));
        setSource(`NASA archive geometry for ${planetName}; limb-darkening controls remain illustrative`);
      } catch (reason) {
        if (!abort.signal.aborted) setError(reason instanceof Error ? reason.message : "Could not load NASA parameters.");
      } finally { if (!abort.signal.aborted) setLoading(false); }
    })();
    return () => abort.abort();
  }, [jobId, planetName, loadAttempt]);
  const gradient = useId();
  const valid = validTransitGeometry(model);
  useEffect(() => {
    if (!playing || !valid) return;
    const timer = setInterval(() => setPhase((value) => value >= .1 ? -.1 : value+.001), 80);
    return () => clearInterval(timer);
  }, [playing, valid]);
  const curve = useMemo(() => valid ? Array.from({ length: 401 }, (_, i) => {
    const p = -.1+i/2000;
    return { phase: p, flux: transitPosition(p, model).flux };
  }) : [], [valid, model]);
  const position = valid ? transitPosition(phase, model) : null;
  const low = Math.min(.999, ...curve.map((point) => point.flux)) - .002;
  const path = curve.map((point, i) => `${i ? "L" : "M"}${40+520*(point.phase+.1)/.2},${20+130*(1-point.flux)/(1-low)}`).join(" ");
  const controls: [keyof TransitGeometry, string, number, number, number][] = [["radiusRatio", "Planet/star radius ratio", .005, .5, .005], ["scaledAxis", "Orbital distance/star radius", 2, 100, .1], ["inclination", "Inclination (°)", 0, 90, .1], ["u1", "Quadratic limb darkening u1", 0, 1, .01], ["u2", "Quadratic limb darkening u2", 0, 1, .01]];
  return <div className="transit-visualizer">
    <p className="review-help">{source}. This is an illustration, not a fit to your observation. Assumes a circular orbit and quadratic limb darkening; EXOTIC’s scientific fit uses its own model.</p>
    {jobId && planetName && <button type="button" className="secondary-button" disabled={loading} onClick={() => setLoadAttempt((value) => value + 1)}>{loading ? "Loading NASA geometry…" : error ? "Retry NASA geometry" : "Reload NASA geometry"}</button>}
    {error && <p role="alert" className="star-error">{error}</p>}
    <div className="review-setting-grid">{controls.map(([key, label, min, max, step]) => <label key={key}>{label}<input type="number" min={min} max={max} step={step} value={model[key]} onChange={(event) => { setModel({ ...model, [key]: Number(event.target.value) }); setSource("Edited illustration settings"); }} /></label>)}</div>
    {!valid ? <p role="alert" className="star-error">Use a physically valid radius and orbit, and limb-darkening coefficients with u1 + u2 ≤ 1.</p> : position && <>
      <svg viewBox="0 0 600 200" role="img" aria-label="Illustrative planet crossing a limb-darkened star"><defs><radialGradient id={gradient}>{[0, .5, .8, 1].map((r) => { const mu=Math.sqrt(1-r*r), brightness=1-model.u1*(1-mu)-model.u2*(1-mu)**2; return <stop key={r} offset={`${r*100}%`} stopColor={`rgb(${Math.round(255*brightness)},${Math.round(220*brightness)},${Math.round(150*brightness)})`} />; })}</radialGradient><clipPath id={`${gradient}-clip`}><rect width="600" height="200" /></clipPath></defs><g clipPath={`url(#${gradient}-clip)`}><circle cx="300" cy="100" r="80" fill={`url(#${gradient})`} /><line x1="0" x2="600" y1={100-80*position.y} y2={100-80*position.y} stroke="currentColor" strokeDasharray="4 6" opacity=".2" /><circle cx={300+80*position.x} cy={100-80*position.y} r={80*model.radiusRatio} fill="#15272b" stroke="#aad3cf" /></g></svg>
      <svg viewBox="0 0 600 185" role="img" aria-label="Illustrative normalized transit flux versus orbital phase"><path d="M40 15V155H560" fill="none" stroke="currentColor" opacity=".3" /><path d={path} fill="none" stroke="#267d69" strokeWidth="2" /><circle cx={40+520*(phase+.1)/.2} cy={20+130*(1-position.flux)/(1-low)} r="4" fill="#267d69" /><text x="5" y="24" fontSize="10">1.000</text><text x="5" y="154" fontSize="10">{low.toFixed(3)}</text><text x="220" y="177" fontSize="11">Orbital phase from mid-transit</text></svg>
      <label>Orbital phase {phase.toFixed(3)} · normalized flux {position.flux.toFixed(5)}<input aria-label="Transit orbital phase" type="range" min="-.1" max=".1" step=".0005" value={phase} onChange={(event) => { setPlaying(false); setPhase(Number(event.target.value)); }} /></label>
      <button type="button" className="secondary-button" onClick={() => setPlaying(!playing)}>{playing ? "Pause" : "Play transit"}</button>
    </>}
  </div>;
}
