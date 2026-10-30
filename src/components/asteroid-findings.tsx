"use client";
import type { AsteroidFinding } from "@/lib/asteroids";
import styles from "./asteroids.module.css";

export function findingStatus(f: AsteroidFinding) {
  if(f.decision === "unreviewed") return "Undone";
  if(f.state === "pending") return "Saved · awaiting analysis";
  const status=f.result?.track?.catalog_status;
  if(status === "catalog_match") return `Known asteroid · ${f.result?.track?.catalog_id}`;
  if(status === "ambiguous") return "Motion measured · catalog match uncertain";
  if(status === "unchecked") return "Motion measured · catalog check incomplete";
  if(status === "unmatched") return "Unmatched moving candidate · unconfirmed";
  return "Needs further review";
}
export function AsteroidFindings({items,onOpen,onRetry,onUndo}:{items:AsteroidFinding[];onOpen:(f:AsteroidFinding)=>void;onRetry:(f:AsteroidFinding)=>void;onUndo:(f:AsteroidFinding)=>void}) {
  return <section className={styles.findings} aria-label="My findings">
    {!items.length && <p className={styles.savedDecision}>Your flagged objects and analysis results appear here.</p>}
    {items.map(f=><article className={styles.finding} key={`${f.job_id}:${f.id}`}>
      <button className="text-button" onClick={()=>onOpen(f)}>{f.search.date} · {f.search.ra.toFixed(3)}°, {f.search.dec.toFixed(3)}°</button>
      <span>{f.decision === "keep" ? "Yes" : f.decision === "unsure" ? "Unsure" : "Undone"} · {f.observer_code}</span>
      <p>{findingStatus(f)}{f.result?.track ? ` · ${f.result.track.observations.length} measured positions` : ""}</p>
      {f.result?.track?.catalog_status === "ambiguous" && <KnownMatches finding={f} />}
      {f.result?.reason && <p>{f.result.reason}</p>}
      {f.decision !== "unreviewed" && <>
        {f.state !== "ready" && <button className="text-button" onClick={()=>onRetry(f)}>Analyze on this device</button>}
        <button className="text-button" onClick={()=>onUndo(f)}>Undo</button>
      </>}
    </article>)}
  </section>;
}

function KnownMatches({finding}:{finding:AsteroidFinding}) {
 const names=[...new Set(finding.result?.track?.known_object_check?.matches?.filter(m=>m.uncertainty_arcsec<=2&&m.separation_arcsec<=2).map(m=>m.name)??[])];
 return names.length ? <p>Possible known match: {names.slice(0,3).join(", ")}</p> : null;
}
