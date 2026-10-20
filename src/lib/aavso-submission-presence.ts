import "server-only";
import { aavsoObservations, type AavsoObservation } from "./aavso-observations";
import { recordExists } from "./aavso-archive";

// Share a complete observer search across all submitted jobs in one account.
const searches = new Map<string, { expires: number; records: Promise<AavsoObservation[] | null> }>();

export async function aavsoSubmissionPresent(observerCode: string, recordId: string): Promise<boolean | null> {
  const key = observerCode.toUpperCase();
  if (!/^[A-Z0-9]{1,10}$/.test(key) || !/^[1-9]\d{0,9}$/.test(recordId)) return null;
  let search = searches.get(key);
  if (!search || search.expires <= Date.now()) {
    for (const [code, entry] of searches) if (entry.expires <= Date.now()) searches.delete(code);
    search = { expires: Date.now() + 30_000, records: aavsoObservations(key).catch(() => null) };
    searches.set(key, search);
  }
  const records = await search.records;
  // Outages, malformed pages and incomplete pagination never imply deletion.
  if (records === null) return null;
  if (records.some(record => record.id === recordId)) return true;
  // Also preserve records still downloadable (e.g. a changed observer code or
  // an index that has not caught up). Require both checks to agree on absence.
  return recordExists(recordId).catch(() => null);
}
