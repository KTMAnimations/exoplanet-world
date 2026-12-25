import type { AavsoObservation } from "./aavso-observations";
import type { JobRecord } from "./jobs";
import { aavsoRecordId } from "./gallery.ts";

export type SubmittedObservation = {
  id: string;
  target: string;
  observedAt?: string;
  receiptUrl?: string;
  job?: JobRecord;
};

//only receipt id proves same submission
export function submittedObservations(jobs: JobRecord[], history: AavsoObservation[]): SubmittedObservation[] {
  const rows = new Map<string, SubmittedObservation>();
  for (const record of history) rows.set(record.id, { id: record.id, target: record.target, observedAt: record.observedAt, receiptUrl: record.url });
  const saved = jobs.filter(job => job.submission?.state === "submitted")
    .sort((a, b) => b.createdAt.localeCompare(a.createdAt) || b.id.localeCompare(a.id));
  for (const job of saved) {
    const id = aavsoRecordId(job.submission?.receiptUrl) ?? `job:${job.id}`;
    const existing = rows.get(id);
    if (existing?.job) continue;
    rows.set(id, { id, target: existing?.target ?? job.target ?? job.sourceName,
      observedAt: existing?.observedAt ?? job.observedAt ?? undefined,
      receiptUrl: existing?.receiptUrl ?? job.submission?.receiptUrl, job });
  }
  //newest first, unnumbered records are newest
  const order = (row: SubmittedObservation) => /^\d+$/.test(row.id) ? Number(row.id) : Infinity;
  return [...rows.values()].sort((a, b) => order(b) - order(a) || (b.job?.createdAt ?? "").localeCompare(a.job?.createdAt ?? "") || b.id.localeCompare(a.id));
}
