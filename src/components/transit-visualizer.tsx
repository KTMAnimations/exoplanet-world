"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { transitPosition, validTransitGeometry, type TransitGeometry } from "@/lib/transit-geometry";
import { comparisonGeometry, formatTransitParameter, PARAMETER_ROWS, type TransitComparison } from "@/lib/transit-comparison";
import { catalogHost } from "@/lib/reference-aids";
import { readApiResponse } from "@/lib/api-response";

export function TransitVisualizer({ planetName, jobId, resultReady = false }: { planetName?: string | null; jobId?: string; resultReady?: boolean }) {
  const [opened, setOpened] = useState(true);
  return <details data-review-ui className="review-settings" open={opened} onToggle={(event) => setOpened(event.currentTarget.open)}><summary>Transit geometry visualizer{planetName ? ` · ${planetName}` : ""}</summary><div hidden={!opened}><GeometryControls key={`${jobId}:${planetName}`} jobId={jobId} planetName={planetName} resultReady={resultReady} /></div></details>;
}

function GeometryControls({ jobId, planetName, resultReady }: { jobId?: string; planetName?: string | null; resultReady: boolean }) {
  const [model, setModel] = useState<TransitGeometry>({ radiusRatio: .1, scaledAxis: 8, inclination: 89, u1: .3, u2: .2 });
  const [phase, setPhase] = useState(-.05);
  const [playing, setPlaying] = useState(false);
  const [source, setSource] = useState("Example geometry");
  const [loading, setLoading] = useState(Boolean(jobId && catalogHost(planetName ?? "")));
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [error, setError] = useState("");
  const [comparison, setComparison] = useState<TransitComparison | null>(null);
  const [ownResult, setOwnResult] = useState<TransitComparison["result"]>(null);
  const [resultError, setResultError] = useState("");
  const interacted = useRef(false);
  const appliedPriority = useRef(0);
  useEffect(() => {
    if (!jobId || !planetName || !catalogHost(planetName)) return;
    const abort = new AbortController();
    let resultAvailable = false;
    const request = async (options: Record<string, string>) => {
      const response = await fetch(`/api/jobs/${jobId}/transit-model?${new URLSearchParams({ planet_name: planetName, ...options })}`, {
        cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(30_000)]),
      });
      return readApiResponse<TransitComparison>(response, "Could not load transit parameters");
    };
    const apply = (geometry: ReturnType<typeof comparisonGeometry>, label: string, priority: number) => {
      if (!geometry || abort.signal.aborted || interacted.current || priority < appliedPriority.current
        || !validTransitGeometry({ ...geometry, u1: .3, u2: .2 })) return;
      appliedPriority.current = priority;
      setModel(current => ({ ...current, ...geometry })); setSource(label);
    };
    // Local results must remain available even while the external catalog is slow.
    if (resultReady) void (async () => {
      try {
        const data = await request({ catalog: "false" });
        if (abort.signal.aborted) return;
        if (data.result) { resultAvailable = true; setOwnResult(data.result); setResultError(""); }
        else if (!resultAvailable) setResultError("Saved fit values are unavailable for this run.");
        apply(comparisonGeometry(data.result?.parameters), "Your result", 2);
      } catch (reason) {
        if (!abort.signal.aborted && !resultAvailable) setResultError(reason instanceof Error ? reason.message : "Could not load your result.");
      }
    })();
    void (async () => {
      await Promise.resolve();
      if (abort.signal.aborted) return;
      setLoading(true); setError("");
      try {
        const data = await request(loadAttempt ? { refresh: "true" } : {});
        if (abort.signal.aborted) return;
        setComparison(data); setError(data.nasaError ?? "");
        if (data.result) {
          resultAvailable = true; setOwnResult(data.result); setResultError("");
          apply(comparisonGeometry(data.result.parameters), "Your result", 2);
        }
        apply(catalogGeometry(data), "NASA archive geometry", 1);
      } catch (reason) {
        if (!abort.signal.aborted) setError(reason instanceof Error ? reason.message : "Could not load NASA parameters.");
      } finally { if (!abort.signal.aborted) setLoading(false); }
    })();
    return () => abort.abort();
  }, [jobId, planetName, resultReady, loadAttempt]);
  const nasa = comparison?.nasa;
  const ownGeometry = comparisonGeometry(ownResult?.parameters);
  const publishedGeometry = comparison ? catalogGeometry(comparison) : null;
  const canShow = (geometry: ReturnType<typeof comparisonGeometry>) => geometry !== null && validTransitGeometry({ ...model, ...geometry });
  const show = (geometry: ReturnType<typeof comparisonGeometry>, label: string) => {
    if (!geometry) return;
    interacted.current = true; setModel(current => ({ ...current, ...geometry })); setSource(label);
  };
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
    {jobId && planetName && <>
      <div className="transit-comparison-head"><h3>Parameter comparison</h3><button type="button" className="text-button" disabled={loading} onClick={() => setLoadAttempt(value => value + 1)}>{loading ? "Loading NASA…" : error ? "Retry NASA lookup" : "Refresh NASA values"}</button></div>
      <div className="transit-comparison-scroll"><table className="transit-comparison" aria-label="Your result compared with NASA archive values">
        <thead><tr><th scope="col">Parameter</th><th scope="col">Your result</th><th scope="col">NASA archive{nasa && (nasa.stale || error) ? " (saved)" : ""}</th></tr></thead>
        <tbody>{PARAMETER_ROWS.map(([key, label]) => <tr key={key}><th scope="row">{label}</th><td>{formatTransitParameter(ownResult?.parameters[key])}{ownResult?.parameters[key]?.kind === "fixed" && <small>Fixed input</small>}</td><td>{formatTransitParameter(nasa?.parameters[key])}</td></tr>)}</tbody>
      </table></div>
      <div className="transit-comparison-foot">{!resultReady && <span>Run EXOTIC to add your result.</span>}{nasa && <span><a href={nasa.sourceUrl} target="_blank" rel="noreferrer">NASA published values</a>{nasa.fetchedAt && ` · checked ${new Date(nasa.fetchedAt).toLocaleDateString()}`}</span>}</div>
      {error && <p role={nasa ? "status" : "alert"} className={nasa ? "review-help" : "star-error"}>{error}</p>}
      {resultError && <p role="status" className="review-help">{resultError}</p>}
      <div className="transit-geometry-actions">{ownResult && <button type="button" className="secondary-button" disabled={!canShow(ownGeometry)} onClick={() => show(ownGeometry, "Your result")}>Show your result</button>}{nasa && <button type="button" className="secondary-button" disabled={!canShow(publishedGeometry)} onClick={() => show(publishedGeometry, "NASA archive geometry")}>Show NASA geometry</button>}</div>
      {nasa && !canShow(publishedGeometry) && <p className="review-help">NASA values are listed above; a complete supported geometry is unavailable.</p>}
    </>}
    <p className="review-help">{source} · circular-orbit illustration with adjustable limb darkening.</p>
    <div className="review-setting-grid">{controls.map(([key, label, min, max, step]) => <label key={key}>{label}<input type="number" min={min} max={max} step={step} value={model[key]} onChange={(event) => { interacted.current = true; setModel({ ...model, [key]: Number(event.target.value) }); setSource("Edited illustration settings"); }} /></label>)}</div>
    {!valid ? <p role="alert" className="star-error">Use a physically valid radius and orbit, and limb-darkening coefficients with u1 + u2 ≤ 1.</p> : position && <>
      <svg viewBox="0 0 600 200" role="img" aria-label="Illustrative planet crossing a limb-darkened star"><defs><radialGradient id={gradient}>{[0, .5, .8, 1].map((r) => { const mu=Math.sqrt(1-r*r), brightness=1-model.u1*(1-mu)-model.u2*(1-mu)**2; return <stop key={r} offset={`${r*100}%`} stopColor={`rgb(${Math.round(255*brightness)},${Math.round(220*brightness)},${Math.round(150*brightness)})`} />; })}</radialGradient><clipPath id={`${gradient}-clip`}><rect width="600" height="200" /></clipPath></defs><g clipPath={`url(#${gradient}-clip)`}><circle cx="300" cy="100" r="80" fill={`url(#${gradient})`} /><line x1="0" x2="600" y1={100-80*position.y} y2={100-80*position.y} stroke="currentColor" strokeDasharray="4 6" opacity=".2" /><circle cx={300+80*position.x} cy={100-80*position.y} r={80*model.radiusRatio} fill="#15272b" stroke="#aad3cf" /></g></svg>
      <svg viewBox="0 0 600 185" role="img" aria-label="Illustrative normalized transit flux versus orbital phase"><path d="M40 15V155H560" fill="none" stroke="currentColor" opacity=".3" /><path d={path} fill="none" stroke="#267d69" strokeWidth="2" /><circle cx={40+520*(phase+.1)/.2} cy={20+130*(1-position.flux)/(1-low)} r="4" fill="#267d69" /><text x="5" y="24" fontSize="10">1.000</text><text x="5" y="154" fontSize="10">{low.toFixed(3)}</text><text x="220" y="177" fontSize="11">Orbital phase from mid-transit</text></svg>
      <label>Orbital phase {phase.toFixed(3)} · normalized flux {position.flux.toFixed(5)}<input aria-label="Transit orbital phase" type="range" min="-.1" max=".1" step=".0005" value={phase} onChange={(event) => { setPlaying(false); setPhase(Number(event.target.value)); }} /></label>
      <button type="button" className="secondary-button" onClick={() => setPlaying(!playing)}>{playing ? "Pause" : "Play transit"}</button>
    </>}
  </div>;
}

function catalogGeometry(data: TransitComparison) {
  const published = comparisonGeometry(data.nasa?.parameters);
  if (published) return published;
  const { radiusRatio, scaledAxis, inclination } = data;
  return typeof radiusRatio === "number" && typeof scaledAxis === "number" && typeof inclination === "number"
    ? { radiusRatio, scaledAxis, inclination } : null;
}
