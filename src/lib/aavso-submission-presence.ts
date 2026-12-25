import "server-only";
import { aavsoObservations, type AavsoObservation } from "./aavso-observations";
import { recordExists } from "./aavso-archive";

//share observer search across jobs
const searches = new Map<string, { expires: number; done: boolean; records: Promise<AavsoObservation[] | null> }>();
//show last full list while refetching
const lastComplete = new Map<string, { at: number; records: AavsoObservation[] }>();
const STALE_OK = 5 * 60_000;

export async function aavsoSubmissionPresent(observerCode: string, recordId: string): Promise<boolean | null> {
  const key = observerCode.toUpperCase();
  if (!/^[A-Z0-9]{1,10}$/.test(key) || !/^[1-9]\d{0,9}$/.test(recordId)) return null;
  let search = searches.get(key);
  if (!search || search.expires <= Date.now()) {
    for (const [code, entry] of searches) if (entry.expires <= Date.now()) searches.delete(code);
    const records = aavsoObservations(key).then(found => {
      if (lastComplete.size >= 512 && !lastComplete.has(key)) lastComplete.delete(lastComplete.keys().next().value!);
      lastComplete.set(key, { at: Date.now(), records: found });
      return found;
    }).catch(() => null);
    const started: NonNullable<typeof search> = { expires: Date.now() + 30_000, done: false, records };
    void records.then(() => { started.done = true; });
    search = started;
    searches.set(key, search);
  }
  const previous = lastComplete.get(key);
  //missing record waits for new list
  const records = !search.done && previous && Date.now() - previous.at < STALE_OK && previous.records.some(record => record.id === recordId)
    ? previous.records : await search.records;
  //outages never imply deletion
  if (records === null) return null;
  if (records.some(record => record.id === recordId)) return true;
  //keep records still downloadable
  return recordExists(recordId).catch(() => null);
}
