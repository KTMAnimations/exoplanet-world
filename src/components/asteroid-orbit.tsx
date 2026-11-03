"use client";
import { Download } from "lucide-react";
import type { AsteroidObjectMember } from "@/lib/asteroids";
import type { LocalOrbit } from "@/lib/asteroid-orbits";
import type { PixelState } from "@/lib/asteroid-pixels";
import { AsteroidProgress } from "./asteroid-progress";
import styles from "./asteroids.module.css";

export type FollowupAction = "retry" | "cancel" | "load";
const positions = (observations: { mjd_utc: number; ra: number; dec: number }[]) => observations.map(o => `${o.mjd_utc},${o.ra},${o.dec}`).join(";");
// An orbit belongs to an object when it was fitted from positions measured for it;
// a candidate offered for a second review carries a new track id, not the flagger's.
export const objectOrbits = (items: LocalOrbit[], members: AsteroidObjectMember[]) => {
  const measured = new Set(members.flatMap(m => m.observations ? [positions(m.observations)] : []));
  return items.filter(item => measured.has(positions(item.specification.observations)));
};
const ELEMENTS = [["a_au", "Semi-major axis", "AU"], ["e", "Eccentricity", ""], ["i_deg", "Inclination", "°"],
  ["node_deg", "Ascending node", "°"], ["perihelion_deg", "Argument of perihelion", "°"], ["mean_anomaly_deg", "Mean anomaly", "°"]] as const;
const PHASE = { queued: "Waiting for this device…", loading: "Loading tools…", computing: "Fitting orbit…", error: "Could not compute", done: "" } as const;

/** `search` is this device's progress on the other-nights search started from here. */
export function AsteroidOrbit({ item, search, onRetry, onFollowup }: { item: LocalOrbit; search?: PixelState; onRetry: () => void; onFollowup: (action: FollowupAction) => void }) {
  const { result, followup } = item;
  const download = () => {
    const { jobId, trackId, review, specification, workerVersion } = item;
    const url = URL.createObjectURL(new Blob([JSON.stringify({ jobId, trackId, review, specification, result, workerVersion, followup }, null, 2)], { type: "application/json" }));
    const link = document.createElement("a"); link.href = url; link.download = `orbit-${trackId}.json`; link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return <section aria-label="Orbit">
    <h3>Orbit · this device</h3>
    <p role="status">{item.phase === "done" ? result?.message : PHASE[item.phase]}</p>
    {(item.error || result?.reason) && <p>{item.error ?? result?.reason}</p>}
    {result?.elements && <>
      <dl className={styles.measurements}>{ELEMENTS.map(([key, label, unit]) => { const value = result.elements![key], sigma = result.formal_element_sigma?.[key];
        return <div key={key}><dt>{label}</dt><dd>{value === null ? "Undefined" : `${value.toFixed(key === "a_au" || key === "e" ? 4 : 2)}${sigma != null ? ` ± ${sigma.toPrecision(2)}` : ""} ${unit}`}</dd></div>; })}</dl>
      <p>Epoch JD {result.epoch_jd_tdb?.toFixed(6)} TDB · ecliptic J2000. Uncertainties are formal estimates.</p>
    </>}
    {followup && <p>{["queued", "running"].includes(followup.state) ? `Searching other nights · ${followup.cursor} / ${followup.fields.length}`
      : followup.state === "pending" ? `${followup.fields.length - followup.cursor} other nights to search`
      : followup.state === "ready" ? `Other nights searched: ${followup.cursor}. Nights with unmatched tracks: ${followup.groups.length}.` : followup.message}
      {followup.state === "pending" && <> <button className="text-button" onClick={() => onFollowup("load")}>Search other nights</button></>}
      {["failed", "cancelled"].includes(followup.state) && <> <button className="text-button" onClick={() => onFollowup("retry")}>Retry search</button></>}
      {["queued", "running"].includes(followup.state) && <> <button className="text-button" onClick={() => onFollowup("cancel")}>Stop search</button></>}
    </p>}
    {search?.busy && <AsteroidProgress compact label="Other nights" message={search.message} />}
    {search?.error && <p className={styles.error} role="alert">{search.error}</p>}
    {item.phase === "done" && <button className="text-button" onClick={download}><Download size={13} /> Download orbit</button>}
    {item.phase === "error" && <button className="text-button" onClick={onRetry}>Retry orbit</button>}
  </section>;
}
