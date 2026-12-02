"use client";

import { useObservationFetch } from "@/lib/execution-context";

import { useEffect, useState } from "react";
import type { JobRecord } from "@/lib/jobs";
import type { RefitSelection } from "@/lib/reduction-selection";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";

type Review = { revision: string; planet_name: string; observer_code: string; observed_at: string; points: number; filter_name: string;
  filter_min_nm: number; filter_max_nm: number; pixel_binning: string; camera: string; exposure: number | null; omega: number | null;
  stellar: Record<string, number | null>; stellar_source: string; warnings: string[];
  orbital: Record<string, { value: number; uncertainty?: number }>; start_bjd?: number; end_bjd?: number };
type Forecast = { midpoint: number; uncertainty: number; source: string };

export function ReportRefit({ job, observerCode, disabled, onStart }: { job: JobRecord; observerCode: string | null; disabled: boolean; onStart: (settings: RefitSelection) => Promise<void> }) {
  const fetch = useObservationFetch();
  const [review, setReview] = useState<Review | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const abort = new AbortController();
    const load = async () => {
      try {
        const response = await fetch(`/api/jobs/${job.id}/report`, { cache: "no-store", signal: abort.signal });
        setReview(await readApiResponse<Review>(response, "Could not review the report"));
      } catch (reason) { if (!abort.signal.aborted) setError(apiErrorMessage(reason, "Could not review report")); }
    };
    void load();
    return () => abort.abort();
  }, [fetch, job.id]);
  return review ? <ReportForm key={`${job.id}:${review.revision}`} job={job} review={review} observerCode={observerCode} disabled={disabled} onStart={onStart} />
    : <section className="single-task"><h2>{error || "Reading EXOTIC report…"}</h2></section>;
}

const labels: Record<string, string> = { latitude: "Latitude (°)", longitude: "Longitude (°, west is negative)", elevation: "Elevation (m)", width: "Original image width (pixels)", height: "Original image height (pixels)", exposure: "Exposure (seconds)", omega: "Argument of periastron (°)",
  ra: "Right ascension (degrees)", dec: "Declination (degrees)", st_teff: "Stellar temperature (K)", st_met: "Metallicity [Fe/H]", st_logg: "Surface gravity log(g)" };
function fieldLabel(key: string) { const match = /^(.*)err([12])$/.exec(key); return match ? `${labels[match[1]]} ${match[2] === "1" ? "+" : "−"} uncertainty magnitude` : labels[key] ?? key; }

function ReportForm({ job, review, observerCode, disabled, onStart }: { job: JobRecord; review: Review; observerCode: string | null; disabled: boolean; onStart: (settings: RefitSelection) => Promise<void> }) {
  const draftKey = `exoplanet-report-refit:${job.id}:${review.revision}`;
  const [values, setValues] = useState<Record<string, string>>(() => {
    const defaults = { telescope: "", observatory: "", latitude: "", longitude: "", elevation: "", width: "", height: "", exposure: review.exposure === null ? "" : String(review.exposure), omega: review.omega === null ? "" : String(review.omega),
      ...Object.fromEntries(Object.entries(review.stellar).map(([key, value]) => [key, value === null ? "" : String(value)])) };
    try { const saved = JSON.parse(localStorage.getItem(draftKey) ?? "null"); return saved && typeof saved === "object" && Object.values(saved).every((value) => typeof value === "string") ? { ...defaults, ...saved } : defaults; } catch { return defaults; }
  });
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState("");
  // A published time for this transit, when one falls inside the measurements. Off unless chosen.
  const [forecast, setForecast] = useState<Forecast | null>(null);
  const [useForecast, setUseForecast] = useState(false);
  useEffect(() => {
    if (review.start_bjd === undefined || review.end_bjd === undefined) return;
    const abort = new AbortController();
    void globalThis.fetch(`/api/published-transit?${new URLSearchParams({ planet: review.planet_name, start: String(review.start_bjd), end: String(review.end_bjd) })}`, { cache: "no-store", signal: abort.signal })
      .then(response => response.ok ? response.json() : null)
      .then((data: { events?: { midpoint: number; uncertainty: number }[]; source?: string } | null) => {
        const event = data?.events?.length === 1 ? data.events[0] : null;
        if (event && data?.source) setForecast({ ...event, source: data.source });
      }).catch(() => {});
    return () => abort.abort();
  }, [review.planet_name, review.start_bjd, review.end_bjd]);
  useEffect(() => { try { localStorage.setItem(draftKey, JSON.stringify(values)); } catch { /* Draft storage is optional. */ } }, [draftKey, values]);
  const numeric = (key: string) => { if (!values[key]?.trim() || !Number.isFinite(Number(values[key]))) throw new Error(`Enter a verified ${fieldLabel(key).toLowerCase()}.`); return Number(values[key]); };
  const fields = (keys: string[]) => keys.map((key) => <label key={key}>{fieldLabel(key)}<input type="number" step="any" required value={values[key] ?? ""} onChange={(event) => { setValues({ ...values, [key]: event.target.value }); setConfirmed(false); }} /></label>);
  return <form className="observation-review" onSubmit={(event) => {
    event.preventDefault(); setError("");
    try {
      if (!confirmed) throw new Error("Confirm the report and settings first.");
      const settings: RefitSelection = { revision: review.revision, telescope: values.telescope.trim(), observatory: values.observatory.trim(), latitude: numeric("latitude"), longitude: numeric("longitude"), elevation: numeric("elevation"), width: numeric("width"), height: numeric("height"), exposure: numeric("exposure"), omega: numeric("omega"), stellar: Object.fromEntries(Object.keys(review.stellar).map((key) => [key, numeric(key)])) };
      if (forecast && useForecast) Object.assign(settings, { mid_transit: forecast.midpoint, mid_transit_uncertainty: forecast.uncertainty, mid_transit_source: `Published TTV forecast, ${forecast.source}` });
      void onStart(settings).catch((reason) => setError(apiErrorMessage(reason, "Could not refit this report")));
    } catch (reason) { setError(apiErrorMessage(reason, "Check the report settings")); }
  }}>
    <h2>Refit {review.planet_name}</h2>
    <p>{review.points} saved measurements · {review.observed_at} · observer {review.observer_code}</p>
    <p className="review-help">Filter: {review.filter_name} ({review.filter_min_nm}–{review.filter_max_nm} nm) · {review.camera} · {review.pixel_binning}.</p>
    <details className="review-settings"><summary>Orbital parameters recovered from the report</summary><dl>{Object.entries(review.orbital).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value.value}{value.uncertainty !== undefined && ` ± ${value.uncertainty}`}</dd></div>)}</dl></details>
    <fieldset disabled={disabled} className="review-settings"><legend>Original observing setup</legend><div className="review-setting-grid">
      {(["telescope", "observatory"] as const).map((key) => <label key={key}>{key === "telescope" ? "Telescope (original name, e.g. Cecilia)" : "Observatory"}<input required={key === "telescope"} value={values[key]} onChange={(event) => { setValues({ ...values, [key]: event.target.value }); setConfirmed(false); }} /></label>)}
      {fields(["latitude", "longitude", "elevation", "width", "height", "exposure", "omega"])}
    </div></fieldset>
    <details className="review-settings" open={Object.keys(review.stellar).some((key) => !values[key])}><summary>Review stellar parameters and uncertainties</summary><p className="review-help">{review.stellar_source}. Uncertainties are positive magnitudes.</p><fieldset disabled={disabled} className="review-setting-grid">{fields(Object.keys(review.stellar))}</fieldset></details>
    {forecast && <fieldset disabled={disabled} className="review-settings"><legend>Mid-transit starting time</legend>
      <label><input type="checkbox" checked={useForecast} onChange={(event) => { setUseForecast(event.target.checked); setConfirmed(false); }} /> Start EXOTIC’s search at the published time for this transit: {forecast.midpoint.toFixed(4)} ± {forecast.uncertainty.toFixed(4)} BJD_TDB</label>
      <p className="review-help">The report’s fit is at {review.orbital.Tc?.value ?? "an unrecorded time"}. EXOTIC still fits the time; the result records this choice. <a href={forecast.source} target="_blank" rel="noreferrer">Source</a></p>
    </fieldset>}
    {review.warnings.map((warning) => <p className="review-help" key={warning}>{warning}</p>)}
    {observerCode !== review.observer_code && <p className="star-error">This report belongs to observer {review.observer_code}. Sign into that AAVSO account to start the refit.</p>}
    <label><input type="checkbox" checked={confirmed} disabled={disabled} onChange={(event) => setConfirmed(event.target.checked)} /> I checked the original observing setup and the stellar parameters for this refit.</label>
    {error && <p role="alert" className="star-error">{error}</p>}
    <button className="primary-button" disabled={disabled || !confirmed || observerCode !== review.observer_code}>{disabled ? "Starting EXOTIC…" : "Start report refit"}</button>
  </form>;
}
