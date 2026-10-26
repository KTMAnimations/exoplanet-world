import { ArrowUpRight } from "lucide-react";
import type { ArchiveStar, InvestigationArchive } from "@/lib/investigations";
import styles from "./discovery.module.css";

const photometry = { eclipse: "Dims in transit", cleared: "Cleared", inconclusive: "Inconclusive" } as const;
const ratios: [number, string][] = [[1 / 3, "1/3"], [0.5, "1/2"], [1, "1"], [2, "2"], [3, "3"]];
const ratioLabel = (value: number | null) => value == null ? "—" : `${ratios.find(([ratio]) => Math.abs(ratio - value) < 1e-6)?.[1] ?? "—"}×`;
const depth = (value: number | null | undefined) => value == null ? "—" : value > 1 ? "Too faint" : value >= 0.01 ? `${(value * 100).toFixed(1)}%` : `${Math.round(value * 1e6).toLocaleString()} ppm`;
const brightness = (star: ArchiveStar) => star.rp != null ? `RP ${star.rp.toFixed(2)}` : star.g != null ? `G ${star.g.toFixed(2)}` : "—";

/** Tables behind the nearby-star, variable-star and LCO check rows. */
export function InvestigationArchiveEvidence({ archive }: { archive: InvestigationArchive }) {
  if (!archive.version) return null;
  const stars = archive.stars ?? [], variables = archive.variables ?? [], nights = archive.lco?.nights ?? [];
  return <details className={styles.methods}><summary>Archive evidence</summary>
    <p className={styles.caption}>Within {((archive.radius_arcsec ?? 150) / 60).toFixed(1)}′ · timing: {archive.ephemeris_source}{archive.target?.ruwe != null && ` · RUWE ${archive.target.ruwe.toFixed(2)}`}</p>
    {!!archive.blended?.length && <p className={styles.caption}>Blend: {archive.blended.map(star => `${star.source_id} (${brightness(star)})`).join(", ")}</p>}
    <h4>Possible sources</h4>
    {stars.length ? <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Gaia DR3</th><th>Sep.</th><th>Mag</th><th>Depth needed</th><th>ZTF / Rubin</th></tr></thead><tbody>
      {stars.map(star => <tr key={star.source_id}><td>{star.source_id}</td><td>{star.separation_arcsec.toFixed(1)}″</td><td>{brightness(star)}</td><td>{depth(star.required_depth)}</td><td>{star.photometry ? photometry[star.photometry] : "—"}</td></tr>)}
    </tbody></table></div> : <p className={styles.caption}>None.</p>}
    {(archive.stars_total ?? 0) > stars.length && <p className={styles.caption}>{stars.length} of {archive.stars_total} shown.</p>}
    <p className={styles.caption}>ZTF: {archive.ztf?.finding ?? "—"} · Rubin: {archive.rubin?.finding ?? "—"}</p>
    <h4>Variables</h4>
    {variables.length ? <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Catalog</th><th>Star</th><th>Type</th><th>Period</th><th>Sep.</th><th>× period</th></tr></thead><tbody>
      {variables.map(item => <tr key={`${item.catalog}-${item.name}`}><td><a href={item.url} target="_blank" rel="noreferrer">{item.catalog} <ArrowUpRight size={12} /></a></td><td>{item.name}</td><td>{item.type || "—"}</td><td>{item.period_days != null ? `${item.period_days.toFixed(5)} d` : "—"}</td><td>{item.separation_arcsec.toFixed(0)}″</td><td>{ratioLabel(item.period_ratio)}</td></tr>)}
    </tbody></table></div> : <p className={styles.caption}>None.</p>}
    <h4>LCO frames in transit <a href="https://archive.lco.global/" target="_blank" rel="noreferrer"><ArrowUpRight size={12} /></a></h4>
    {nights.length ? <><div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Night</th><th>Telescope</th><th>Object</th><th>In transit</th><th>Baseline</th><th>Mid-transit (BJD_TDB)</th></tr></thead><tbody>
      {nights.map(night => <tr key={`${night.night}-${night.site}-${night.instrument}-${night.filter}-${night.object}`}><td>{night.night}</td><td>{night.site.toUpperCase()} {night.telescope} · {night.instrument} · {night.filter}</td><td>{night.object}</td><td>{night.in_transit} of {night.frames}</td><td>{[night.before && "before", night.after && "after"].filter(Boolean).join(", ") || "—"}</td><td>{night.predicted_mid_bjd_tdb.toFixed(4)}{night.timing_sigma_minutes != null && ` ± ${Math.round(night.timing_sigma_minutes)} min`}</td></tr>)}
    </tbody></table></div><p className={styles.caption}>Import: New observation → LCO.</p></> : <p className={styles.caption}>None.</p>}
  </details>;
}
