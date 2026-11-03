"use client";
import Link from "next/link";
import Image from "next/image";
import { useEffect, useState, type MouseEvent } from "react";
import { readApiResponse, apiErrorMessage } from "@/lib/api-response";
import { asteroidObjectHref, type AsteroidJob, type AsteroidZtfImage, type AsteroidZtfMeasurement } from "@/lib/asteroids";
import styles from "./asteroids.module.css";

const number = (value: number | null | undefined, digits = 2) => value != null && Number.isFinite(value) ? value.toFixed(digits) : "—";

async function post<T>(path: string, body: unknown) {
  return readApiResponse<T>(await fetch(`/api/asteroids/${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), cache: "no-store" }), "The measurement was not saved");
}

/** Public ZTF images holding a predicted asteroid; one click per image measures it on the server. */
export function AsteroidZtf({ job }: { job: AsteroidJob }) {
  const result = job.result as (AsteroidJob["result"] & { designation?: string; images?: AsteroidZtfImage[]; bright_days?: number; limit_magnitude?: number; uncertainty_now_arcsec?: number | null }) | null | undefined;
  const [measurements, setMeasurements] = useState<Record<string, AsteroidZtfMeasurement>>({});
  const [busy, setBusy] = useState(""), [error, setError] = useState(""), [saved, setSaved] = useState<{ key: string } | null>(null);
  useEffect(() => {
    if (job.state !== "ready") return;
    const controller = new AbortController();
    void fetch(`/api/asteroids/jobs/${job.id}/ztf/measurements`, { cache: "no-store", signal: controller.signal }).then(r => readApiResponse<Record<string, AsteroidZtfMeasurement>>(r, "Could not load measurements")).then(setMeasurements).catch(() => {});
    return () => controller.abort();
  }, [job.id, job.state]);
  if (job.state !== "ready" || !result?.images) return null;
  const images = result.images.filter(i => i.available);
  const measured = Object.values(measurements).filter(m => !m.skipped).length;
  const act = async (label: string, path: string, body: unknown) => {
    setBusy(label); setError("");
    try { setMeasurements(await post<Record<string, AsteroidZtfMeasurement>>(path, body)); } catch (e) { setError(apiErrorMessage(e, "The measurement was not saved")); } finally { setBusy(""); }
  };
  const mark = (image: AsteroidZtfImage, event: MouseEvent<HTMLButtonElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect();
    void act(image.id, `jobs/${job.id}/ztf/${image.id}/measure`, { x: Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width)), y: Math.max(0, Math.min(1, (event.clientY - bounds.top) / bounds.height)) });
  };
  const finish = async () => {
    setBusy("finish"); setError("");
    try {
      const finding = await post<{ result: { track: { catalog_id: string | null; catalog_status: string; id: string } } }>(`jobs/${job.id}/ztf/finish`, {});
      const track = finding.result.track;
      setSaved({ key: track.catalog_status === "catalog_match" && track.catalog_id ? `known-${track.catalog_id.replace(/[^A-Za-z0-9_.-]+/g, "_")}` : `track-${track.id}` });
    } catch (e) { setError(apiErrorMessage(e, "Could not save the measurements")); } finally { setBusy(""); }
  };
  return <section className={styles.evidence} aria-label="ZTF images">
    <div className={styles.runHeading}><h2>{result.designation} in ZTF</h2><span>{images.length} images · {result.bright_days} nights brighter than {number(result.limit_magnitude, 0)} · current uncertainty {number(result.uncertainty_now_arcsec, 1)} ″</span></div>
    {!images.length && <p>No public ZTF image holds the prediction while the object was brighter than magnitude {number(result.limit_magnitude, 0)}.</p>}
    <div className={styles.ztfGrid}>{images.map(image => {
      const m = measurements[image.id];
      const radius = Math.max(2, Math.min(45, ((image.predicted.sigma3_arcsec ?? 0) + 2) / image.render!.scale_arcsec_pixel / image.render!.width * 100));
      return <figure key={image.id} className={styles.ztfImage}>
        <button type="button" className={styles.ztfFrame} disabled={!!busy} aria-label={`Mark ${result.designation} in the ${image.filter} image of ${image.id.slice(0, 8)}`} onClick={e => mark(image, e)}>
          <Image unoptimized src={`/api/asteroids/jobs/${job.id}/ztf/${image.id}/preview`} alt="" width={image.render!.width} height={image.render!.width} />
          <span className={`${styles.marker} ${styles.target}`} aria-hidden="true" style={{ left: "50%", top: "50%", width: `${radius * 2}%`, height: `${radius * 2}%` }} />
          {m && !m.skipped && <span className={styles.marker} aria-hidden="true" style={{ left: `${m.marked.x * 100}%`, top: `${m.marked.y * 100}%` }} />}
        </button>
        <figcaption>
          <span>{image.id.slice(0, 4)}-{image.id.slice(4, 6)}-{image.id.slice(6, 8)} · {image.band} · predicted V {number(image.predicted.vmag, 1)} · ±{number(image.predicted.sigma3_arcsec, 1)} ″ · limit {number(image.maglimit, 1)}</span>
          <span>{busy === image.id ? "Measuring…" : m?.skipped ? "Not visible" : m ? `Measured · S/N ${number(m.snr, 1)} · mag ${number(m.mag, 2)}` : "Click the object to measure it"}</span>
          <button type="button" className="text-button" disabled={!!busy} onClick={() => void act(image.id, `jobs/${job.id}/ztf/${image.id}/skip`, {})}>Not visible</button>
        </figcaption>
      </figure>;
    })}</div>
    {error && <p className={styles.error} role="alert">{error}</p>}
    <div className="action-row">
      <button className="primary-button" disabled={!!busy || measured < 2} onClick={() => void finish()}>{busy === "finish" ? "Saving…" : `Save ${measured} measurement${measured === 1 ? "" : "s"}`}</button>
      {saved && <Link href={asteroidObjectHref(saved.key)}>Open object →</Link>}
    </div>
    <p>Positions are measured at the spot you click; two or more images are needed. The result appears under Objects and Reports with station I41.</p>
  </section>;
}
