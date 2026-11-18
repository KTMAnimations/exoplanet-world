import type { ArchiveRun } from "@/lib/microobservatory";
import { matchingAavsoObservations, sameInstrumentObservations, type AavsoObservation } from "@/lib/aavso-observations";
import { planetIdentities } from "@/lib/planet-identity";
import { archiveDatasetKey } from "@/lib/archive-flags";
import type { ArchiveImportMatch } from "@/lib/observation-history";

export async function archiveSubmissionMatches(run: ArchiveRun, records: AavsoObservation[], history?: Map<string, ArchiveImportMatch[]>) {
  const dates = runDates(run);
  if (run.provider === "lco") {
    // A target/date search cannot distinguish simultaneous cameras or filters.
    // Prefer this account's original dataset and its confirmed AAVSO receipt.
    const key = archiveDatasetKey(run);
    const receipts = new Set((history?.get(key) ?? []).filter(item => item.datasetKey === key).map(item => item.receiptId).filter(Boolean));
    const owned = records.filter(record => receipts.has(record.id));
    if (owned.length) return { matches: owned, error: null };
    // An observation can leave the workspace while its AAVSO record remains, for
    // example after deletion or recovery from results alone. Fall back to the
    // record's own equipment profile, which is what Exosite checks.
    if (!records.some(record => dates.has(record.observedAt))) return { matches: [], error: null };
    try {
      const dated = records.filter(record => dates.has(record.observedAt));
      if (matchingAavsoObservations(run, dated).length === dated.length)
        return { matches: await sameInstrumentObservations(run, dated), error: null };
      const identities = await planetIdentities(run.target).catch(() => []);
      return { matches: await sameInstrumentObservations(run, records, identities.flatMap(identity => identity.aliases)), error: null };
    } catch {
      return { matches: [], error: "Could not check the equipment of your earlier AAVSO submissions." };
    }
  }
  const direct = matchingAavsoObservations(run, records);
  if (direct.length === records.filter(record => dates.has(record.observedAt)).length) return { matches: direct, error: null };
  try {
    const identities = await planetIdentities(run.target);
    return { matches: matchingAavsoObservations(run, records, identities.flatMap(identity => identity.aliases)), error: null };
  } catch {
    return { matches: direct, error: "Could not verify alternate target names against NASA." };
  }
}

function runDates(run: ArchiveRun) {
  const dates = new Set([run.start?.slice(0, 10), run.end?.slice(0, 10)].filter(Boolean));
  if (!dates.size) dates.add(run.night);
  return dates;
}
