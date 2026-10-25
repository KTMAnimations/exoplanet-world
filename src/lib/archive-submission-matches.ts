import type { ArchiveRun } from "@/lib/microobservatory";
import { matchingAavsoObservations, type AavsoObservation } from "@/lib/aavso-observations";
import { planetIdentities } from "@/lib/planet-identity";
import { archiveDatasetKey } from "@/lib/archive-flags";
import type { ArchiveImportMatch } from "@/lib/observation-history";

export async function archiveSubmissionMatches(run: ArchiveRun, records: AavsoObservation[], history?: Map<string, ArchiveImportMatch[]>) {
  if (run.provider === "lco") {
    // A target/date search cannot distinguish simultaneous cameras or filters.
    // Require this account's original dataset and its confirmed AAVSO receipt.
    const key = archiveDatasetKey(run);
    const receipts = new Set((history?.get(key) ?? []).filter(item => item.datasetKey === key).map(item => item.receiptId).filter(Boolean));
    return { matches: records.filter(record => receipts.has(record.id)), error: null };
  }
  const direct = matchingAavsoObservations(run, records);
  const dates = new Set([run.start?.slice(0, 10), run.end?.slice(0, 10)].filter(Boolean));
  if (!dates.size) dates.add(run.night);
  if (!records.some(record => dates.has(record.observedAt))) return { matches: direct, error: null };
  try {
    const identities = await planetIdentities(run.target);
    return { matches: matchingAavsoObservations(run, records, identities.flatMap(identity => identity.aliases)), error: null };
  } catch {
    return { matches: direct, error: "Could not verify alternate target names against NASA." };
  }
}
