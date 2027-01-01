"use client";

import Link from "next/link";
import { type AutoPicks } from "@/lib/auto-mode";
import type { AutoImportProvider } from "@/lib/auto-queue";
import { autoOutcome } from "@/lib/auto-outcome";

//what queue holds for that dataset
export function AutoPickNote({ picks, provider, runId, known }: { picks?: AutoPicks; provider: AutoImportProvider; runId: string; known?: { id: string }[] }) {
  const pick = picks?.find(provider, runId), job = picks?.job(provider, runId);
  if (pick?.state === "waiting") return <small className="archive-run__history">Queued to import</small>;
  if (pick) {
    const outcome = autoOutcome(pick);
    if (outcome === "bad") return <small className="archive-run__history">Bad data · {pick.bad}</small>;
    if (outcome === "failed") return <small className="archive-no-darks" role="alert">Failed · {pick.note}</small>;
    return <small className="archive-run__history">Waiting · {pick.note || pick.bad || "Import paused"}</small>;
  }
  return job && !known?.some(item => item.id === job) ? <Link className="archive-run__history" href={`/observations/${job}`}>In your workspace</Link> : null;
}

//row button action in auto mode
export type AutoPickAction = "add" | "remove" | "queued" | "import";
export function autoPickAction(picks: AutoPicks | undefined, provider: AutoImportProvider, runId: string, known?: { id: string }[], submitted = false): AutoPickAction {
  if (!picks) return "import";
  const pick = picks.find(provider, runId);
  if (pick && autoOutcome(pick) !== "failed") return "remove";
  const job = picks.job(provider, runId);
  const ids = [...(known ?? []).map(item => item.id), ...(job ? [job] : [])];
  if (picks.queued(ids)) return "queued";
  return ids.length || submitted ? "import" : "add";
}
//whether add all takes this row
export function autoPickAddable(picks: AutoPicks | undefined, provider: AutoImportProvider,
  run: { id: string; badData?: boolean; import_error?: string | null; timing?: { rank: number } }, known?: { id: string }[], submitted = false) {
  return !run.badData && !run.import_error && (run.timing?.rank ?? 0) < 4 && autoPickAction(picks, provider, run.id, known, submitted) === "add";
}
//queue a page oldest night first
export function oldestFirst<T extends { night?: string | null }>(runs: readonly T[]): T[] {
  return [...runs].sort((left, right) => (left.night ?? "").localeCompare(right.night ?? ""));
}
//datasets shown first and queued per press
export const ARCHIVE_PAGE = 12;
//rows shown in auto mode
export function autoPickShown(shown: number, next: number) {
  return next >= shown ? (Math.floor(next / ARCHIVE_PAGE) + 1) * ARCHIVE_PAGE : shown;
}
//queue next page of addable datasets
export function AutoPickAll({ count, disabled = false, onAdd }: { count: number; disabled?: boolean; onAdd: () => void }) {
  return count ? <button type="button" className="text-button archive-add-all" disabled={disabled} onClick={onAdd}>Add {count.toLocaleString()} to queue</button> : null;
}
//again means dataset already exists
export function autoPickLabel(action: AutoPickAction, picking: boolean, again: boolean, queueing: boolean) {
  if (action === "remove") return "Remove from queue";
  if (action === "queued") return "In the queue";
  if (action === "add") return "Add to queue";
  return picking ? "Import again" : queueing ? "Add to queue" : again ? "Import again" : "Import";
}
