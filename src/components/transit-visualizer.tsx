"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { limbIntensity, savedTransitFlux, transitPosition, validTransitGeometry, type LimbDarkening, type TransitGeometry } from "@/lib/transit-geometry";
import { comparisonGeometry, formatTransitParameter, PARAMETER_ROWS, type TransitComparison } from "@/lib/transit-comparison";
import { catalogHost } from "@/lib/reference-aids";
import { useObservationFetch } from "@/lib/execution-context";
import { readApiResponse } from "@/lib/api-response";

export function TransitVisualizer({ planetName, jobId, publicId, active = true, resultReady = false }: { planetName?: string | null; jobId?: string; publicId?: string; active?: boolean; resultReady?: boolean }) {
  const [opened, setOpened] = useState(true);
  if (publicId) return <GeometryControls key={`${publicId}:${planetName}`} publicId={publicId} planetName={planetName} resultReady={resultReady} active={active} />;
  return <details data-review-ui className="review-settings" open={opened} onToggle={(event) => setOpened(event.currentTarget.open)}><summary>Transit geometry visualizer{planetName ? ` · ${planetName}` : ""}</summary><div hidden={!opened}><GeometryControls key={`${jobId}:${planetName}`} jobId={jobId} planetName={planetName} resultReady={resultReady} /></div></details>;
}

function GeometryControls({ jobId, publicId, active = true, planetName, resultReady }: { jobId?: string; publicId?: string; active?: boolean; planetName?: string | null; resultReady: boolean }) {
  const fetch = useObservationFetch();
  const [model, setModel] = useState<TransitGeometry>({ radiusRatio: .1, scaledAxis: 8, inclination: 89, u1: .3, u2: .2 });
  const [phase, setPhase] = useState(-.05);
  const [playing, setPlaying] = useState(false);
  const [source, setSource] = useState("Example geometry");
  const [loading, setLoading] = useState(Boolean(publicId || (jobId && catalogHost(planetName ?? ""))));
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [error, setError] = useState("");
  const [comparison, setComparison] = useState<TransitComparison | null>(null);
  const [ownResult, setOwnResult] = useState<TransitComparison["result"]>(null);
  const [resultError, setResultError] = useState("");
  const interacted = useRef(false);
  const appliedPriority = useRef(0);
  useEffect(() => {
    if ((!jobId && !publicId) || !planetName || (!publicId && !catalogHost(planetName))) return;
    const abort = new AbortController();
    let resultAvailable = false;
    const request = async (options: Record<string, string>) => {
      const endpoint = publicId ? `/api/gallery/${encodeURIComponent(publicId)}/transit-model` : `/api/jobs/${jobId}/transit-model`;
      const response = await fetch(`${endpoint}?${new URLSearchParams({ ...(!publicId ? { planet_name: planetName } : {}), ...options })}`, {
        cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(30_000)]),
      });
      return readApiResponse<TransitComparison>(response, "Could not load transit parameters");
    };
    const apply = (geometry: ReturnType<typeof comparisonGeometry>, label: string, priority: number, limbDarkening?: LimbDarkening | null) => {
      if (!geometry || abort.signal.aborted || interacted.current || priority < appliedPriority.current
        || !validTransitGeometry({ ...geometry, u1: .3, u2: .2 })) return;
      appliedPriority.current = priority;
      const profile = validTransitGeometry({ ...geometry, u1: .3, u2: .2, limbDarkening }) ? limbDarkening : null;
      setModel(current => ({ ...current, ...geometry, limbDarkening: profile })); setSource(label);
    };
    // Local results must remain available even while the external catalog is slow.
    if (resultReady) void (async () => {
      try {
        const data = await request({ catalog: "false" });
        if (abort.signal.aborted) return;
        if (data.result) { resultAvailable = true; setOwnResult(data.result); setResultError(""); }
        else if (!resultAvailable) setResultError("Saved fit values are unavailable for this run.");
        apply(comparisonGeometry(data.result?.parameters), "Your calculated values", 2, data.result?.limbDarkening);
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
          apply(comparisonGeometry(data.result.parameters), "Your calculated values", 2, data.result.limbDarkening);
        }
        apply(catalogGeometry(data), "NASA values", 1, data.result?.limbDarkening);
      } catch (reason) {
        if (!abort.signal.aborted) setError(reason instanceof Error ? reason.message : "Could not load NASA parameters.");
      } finally { if (!abort.signal.aborted) setLoading(false); }
    })();
    return () => abort.abort();
  }, [fetch, jobId, publicId, planetName, resultReady, loadAttempt]);
  const nasa = comparison?.nasa;
  const ownGeometry = comparisonGeometry(ownResult?.parameters);
  const publishedGeometry = comparison ? catalogGeometry(comparison) : null;
  const canShow = (geometry: ReturnType<typeof comparisonGeometry>) => geometry !== null && validTransitGeometry({ ...geometry, u1: .3, u2: .2 });
  const missingNasa = [["radiusRatio", "Rp/R★"], ["scaledAxis", "a/R★"], ["inclination", "inclination"]]
    .filter(([key]) => !Number.isFinite(nasa?.parameters[key as "radiusRatio" | "scaledAxis" | "inclination"]?.value))
    .map(([, label]) => label);
  const derivedAxis = nasa?.parameters.scaledAxis?.derivedFrom?.join(",") === "pl_orbsmax,st_rad";
  const show = (geometry: ReturnType<typeof comparisonGeometry>, label: string) => {
    if (!geometry) return;
    const limbDarkening = ownResult?.limbDarkening;
    const profile = validTransitGeometry({ ...geometry, u1: .3, u2: .2, limbDarkening }) ? limbDarkening : null;
    interacted.current = true; setModel({ ...geometry, u1: .3, u2: .2, limbDarkening: profile }); setSource(label);
  };
  const gradient = useId();
  const valid = validTransitGeometry(model);
  const savedCurve = ownResult?.curve && ownResult.curve.length >= 2 ? ownResult.curve : null;
  const nativeCurve = source === "Your calculated values" ? savedCurve : null;
  // Both choices use the same observed phase window. Never extrapolate the
  // saved model beyond the times EXOTIC actually evaluated.
  const phaseMin = savedCurve?.[0].phase ?? -.1;
  const phaseMax = savedCurve?.[savedCurve.length-1].phase ?? .1;
  const currentPhase = Math.max(phaseMin, Math.min(phaseMax, phase));
  // EXOTIC's duration counts only time inside the frames; NASA's spans first to last contact.
  const period = ownResult?.parameters.period?.value ?? nasa?.parameters.period?.value;
  const frameHours = savedCurve && period ? (phaseMax-phaseMin)*period*24 : null;
  const nasaHours = nasa?.parameters.durationHours?.value;
  useEffect(() => {
    if (!playing || !valid || !active) return;
    const timer = setInterval(() => setPhase((value) => value >= phaseMax ? phaseMin : Math.max(phaseMin, value)+(phaseMax-phaseMin)/200), 80);
    return () => clearInterval(timer);
  }, [playing, valid, phaseMin, phaseMax, active]);
  const curve = useMemo(() => valid ? Array.from({ length: 401 }, (_, i) => {
    const p = phaseMin+(phaseMax-phaseMin)*i/400;
    return { phase: p, flux: transitPosition(p, model).flux };
  }) : [], [valid, model, phaseMin, phaseMax]);
  const publishedMinimum = useMemo(() => {
    const geometry = comparison ? catalogGeometry(comparison) : null;
    if (!geometry) return 1;
    const candidate = { ...geometry, u1: .3, u2: .2, limbDarkening: ownResult?.limbDarkening };
    if (!validTransitGeometry(candidate)) candidate.limbDarkening = null;
    if (!validTransitGeometry(candidate)) return 1;
    return Math.min(...Array.from({length:401}, (_, i) => transitPosition(phaseMin+(phaseMax-phaseMin)*i/400, candidate).flux));
  }, [comparison, ownResult, phaseMin, phaseMax]);
  const position = valid ? transitPosition(currentPhase, model) : null;
  const flux = nativeCurve ? savedTransitFlux(currentPhase, nativeCurve) : position?.flux;
  const displayedCurve = nativeCurve ?? curve;
  const low = Math.min(.999, publishedMinimum, ...(savedCurve ?? displayedCurve).map((point) => point.flux), ...displayedCurve.map((point) => point.flux)) - .002;
  const x = (p: number) => 40+520*(p-phaseMin)/(phaseMax-phaseMin);
  const path = displayedCurve.map((point, i) => `${i ? "L" : "M"}${x(point.phase)},${20+130*(1-point.flux)/(1-low)}`).join(" ");
  const controls: [keyof Omit<TransitGeometry, "limbDarkening">, string, number, number, number][] = [["radiusRatio", "Planet/star radius ratio", .005, .5, .005], ["scaledAxis", "Orbital distance/star radius", 2, 100, .1], ["inclination", "Inclination (°)", 0, 90, .1]];
  if (!model.limbDarkening) controls.push(["u1", "Illustrative quadratic u1", 0, 1, .01], ["u2", "Illustrative quadratic u2", 0, 1, .01]);
  return <div className="transit-visualizer">
    {(jobId || publicId) && planetName && <>
      <div className="transit-geometry-actions" role="group" aria-label="Transit data source">
        <button type="button" className="secondary-button" aria-pressed={source === "NASA values"} disabled={!canShow(publishedGeometry)} onClick={() => show(publishedGeometry, "NASA values")}>NASA values</button>
        <button type="button" className="secondary-button" aria-pressed={source === "Your calculated values"} disabled={!canShow(ownGeometry)} onClick={() => show(ownGeometry, "Your calculated values")}>{publicId ? "Calculated values" : "Your calculated values"}</button>
      </div>
      <details className="transit-adjustments" open={Boolean(nasa && !canShow(publishedGeometry))}><summary>Parameters</summary>
      <div className="transit-comparison-scroll"><table className="transit-comparison" aria-label={`${publicId ? "Observation fit" : "Your result"} compared with NASA archive values`}>
        <thead><tr><th scope="col">Parameter</th><th scope="col">{publicId ? "Observation fit" : "Your result"}</th><th scope="col">NASA archive{nasa && (nasa.stale || error) ? " (saved)" : ""}</th></tr></thead>
        <tbody>{PARAMETER_ROWS.map(([key, label]) => <tr key={key}><th scope="row">{label}</th><td>{formatTransitParameter(ownResult?.parameters[key])}{key === "durationHours" && ownResult?.parameters[key] && " (within frames)"}</td><td>{formatTransitParameter(nasa?.parameters[key])}{nasa?.parameters[key]?.kind === "derived" && " (derived)"}</td></tr>)}</tbody>
      </table></div>
      <div className="transit-comparison-foot">{!resultReady && <span>Run EXOTIC to add your result.</span>}{nasa && <a href={nasa.sourceUrl} target="_blank" rel="noreferrer">NASA published values</a>}<button type="button" className="text-button" disabled={loading} onClick={() => setLoadAttempt(value => value + 1)}>{loading ? "Loading NASA…" : error ? "Retry NASA lookup" : "Refresh NASA values"}</button></div>
      </details>
      {error && <p role={nasa ? "status" : "alert"} className={nasa ? "review-help" : "star-error"}>{error}</p>}
      {resultError && <p role="status" className="review-help">{resultError}</p>}
      {derivedAxis && <p className="review-help">NASA a/R★ is derived from orbital distance and stellar radius in the same publication. Uncertainty not propagated.</p>}
      {frameHours && nasaHours && frameHours < nasaHours && <p className="review-help">NASA&apos;s transit lasts {nasaHours.toFixed(1)} h, longer than {publicId ? "these" : "your"} frames ({frameHours.toFixed(1)} h), so they cover only part of it.</p>}
      {nasa && !canShow(publishedGeometry) && <p className="review-help">{missingNasa.length ? `NASA geometry unavailable: missing ${missingNasa.join(", ")}. Available values are shown in Parameters.` : "NASA geometry is outside the supported illustration range. Available values are shown in Parameters."}</p>}
    </>}
    {(publicId || jobId) && source === "Example geometry" ? !nasa && <p className="review-help" role="status">{loading ? "Loading observation geometry…" : "A complete geometry is unavailable for this observation. Available values are listed under Parameters."}</p> : <>
    <details className="transit-adjustments"><summary>Adjust geometry illustration</summary>
      <div className="review-setting-grid">{controls.map(([key, label, min, max, step]) => <label key={key}>{label}<input type="number" min={min} max={max} step={step} value={model[key]} onChange={(event) => { interacted.current = true; setModel({ ...model, [key]: Number(event.target.value) }); setSource("Edited illustration settings"); }} /></label>)}</div>
      {model.limbDarkening && <p className="review-help">EXOTIC nonlinear limb darkening{model.limbDarkening.filter ? ` · ${model.limbDarkening.filter}` : ""}: {model.limbDarkening.coefficients.map((value, i) => `u${i} = ${value}`).join(", ")}</p>}
    </details>
    {!valid ? <p role="alert" className="star-error">Use a physically valid radius, orbit and limb-darkening profile.</p> : position && <>
      <div className="transit-display">
      <svg viewBox="80 0 440 200" role="img" aria-label="Illustrative planet crossing a limb-darkened star"><defs><radialGradient id={gradient}>{[0, .5, .8, 1].map((r) => { const mu=Math.sqrt(1-r*r), brightness=Math.max(0, Math.min(1, limbIntensity(mu, model))); return <stop key={r} offset={`${r*100}%`} stopColor={`rgb(${Math.round(255*brightness)},${Math.round(220*brightness)},${Math.round(150*brightness)})`} />; })}</radialGradient><clipPath id={`${gradient}-clip`}><rect width="600" height="200" /></clipPath></defs><g clipPath={`url(#${gradient}-clip)`}><circle cx="300" cy="100" r="80" fill={`url(#${gradient})`} /><line x1="0" x2="600" y1={100-80*position.y} y2={100-80*position.y} stroke="currentColor" strokeDasharray="4 6" opacity=".2" /><circle cx={300+80*position.x} cy={100-80*position.y} r={80*model.radiusRatio} fill="#15272b" stroke="#aad3cf" /></g></svg>
      <svg viewBox="0 0 600 185" role="img" aria-label={`${nativeCurve ? "Saved EXOTIC model" : "Illustrative normalized transit flux"} versus orbital phase`}><path d="M40 15V155H560" fill="none" stroke="currentColor" opacity=".3" /><path d={path} fill="none" stroke="#267d69" strokeWidth="2" />{flux != null && <circle cx={x(currentPhase)} cy={20+130*(1-flux)/(1-low)} r="4" fill="#267d69" />}<text x="5" y="24" fontSize="10">1.000</text><text x="5" y="154" fontSize="10">{low.toFixed(3)}</text><text x="220" y="177" fontSize="11">Orbital phase from mid-transit</text></svg>
      </div>
      <div className="transit-playback">
      <label><span>Phase {currentPhase.toFixed(3)}</span><input aria-label="Transit orbital phase" type="range" min={phaseMin} max={phaseMax} step={(phaseMax-phaseMin)/400} value={currentPhase} onChange={(event) => { setPlaying(false); setPhase(Number(event.target.value)); }} /></label>
      <button type="button" className="secondary-button" onClick={() => setPlaying(!playing)}>{playing ? "Pause" : "Play transit"}</button>
      </div>
    </>}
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
