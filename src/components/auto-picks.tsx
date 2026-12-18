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

/** Whether pressing a row's button adds the dataset to the queue, takes it back out, or imports it the usual way. */
export function autoPickAction(picks: AutoPicks | undefined, provider: AutoImportProvider, runId: string, alreadyImported: boolean): "add" | "remove" | "import" {
  if (!picks) return "import";
  if (picks.find(provider, runId)?.state === "waiting") return "remove";
  // Importing a dataset a second time asks first, so it goes through the usual import and its confirmation.
  return alreadyImported || picks.job(provider, runId) ? "import" : "add";
}
