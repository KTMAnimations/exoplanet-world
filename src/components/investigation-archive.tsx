import { ArrowUpRight } from "lucide-react";
import type { ArchiveStar, InvestigationArchive } from "@/lib/investigations";
import styles from "./discovery.module.css";

const photometry = { eclipse: "Dims at transit times", cleared: "Cleared", inconclusive: "Inconclusive" } as const;
const ratios: [number, string][] = [[1 / 3, "A third"], [0.5, "Half"], [1, "Same"], [2, "Twice"], [3, "Three times"]];
const ratioLabel = (value: number | null) => value == null ? "—" : ratios.find(([ratio]) => Math.abs(ratio - value) < 1e-6)?.[1] ?? "—";
const depth = (value: number | null | undefined) => value == null ? "—" : value > 1 ? "Too faint" : value >= 0.01 ? `${(value * 100).toFixed(1)}%` : `${Math.round(value * 1e6).toLocaleString()} ppm`;
const brightness = (star: ArchiveStar) => star.rp != null ? `RP ${star.rp.toFixed(2)}` : star.g != null ? `G ${star.g.toFixed(2)}` : "—";

/** Nearby-star, variable-star, ZTF/Rubin and LCO archive evidence behind the check rows. */
export function InvestigationArchiveEvidence({ archive }: { archive: InvestigationArchive }) {
  if (!archive.version) return null;
  const radius = `${((archive.radius_arcsec ?? 150) / 60).toFixed(1)}′`;
  const stars = archive.stars ?? [], variables = archive.variables ?? [], nights = archive.lco?.nights ?? [];
  return <details className={styles.methods}><summary>Archive evidence</summary>
    <p>Gaia DR3, VSX, ASAS-SN, ZTF and Gaia variable-star catalogs, ZTF and Rubin photometry, and the public LCO archive, within {radius} of the star. Timing: {archive.ephemeris_source}. {archive.depth_ppm != null && <>Depth used: {Math.round(archive.depth_ppm).toLocaleString()} ppm.</>}</p>
    {!!archive.blended?.length && <p>Gaia DR3 resolves {archive.blended.length} stars within 2″ of this TIC star: {archive.blended.map(star => `${star.source_id} (${brightness(star)}, ${star.separation_arcsec.toFixed(1)}″)`).join(", ")}. TESS sees them as one star.</p>}
    {archive.target?.ruwe != null && <p className={styles.caption}>Target Gaia DR3 {archive.target.source_id}: RUWE {archive.target.ruwe.toFixed(2)}{archive.target.ruwe > 1.4 ? ", above the 1.4 often used to flag unresolved companions" : ""}.</p>}
    <h4>Nearby stars that could cause the signal</h4>
    {stars.length ? <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Gaia DR3 source</th><th>Separation</th><th>Brightness</th><th>Eclipse depth needed</th><th>ZTF / Rubin</th></tr></thead><tbody>
      {stars.map(star => <tr key={star.source_id}><td>{star.source_id}</td><td>{star.separation_arcsec.toFixed(1)}″</td><td>{brightness(star)}{star.band === "G − 1" && <small>No RP; G − 1 used</small>}</td><td>{depth(star.required_depth)}</td><td>{star.photometry ? photometry[star.photometry] : "No usable data"}</td></tr>)}
    </tbody></table></div> : <p className={styles.caption}>None within {radius}.</p>}
    {(archive.stars_total ?? 0) > stars.length && <p className={styles.caption}>Closest {stars.length} of {archive.stars_total}; all are in the exported report.</p>}
    <p className={styles.caption}>ZTF: {archive.ztf?.finding ?? archive.ztf?.status ?? "—"} · Rubin: {archive.rubin?.finding ?? archive.rubin?.status ?? "—"}</p>
    <h4>Known variable stars</h4>
    {variables.length ? <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Catalog</th><th>Star</th><th>Type</th><th>Period</th><th>Separation</th><th>Signal period</th></tr></thead><tbody>
      {variables.map(item => <tr key={`${item.catalog}-${item.name}`}><td><a href={item.url} target="_blank" rel="noreferrer">{item.catalog} <ArrowUpRight size={12} /></a></td><td>{item.name}</td><td>{item.type || "—"}</td><td>{item.period_days != null ? `${item.period_days.toFixed(5)} d` : "—"}</td><td>{item.separation_arcsec.toFixed(0)}″</td><td>{ratioLabel(item.period_ratio)}</td></tr>)}
    </tbody></table></div> : <p className={styles.caption}>None listed within {radius}.</p>}
    <h4>LCO frames during predicted transits</h4>
    <p className={styles.caption}>{archive.lco?.finding ?? archive.lco?.status} {archive.lco?.archive && <a href="https://archive.lco.global/" target="_blank" rel="noreferrer">LCO Science Archive <ArrowUpRight size={12} /></a>}</p>
    {!!nights.length && <><div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Night</th><th>Telescope</th><th>Archive object</th><th>Frames in transit</th><th>Baseline</th><th>Predicted mid-transit</th></tr></thead><tbody>
      {nights.map(night => <tr key={`${night.night}-${night.site}-${night.instrument}-${night.filter}-${night.object}`}><td>{night.night}</td><td>{night.site.toUpperCase()} {night.telescope} · {night.instrument}<small>{night.filter}</small></td><td>{night.object}</td><td>{night.in_transit} of {night.frames}</td><td>{night.before ? "Before" : ""}{night.before && night.after ? " and after" : night.after ? "After" : ""}{!night.before && !night.after ? "None" : ""}</td><td>BJD_TDB {night.predicted_mid_bjd_tdb.toFixed(4)}<small>{night.timing_sigma_minutes != null ? `± ${Math.round(night.timing_sigma_minutes)} min` : "Uncertainty unknown"}{!night.timing_reliable && " · timing uncertain"}</small></td></tr>)}
    </tbody></table></div><p className={styles.caption}>To reduce a night with EXOTIC, search New observation → LCO for the archive object and night.</p></>}
  </details>;
}
