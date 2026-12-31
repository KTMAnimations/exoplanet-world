import { addAutoImport, type AutoImport, type AutoQueueItem } from "./auto-queue.ts";

export type NoirlabCorrections = {
  revision: string;
  deleted: string[];
  retired: string[];
  imports: Pick<AutoImport, "runId" | "name" | "query" | "night" | "frames">[];
};

//remove only obsolete queue entries
export function correctedQueue(queue: AutoQueueItem[], imports: AutoImport[], batch: NoirlabCorrections) {
  const deleted = new Set(batch.deleted);
  const retired = new Set(batch.retired);
  const kept = queue.filter(item => !deleted.has(item.id));
  let picks = imports.filter(item => item.provider !== "noirlab" || !retired.has(item.runId));
  for (const run of batch.imports) {
    if (!picks.some(item => item.provider === "noirlab" && item.runId === run.runId)) {
      const next = addAutoImport(picks, { ...run, provider: "noirlab" });
      if (next === picks) return null;
      picks = next;
    }
  }
  return { queue: kept, imports: picks };
}
