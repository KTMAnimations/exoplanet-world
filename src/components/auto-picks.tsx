"use client";

import Link from "next/link";
import { useAutoMode, type AutoPicks } from "@/lib/auto-mode";
import type { AutoImportProvider } from "@/lib/auto-queue";

/** In an archive list row: what the queue holds for that dataset. `known` are the observations the row already links to. */
export function AutoPickNote({ picks, provider, runId, known }: { picks?: AutoPicks; provider: AutoImportProvider; runId: string; known?: { id: string }[] }) {
  const pick = picks?.find(provider, runId), job = picks?.job(provider, runId);
  if (pick?.state === "waiting") return <small className="archive-run__history">Queued to import</small>;
  if (pick?.state === "failed") return <small className="archive-no-darks" role="alert">Not imported: {pick.note}</small>;
  return job && !known?.some(item => item.id === job) ? <Link className="archive-run__history" href={`/observations/${job}`}>In your workspace</Link> : null;
}

/** What a row's button does in auto mode, and its label.
 *  add: put the dataset in the queue. remove: take it back out before it is imported.
 *  queued: its observation is already waiting to run or running, so there is nothing to add.
 *  import: the usual import, which asks before importing a dataset the workspace already has. */
export type AutoPickAction = "add" | "remove" | "queued" | "import";
export function autoPickAction(picks: AutoPicks | undefined, provider: AutoImportProvider, runId: string, known?: { id: string }[], submitted = false): AutoPickAction {
  if (!picks) return "import";
  if (picks.find(provider, runId)?.state === "waiting") return "remove";
  const job = picks.job(provider, runId);
  const ids = [...(known ?? []).map(item => item.id), ...(job ? [job] : [])];
  if (picks.queued(ids)) return "queued";
  return ids.length || submitted ? "import" : "add";
}
/** Whether "add all" takes this row: the queue can add it, it can be imported, and the list does not already
 *  say its frames hold no usable transit (rank 4 and up: none predicted, too short, a stellar eclipse, too few frames). */
export function autoPickAddable(picks: AutoPicks | undefined, provider: AutoImportProvider,
  run: { id: string; badData?: boolean; import_error?: string | null; timing?: { rank: number } }, known?: { id: string }[], submitted = false) {
  return !run.badData && !run.import_error && (run.timing?.rank ?? 0) < 4 && autoPickAction(picks, provider, run.id, known, submitted) === "add";
}
/** How many datasets a list shows at first, and the most "add all" queues in one press. */
export const ARCHIVE_PAGE = 12;
/** In auto mode, how many rows a list shows: `shown`, or enough to reach the next dataset "add all" takes,
 *  so a screen whose rows are all queued gives way to the next page without a press. `next` is that
 *  dataset's place in the list, -1 when none is left. */
export function autoPickShown(shown: number, next: number) {
  return next >= shown ? (Math.floor(next / ARCHIVE_PAGE) + 1) * ARCHIVE_PAGE : shown;
}
/** Above a list, with auto mode on or off: queues the next `ARCHIVE_PAGE` datasets that `autoPickAddable` takes, in
 *  list order. Only auto mode runs the queue, so a press with it off switches it on. */
export function AutoPickAll({ count, disabled = false, onAdd }: { count: number; disabled?: boolean; onAdd: () => void }) {
  const { enabled, setEnabled } = useAutoMode();
  return count ? <button type="button" className="text-button archive-add-all" disabled={disabled} onClick={() => { onAdd(); if (!enabled) setEnabled(true); }}>Add {count.toLocaleString()} to queue</button> : null;
}
/** `again`: the workspace or AAVSO already has this dataset. `queueing`: auto mode is on. */
export function autoPickLabel(action: AutoPickAction, picking: boolean, again: boolean, queueing: boolean) {
  if (action === "remove") return "Remove from queue";
  if (action === "queued") return "In the queue";
  if (action === "add") return "Add to queue";
  return picking ? "Import again" : queueing ? "Add to queue" : again ? "Import again" : "Import";
}
