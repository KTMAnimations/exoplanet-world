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

// Only a receipt ID proves these are the same submission. Target/date matches
// can represent separate reductions and must never collapse distinct records.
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
  return [...rows.values()].sort((a, b) => (b.observedAt ?? "").localeCompare(a.observedAt ?? "") || b.id.localeCompare(a.id, undefined, { numeric: true }));
}
