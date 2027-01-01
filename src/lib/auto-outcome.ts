import { detectorGainReview, limbReview, orbitReview } from "./api-response.ts";

//saved states also drive recovery
export type AutoEntry = {
  state: string;
  note?: string;
  bad?: string;
  reviewReason?: string;
  exhausted?: boolean;
};

//only verified causes allow bulk deletion
const unusable = new Set([
  "Target saturated throughout", "Too few frames", "Frame times unusable",
  "Unusable flat frames", "Unusable bias frames", "Catalog false positive",
  "Transit outside observing window", "Transit between observing blocks",
]);

export const confirmedBadData = (reason?: string | null) => reason && unusable.has(reason) ? reason : null;

//older tabs stored only the message
const personStops = /^(Connect your AAVSO observer code\.|Choose the observation filter\.|Planet not identified\.|Insufficient candidate information: |NASA classifies this object as a false positive|Open this report to refit it\.|Left for you to review\.|Stopped\.|Open on another browser or device\.|The copy in this browser was lost |The saved reference frame is flagged\.|Auto mode stopped to preserve the saved selection\.)/;
const inputStops = /^(Source data expired\. Upload the file again\.|Sign in again, then add it to the queue\.|This .+ sequence changed\. Search again\b|Retained science frames must have matching image dimensions\.|EXOTIC needs at least \d+ retained science frames)/;
const alignmentStops = /(?:The report includes \d+ measurements? from images that failed to align\.|A failed alignment lacks a valid exposure time\.|Could not align the star-selection frame with the earliest retained frame\.)/;
export const needsReview = (note: string) => note === detectorGainReview || note === limbReview || note === orbitReview
  || personStops.test(note) || inputStops.test(note) || alignmentStops.test(note);

//one outcome per observation or import
export function autoOutcome(entry: AutoEntry) {
  if (entry.state === "done" || entry.state === "working") return entry.state;
  if (entry.state !== "failed") return "waiting";
  if (entry.exhausted || entry.reviewReason) return "waiting";
  if (entry.note && entry.bad !== "Catalog false positive" && needsReview(entry.note)) return "waiting";
  if (entry.bad) return confirmedBadData(entry.bad) ? "bad" : "waiting";
  return "failed";
}

export const retryableFailure = (entry: AutoEntry) => autoOutcome(entry) === "failed";

export function autoQueueCounts(items: readonly AutoEntry[], imports: readonly AutoEntry[] = []) {
  const counts = { waiting: 0, working: 0, done: 0, failed: 0, bad: 0 };
  for (const item of items) counts[autoOutcome(item)]++;
  for (const pick of imports) counts[autoOutcome(pick)]++;
  return counts;
}
