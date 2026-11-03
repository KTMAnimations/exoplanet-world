import { discoveryGroup, type DiscoverySurvey, type SurveyEntry, type SurveySignal } from "./discovery.ts";
import { newDiscoveryDip, type HuntDip } from "./hunt.ts";

export type DipPage = { items: HuntDip[]; has_more: boolean; total: number; catalog_unavailable?: string[]; catalog_pending?: number };
export type ReviewItem = { kind: "survey"; entry: SurveyEntry; signal: SurveySignal; investigation?: string; key: string }
  | { kind: "dip"; dip: HuntDip; key: string };

/** Interleave search methods so one busy search never buries the other queues. */
export function discoveryInbox(survey: DiscoverySurvey | null, systems: DipPage | null, binaries: DipPage | null): ReviewItem[] {
  const queues: ReviewItem[][] = [
    survey?.entries.flatMap(entry => entry.signals
      .filter(signal => discoveryGroup(signal) === "shortlist" && signal.status !== "known"
        && (!signal.catalog_class || signal.catalog_class === "unmatched")
        && (!signal.review?.disposition || signal.review.disposition === "unreviewed"))
      .map(signal => ({ kind: "survey" as const, entry, signal, key: `${entry.job_id}:${signal.rank}` }))) ?? [],
    ...[systems, binaries].map(page => page?.items.filter(dip => !dip.decision && newDiscoveryDip(dip)).map(dip => ({ kind: "dip" as const, dip, key: dip.id })) ?? []),
  ];
  const items: ReviewItem[] = [];
  const seen = new Set<string>();
  for (let index = 0; queues.some(queue => index < queue.length); index++) {
    for (const queue of queues) {
      const item = queue[index];
      if (item && !seen.has(item.key)) { seen.add(item.key); items.push(item); }
    }
  }
  return items;
}
