"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { readApiResponse, apiErrorMessage } from "@/lib/api-response";
import { asteroidObjectHref, asteroidRunHref, asteroidTileHref, OBJECT_STATUS, type AsteroidObject, type AsteroidObjectDetail } from "@/lib/asteroids";
import { AsteroidObjectBlink } from "./asteroid-object-blink";
import { AsteroidOrbit, objectOrbits, type FollowupAction } from "./asteroid-orbit";
import type { LocalOrbit } from "@/lib/asteroid-orbits";
import type { PixelState } from "@/lib/asteroid-pixels";
import styles from "./asteroids.module.css";

const number = (value: number | null | undefined, digits = 2) => value != null && Number.isFinite(value) ? value.toFixed(digits) : "—";
const DECISION = { keep: "Yes", unsure: "Unsure", artifact: "No", unreviewed: "Undone" } as const;
const catalogResult = { match: "Match", target: "Measured prediction · provisional", close: "Close, not unique", uncertain: "Orbit too uncertain to test", distant: "Too far" };
// JPL's current orbit, when checked, settles what SkyBoT's catalog orbit could not.
const jplResult = (jpl: { result: "match" | "ruled_out" | "lost" | "possible"; sigma3_arcsec: number; max_separation_arcsec?: number }) =>
  jpl.result === "lost" ? "Lost orbit (JPL, 3σ over 1°)" : `${{ match: "Match on JPL's orbit", ruled_out: "Ruled out by JPL", possible: "Not ruled out by JPL" }[jpl.result]} · ${number(jpl.max_separation_arcsec)}″ away, 3σ ${number(jpl.sigma3_arcsec)}″`;
export const objectName = (item: { name: string | null; nights: string[]; key: string }) => item.name ?? (item.key.startsWith("flag-") ? `Marked object · ${item.nights[0] ?? ""}` : `Candidate · ${item.nights[0] ?? ""} · ${item.key.slice(-6)}`);

function useObjects<T>(path: string, fallback: string) {
  const [data, setData] = useState<T | null>(null), [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    void fetch(`/api/asteroids/${path}`, { cache: "no-store", signal: controller.signal }).then(r => readApiResponse<T>(r, fallback)).then(setData)
      .catch(e => { if (!controller.signal.aborted) setError(apiErrorMessage(e, fallback)); });
    return () => controller.abort();
  }, [path, fallback]);
  return { data, error };
}

export function AsteroidObjects() {
  const { data, error } = useObjects<{ items: AsteroidObject[] }>("objects", "Could not load objects");
  const [scope, setScope] = useState<"all" | "mine">("all"), [query, setQuery] = useState("");
  const items = (data?.items ?? []).filter(o => (scope === "all" || o.mine) && `${objectName(o)} ${o.nights.join(" ")} ${o.observers.join(" ")}`.toLowerCase().includes(query.trim().toLowerCase()));
  return <section className={styles.history} aria-label="Objects">
    <div className={styles.runHeading}><h2>Objects</h2><div className={styles.runTabs} aria-label="Object scope"><button className="text-button" aria-pressed={scope === "all"} onClick={() => setScope("all")}>All</button><button className="text-button" aria-pressed={scope === "mine"} onClick={() => setScope("mine")}>Mine</button></div></div>
    <label className={styles.runSearch}>Find a name, date or observer<input type="search" value={query} onChange={e => setQuery(e.target.value)} /></label>
    {!data && !error ? <p role="status">Loading objects…</p> : error ? <p role="alert">{error}</p> : <>
      <div className={styles.runTable}><table><thead><tr><th scope="col">Object</th><th scope="col">Status</th><th scope="col">Nights</th><th scope="col">Sources</th><th scope="col">Mag</th><th scope="col">Updated</th><th scope="col">Observers</th></tr></thead><tbody>
        {items.map(o => <tr key={o.key}><td><Link href={asteroidObjectHref(o.key)}>{objectName(o)}</Link></td><td>{OBJECT_STATUS[o.status]}{o.votes.artifact ? ` · ${o.votes.artifact} No` : ""}</td><td>{o.nights.length}</td><td>{o.sources.join(", ")}</td><td>{o.mag != null ? `${number(o.mag, 1)} ${o.bands.join(", ")}` : "—"}</td><td>{o.updated_at.slice(0, 10)}</td><td>{o.observers.join(", ")}</td></tr>)}
      </tbody></table></div>
      {!items.length && <p>{scope === "mine" ? "No objects yet. They appear here after you mark one with Yes or Unsure." : "No objects match."}</p>}
    </>}
  </section>;
}

export function AsteroidObjectPage({ objectKey, orbits, search, onRetryOrbit, onFollowup }: { objectKey: string; orbits: LocalOrbit[]; search?: { key: string; state: PixelState }; onRetryOrbit: (key: string) => void; onFollowup: (item: LocalOrbit, action: FollowupAction) => void }) {
  const { data, error } = useObjects<AsteroidObjectDetail>(`objects/${encodeURIComponent(objectKey)}`, "Could not load this object");
  if (error) return <p className={styles.error} role="alert">{error}</p>;
  if (!data) return <p role="status">Loading object…</p>;
  const identities = data.members.find(m => m.identities?.length)?.identities ?? [];
  const calibration = data.members.find(m => m.calibration)?.calibration;
  // Blink the run this object was found in, with the measurer's own positions when available.
  const marked = data.members.filter(m => m.marks?.length);
  const best = (list: typeof marked) => [...list].sort((a, b) => Number(!!b.observations) - Number(!!a.observations) || Number(b.mine) - Number(a.mine))[0];
  const blinked = best(marked.filter(m => m.run_id === data.run_id)) ?? best(marked);
  return <section className={styles.evidence} aria-label="Object">
    <div className={styles.runHeading}><h2>{objectName(data)}</h2><span>{OBJECT_STATUS[data.status]}</span></div>
    {blinked && <AsteroidObjectBlink key={`${blinked.run_id}:${blinked.finding_id ?? ""}`} member={blinked} />}
    <dl className={styles.measurements}>
      <div><dt>Nights</dt><dd>{data.nights.join(", ")}</dd></div>
      <div><dt>Sources</dt><dd>{data.sources.join(", ")}</dd></div>
      <div><dt>Magnitude (median)</dt><dd>{data.mag != null ? `${number(data.mag)} ${data.bands.join(", ")}` : "—"}</dd></div>
      <div><dt>Reference catalogs</dt><dd>{calibration?.astrometric_catalog || calibration?.photometric_catalog ? `${calibration.astrometric_catalog?.join(", ") ?? "—"} positions · ${calibration.photometric_catalog?.join(", ") ?? "—"} photometry` : "—"}</dd></div>
      <div><dt>Decisions</dt><dd>{(["keep", "unsure", "artifact"] as const).filter(d => data.votes[d]).map(d => `${data.votes[d]} ${DECISION[d]}`).join(" · ") || "—"}</dd></div>
      <div><dt>Observers</dt><dd>{data.observers.join(", ")}</dd></div>
    </dl>
    {data.members.find(m => m.summary) && <p>{data.members.find(m => m.summary)!.summary}</p>}
    {!!identities.length && <><h3>{data.status === "known" ? "Catalog check" : "Possible catalog matches"}</h3><div className={styles.runTable}><table><thead><tr><th>Object</th><th>Exposures</th><th>Largest separation</th><th>Largest catalog uncertainty</th><th>Result</th></tr></thead><tbody>{identities.map(item => <tr key={item.id}><td>{item.name}</td><td>{item.exposures}</td><td>{number(item.max_separation_arcsec)} ″</td><td>{number(item.max_uncertainty_arcsec)} ″</td><td>{item.jpl ? jplResult(item.jpl) : catalogResult[item.result]}</td></tr>)}</tbody></table></div></>}
    {objectOrbits(orbits, data.members).map(item => <AsteroidOrbit key={item.key} item={item} search={search?.key === item.key ? search.state : undefined} onRetry={() => onRetryOrbit(item.key)} onFollowup={action => onFollowup(item, action)} />)}
    {data.members.map((m, i) => <section key={`${m.run_id}:${m.observer_code}:${i}`} aria-label={`Measurement ${i + 1}`}>
      <h3>{m.source} · {m.search.date} · {m.observer_code} · {DECISION[m.decision]}</h3>
      {m.observations ? <>
        <p>{number(m.rate_arcsec_hour)} ″/hour · fit residual {number(m.rms_arcsec, 3)} ″ · {number(m.span_minutes)} min</p>
        <div className={styles.runTable}><table><thead><tr><th>Exposure</th><th>UTC midpoint</th><th>RA (°)</th><th>Dec (°)</th><th>Uncertainty (″)</th><th>S/N</th><th>Mag</th></tr></thead><tbody>
          {m.observations.map(o => <tr key={o.exposure}><td>{o.exposure}</td><td>{o.date_utc?.replace("T", " ").replace("Z", "")}</td><td>{number(o.ra, 7)}</td><td>{number(o.dec, 7)}</td><td>{number(o.uncertainty_arcsec, 3)}</td><td>{number(o.snr, 1)}</td><td>{o.mag != null ? `${number(o.mag)} ± ${number(o.mag_uncertainty)} ${o.band ?? ""}` : "—"}</td></tr>)}
        </tbody></table></div>
      </> : <p>{m.reason ?? (m.state === "ready" ? "No measurement saved." : "Measurement pending on the reviewer's device.")}</p>}
      {m.run_id ? <Link className={styles.sourceLink} href={asteroidRunHref(m.run_id, m.mine ? "results" : "review", m.finding_id)}>Open run →</Link> : m.rubin_job ? <Link className={styles.sourceLink} href={asteroidTileHref(m.rubin_job, m.track_id)}>Open tile →</Link> : <span>{m.source}{m.station ? ` · station ${m.station}` : ""}</span>}
    </section>)}
  </section>;
}
