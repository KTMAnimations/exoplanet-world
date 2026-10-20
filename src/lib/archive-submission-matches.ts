import type { ArchiveRun } from "@/lib/microobservatory";
import { matchingAavsoObservations, type AavsoObservation } from "@/lib/aavso-observations";
import { planetIdentities } from "@/lib/planet-identity";

export async function archiveSubmissionMatches(run: ArchiveRun, records: AavsoObservation[]) {
  const direct = matchingAavsoObservations(run, records);
  const dates = new Set([run.start?.slice(0, 10), run.end?.slice(0, 10)].filter(Boolean));
  if (!dates.size) dates.add(run.night);
  if (!records.some(record => dates.has(record.observedAt))) return { matches: direct, error: null };
  try {
    const identities = await planetIdentities(run.target);
    return { matches: matchingAavsoObservations(run, records, identities.flatMap(identity => identity.aliases)), error: null };
  } catch {
    return { matches: direct, error: "Could not verify alternate target names against NASA. Import anyway?" };
  }
}
