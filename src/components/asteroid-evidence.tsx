"use client";
import { useState } from "react";
import type { AsteroidFinding, AsteroidDecision } from "@/lib/asteroids";
import type { FieldPreview } from "@/lib/asteroid-pixels";
import { findingStatus } from "./asteroid-findings";
import styles from "./asteroids.module.css";

const number = (value: number | undefined, digits = 2) => Number.isFinite(value) ? value!.toFixed(digits) : "—";
const external = { target: "_blank", rel: "noreferrer" };
const catalogResult = { match: "Match", target: "Measured prediction · provisional", close: "Close, not unique", uncertain: "Orbit too uncertain to test", distant: "Too far" };
// JPL's current orbit, when checked, settles what SkyBoT's catalog orbit could not.
const jplResult = (jpl: { result: "match" | "ruled_out" | "lost" | "possible"; sigma3_arcsec: number; max_separation_arcsec?: number }) =>
  jpl.result === "lost" ? "Lost orbit (JPL, 3σ over 1°)" : `${{ match: "Match on JPL's orbit", ruled_out: "Ruled out by JPL", possible: "Not ruled out by JPL" }[jpl.result]} · ${number(jpl.max_separation_arcsec)}″ away, 3σ ${number(jpl.sigma3_arcsec)}″`;
const sourceURL = (value?: string) => value?.startsWith("https://datalab.noirlab.edu/") ? value : undefined;

function download(value: string, filename: string, type: string) {
  const url = URL.createObjectURL(new Blob([value], { type }));
  const link = document.createElement("a"); link.href = url; link.download = filename; link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function AsteroidEvidence({ finding, preview, onFrame, onChange, onUndo, onRetry, analyzing }: { finding?: AsteroidFinding; preview: FieldPreview; onFrame: (index: number) => void; onChange?:(finding:AsteroidFinding,decision:AsteroidDecision)=>Promise<void>; onUndo?:(finding:AsteroidFinding)=>Promise<void>; onRetry?:(finding:AsteroidFinding)=>Promise<void>; analyzing?:boolean }) {
  const [busy,setBusy]=useState(false),[error,setError]=useState("");
  const revise=async(action:()=>Promise<void>)=>{setBusy(true);setError("");try{await action();}catch(e){setError(e instanceof Error?e.message:"Could not update classification");}finally{setBusy(false);}};
  if (!finding) return <p className={styles.savedDecision}>Mark an object with Yes or Unsure to measure its motion.</p>;
  const track = finding.result?.track;
  const observations = track?.observations ?? [];
  const check = track?.known_object_check;
  const identities = check?.identities ?? [];
  const calibration = track?.calibration;
  const magnitudes = observations.flatMap(o => o.mag != null ? [o.mag] : []);
  const csv = ["exposure,utc,mjd_utc,ra_deg,dec_deg,uncertainty_arcsec,snr,mag,mag_uncertainty,band,astrometric_catalog,photometric_catalog", ...observations.map(o => [o.exposure, o.date_utc, o.mjd_utc, o.ra, o.dec, o.uncertainty_arcsec ?? "", o.snr ?? "", o.mag?.toFixed(3) ?? "", o.mag_uncertainty?.toFixed(3) ?? "", o.band ?? "", calibration?.astrometric_catalog?.join(" ") ?? "", calibration?.photometric_catalog?.join(" ") ?? ""].join(","))].join("\n");
  return <section className={styles.evidence} aria-label="Object results">
    <div className={styles.runHeading}><h2>{findingStatus(finding)}</h2><span>{finding.observer_code} · {finding.updated_at.slice(0, 16).replace("T", " ")} UTC</span></div>
    {(track?.catalog_status === "ambiguous" || track?.catalog_status === "catalog_match") && <p>{check?.summary}</p>}
    {track?.catalog_status === "unchecked" && <p>Some catalog queries did not finish.</p>}
    {finding.result?.reason && <p>{finding.result.reason}</p>}
    {!track&&finding.decision!=='artifact'&&finding.decision!=='unreviewed'&&onRetry&&<button className="primary-button" disabled={busy||analyzing} onClick={()=>void revise(()=>onRetry(finding))}>{analyzing?'Analyzing…':'Analyze on this device'}</button>}
    {track && <>
      <dl className={styles.measurements}>
        <div><dt>Measured positions</dt><dd>{observations.length} / {preview.total - (finding.excluded_frames?.length ?? 0)} included frames</dd></div>
        <div><dt>Motion</dt><dd>{number(track.rate_arcsec_hour)} ″/hour</dd></div>
        <div><dt>Fit residual (RMS)</dt><dd>{number(track.rms_arcsec, 3)} ″</dd></div>
        <div><dt>Time span</dt><dd>{number(track.span_minutes)} min</dd></div>
        <div><dt>Magnitude (median)</dt><dd>{magnitudes.length ? `${number([...magnitudes].sort((a, b) => a - b)[Math.floor(magnitudes.length / 2)])} ${calibration?.bands?.join(", ") ?? ""}` : "—"}</dd></div>
        <div><dt>Reference catalogs</dt><dd>{calibration?.astrometric_catalog || calibration?.photometric_catalog ? `${calibration.astrometric_catalog?.join(", ") ?? "—"} positions · ${calibration.photometric_catalog?.join(", ") ?? "—"} photometry` : "—"}</dd></div>
      </dl>
      {!!identities.length && <><h3>{track.catalog_status === "catalog_match" ? "Catalog check" : "Possible catalog matches"}</h3><div className={styles.runTable}><table><thead><tr><th>Object</th><th>Exposures</th><th>Largest separation</th><th>Largest catalog uncertainty</th><th>Result</th></tr></thead><tbody>{identities.map(item => <tr key={item.id}><td>{item.name}</td><td>{item.exposures} / {observations.length}</td><td>{number(item.max_separation_arcsec)} ″</td><td>{number(item.max_uncertainty_arcsec)} ″</td><td>{item.jpl ? jplResult(item.jpl) : catalogResult[item.result]}</td></tr>)}</tbody></table></div></>}
      <h3>Measured positions</h3>
      <div className={styles.runTable}><table><thead><tr><th>Frame</th><th>UTC midpoint</th><th>RA (°)</th><th>Dec (°)</th><th>Uncertainty (″)</th><th>S/N</th><th>Mag</th></tr></thead><tbody>{observations.map(o => {
        const index = preview.rows?.findIndex(r => r.obs_id === o.exposure) ?? -1;
        return <tr key={o.exposure}><td>{index >= 0 ? <button className="text-button" onClick={() => onFrame(index)}>{index + 1}</button> : o.exposure}</td><td>{o.date_utc.replace("T", " ").replace("Z", "")}</td><td>{number(o.ra, 7)}</td><td>{number(o.dec, 7)}</td><td>{number(o.uncertainty_arcsec, 3)}</td><td>{number(o.snr, 1)}</td><td>{o.mag != null ? `${number(o.mag)} ± ${number(o.mag_uncertainty ?? undefined)} ${o.band ?? ""}` : "—"}</td></tr>;
      })}</tbody></table></div>
      {!!magnitudes.length && <p>Aperture magnitudes on each image&apos;s {calibration?.photometric_catalog?.join(", ") ?? "archive"} zero point, without aperture correction.</p>}
      {track.catalog_status !== "catalog_match" && <p>{track.catalog_status !== "unmatched" ? "Orbit fitting waits for an unmatched candidate accepted as Yes." : finding.decision !== "keep" ? "Accept this object as Yes to request an orbit fit." : "Orbit fit status appears below when available."}</p>}
    </>}
    {!!finding.result?.failed_exposures?.length && <><h3>Unmeasured frames</h3>{finding.result.failed_exposures.map(f => <p key={f.exposure}>{f.exposure}: {f.reason}</p>)}</>}
    {track?.catalog_status !== "catalog_match" ? <div className={styles.runTabs} aria-label="Object classification"><span>Your call</span>{([['keep','Yes'],['artifact','No'],['unsure','Unsure']] as const).map(([decision,label])=><button className="text-button" key={decision} disabled={busy||!onChange} aria-pressed={finding.decision===decision} onClick={()=>void revise(()=>onChange!(finding,decision))}>{label}</button>)}{finding.decision!=='unreviewed'&&onUndo&&<button className="text-button" disabled={busy} onClick={()=>void revise(()=>onUndo(finding))}>Undo</button>}</div>
      : finding.decision!=='unreviewed'&&onUndo&&<div className={styles.runTabs}><button className="text-button" disabled={busy} onClick={()=>void revise(()=>onUndo(finding))}>Remove flag</button></div>}
    {error&&<p role="alert" className={styles.error}>{error}</p>}
    <div className={styles.evidenceActions}>
      {!!observations.length && <button className="secondary-button" onClick={() => download(csv, `asteroid-${finding.id}.csv`, "text/csv")}>Download positions</button>}
      <button className="text-button" onClick={() => download(JSON.stringify(finding, null, 2), `asteroid-${finding.id}.json`, "application/json")}>Download full result</button>
      <a {...external} href="https://ssp.imcce.fr/webservices/skybot/">Catalog source: SkyBoT ↗</a>
    </div>
  </section>;
}

export function AsteroidSources({ preview }: { preview: FieldPreview }) {
  return <section className={styles.evidence} aria-label="Image sources">
    <h2>DECam · NOIRLab public archive</h2>
    <p>Blanco 4-m telescope, Cerro Tololo · {preview.search.date} · {preview.search.ra.toFixed(6)}°, {preview.search.dec.toFixed(6)}°</p>
    <div className={styles.runTable}><table><thead><tr><th>Frame</th><th>Exposure</th><th>UTC start</th><th>Seconds</th><th>Filter</th><th>Archive files</th></tr></thead><tbody>{preview.frames.map(frame => <tr key={frame.index}>
      <td>{frame.index + 1}</td><td>{frame.source?.exposure ?? preview.rows?.[frame.index]?.obs_id}</td><td>{frame.date_utc.replace("T", " ")}</td><td>{frame.source?.exptime ?? preview.rows?.[frame.index]?.exptime}</td><td>{frame.source?.filter ?? preview.rows?.[frame.index]?.obs_bandpass}</td>
      <td>{Object.entries(frame.source?.products ?? {}).map(([kind, product]) => sourceURL(product.url) && <a key={kind} className={styles.sourceLink} {...external} href={sourceURL(product.url)}>{kind === "image" ? "FITS image" : "Quality mask"} ↗</a>)}</td>
    </tr>)}</tbody></table></div>
    <a className={styles.sourceLink} {...external} href="https://astroarchive.noirlab.edu/">Open NOIRLab archive ↗</a>
  </section>;
}
