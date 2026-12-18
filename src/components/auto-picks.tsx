"use client";

import Link from "next/link";
import type { AutoPicks } from "@/lib/auto-mode";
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
/** `again`: the workspace or AAVSO already has this dataset. `queueing`: auto mode is on. */
export function autoPickLabel(action: AutoPickAction, picking: boolean, again: boolean, queueing: boolean) {
  if (action === "remove") return "Remove from queue";
  if (action === "queued") return "In the queue";
  if (action === "add") return "Add to queue";
  return picking ? "Import again" : queueing ? "Add to queue" : again ? "Import again" : "Import";
}
