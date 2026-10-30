"use client";
import { useState } from "react";
import type { AsteroidFinding, AsteroidDecision } from "@/lib/asteroids";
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
export function AsteroidFindings({items,onOpen,onRetry,onUndo,onChange}:{items:AsteroidFinding[];onOpen:(f:AsteroidFinding)=>void;onRetry:(f:AsteroidFinding)=>void;onUndo:(f:AsteroidFinding)=>void;onChange?:(f:AsteroidFinding,decision:AsteroidDecision)=>Promise<void>}) {
  const [changing,setChanging]=useState(""),[error,setError]=useState("");
  return <section className={styles.findings} aria-label="My findings">
    {error&&<p role="alert">{error}</p>}
    {!items.length && <p className={styles.savedDecision}>Your flagged objects and analysis results appear here.</p>}
    {items.map(f=><article className={styles.finding} key={`${f.job_id}:${f.id}`}>
      <button className="text-button" onClick={()=>onOpen(f)}>{f.search.date} · {f.search.ra.toFixed(3)}°, {f.search.dec.toFixed(3)}°</button>
      <span>{f.decision === "keep" ? "Yes" : f.decision === "unsure" ? "Unsure" : f.decision === "artifact" ? "No" : "Undone"} · {f.observer_code}</span>
      <p>{findingStatus(f)}{f.result?.track ? ` · ${f.result.track.observations.length} measured positions` : ""}</p>
      {f.result?.track?.catalog_status === "ambiguous" && <KnownMatches finding={f} />}
      {f.result?.reason && <p>{f.result.reason}</p>}
      <button className="secondary-button" onClick={()=>onOpen(f)}>View analysis</button>
      {onChange&&<div className={styles.runTabs} aria-label="Change classification">{([['keep','Yes'],['artifact','No'],['unsure','Unsure']] as const).map(([decision,label])=><button className="text-button" key={decision} disabled={!!changing} aria-pressed={f.decision===decision} onClick={()=>{setChanging(f.id);setError("");void onChange(f,decision).catch(e=>setError(e instanceof Error?e.message:"Could not update classification")).finally(()=>setChanging(""));}}>{label}</button>)}</div>}
      {f.decision !== "unreviewed" && <>
        {f.state !== "ready" && f.decision !== "artifact" && <button className="text-button" onClick={()=>onRetry(f)}>Analyze on this device</button>}
        <button className="text-button" onClick={()=>onUndo(f)}>Undo</button>
      </>}
    </article>)}
  </section>;
}

function KnownMatches({finding}:{finding:AsteroidFinding}) {
 const names=[...new Set(finding.result?.track?.known_object_check?.matches?.filter(m=>m.uncertainty_arcsec<=2&&m.separation_arcsec<=2).map(m=>m.name)??[])];
 return names.length ? <p>Possible known match: {names.slice(0,3).join(", ")}</p> : null;
}
