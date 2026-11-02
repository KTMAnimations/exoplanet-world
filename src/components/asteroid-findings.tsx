"use client";
import type { AsteroidFinding } from "@/lib/asteroids";

export function objectLabel(f: AsteroidFinding, index: number) {
  const track = f.result?.track;
  return track?.catalog_status === "catalog_match" && track.catalog_name ? track.catalog_name : `Object ${index + 1}`;
}
export function findingStatus(f: AsteroidFinding) {
  if(f.decision === "unreviewed") return "Undone";
  if(f.state === "pending") return "Saved · awaiting analysis";
  const status=f.result?.track?.catalog_status;
  if(status === "catalog_match") return `Known asteroid · ${f.result?.track?.catalog_name ?? f.result?.track?.catalog_id}`;
  if(status === "ambiguous") return "Motion measured · catalog match uncertain";
  if(status === "unchecked") return "Motion measured · catalog check incomplete";
  if(status === "unmatched") return "Unmatched moving candidate · unconfirmed";
  return "Needs further review";
}
