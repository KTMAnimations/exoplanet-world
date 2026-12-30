import "server-only";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { romanWorker } from "@/lib/worker";
import { reportSignature } from "@/lib/roman-watch-report";
import type { RomanRunDetail, RomanWatchStatus } from "@/lib/roman-types";

const destination = "https://exoplanet.world/api/roman/watch/status";
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

async function status(owner: string, id: string, product: "image" | "catalog"): Promise<RomanWatchStatus> {
  if (!uuid.test(owner) || !uuid.test(id)) throw new Error("Invalid watch registration.");
  const response = await romanWorker(owner, "/" + id + "?limit=1&filter=signals",
    { method: "GET", signal: AbortSignal.timeout(12_000) });
  if (!response.ok) {
    await response.body?.cancel();
    throw new Error("Watch status unavailable.");
  }
  const run: RomanRunDetail = await response.json();
  if (run.id !== id || run.release_product !== product || run.mode !== "archive" ||
    run.data_kind !== "science" || run.config.program !== 1420 ||
    run.config.product !== product || run.config.band !== "F146") throw new Error("Unknown watch.");
  // No owner, run identifiers, coordinates, free text or individual results.
  return {
    status_only: true, state: run.state, progress: run.progress, watch: run.watch, revision: run.revision,
    last_archive_check: run.last_archive_check, next_check: run.next_check,
    counts: { exposures: run.counts.exposures, searched: run.counts.searched },
    total_results: run.total_results, has_error: !!run.error,
  };
}

export async function publishStatus(root: string) {
  const settings = JSON.parse(await readFile(join(root, "account-settings", "roman-watch.json"), "utf8"));
  if (settings.publishStatus !== true) return;
  const [image, catalog] = await Promise.all([
    status(settings.owner, settings.image, "image"), status(settings.owner, settings.catalog, "catalog"),
  ]);
  const body = JSON.stringify({ sent: Date.now(), image, catalog });
  const signature = reportSignature(body);
  if (!signature) throw new Error("Watch signing unavailable.");
  const reply = await fetch(destination, {
    method: "POST", body, cache: "no-store", redirect: "error", signal: AbortSignal.timeout(8000),
    headers: { "Content-Type": "application/json", "X-Roman-Report": signature },
  });
  await reply.body?.cancel();
  if (reply.status !== 204) throw new Error("Watch report unavailable.");
}

export function startWatchReports() {
  const root = process.env.EXOPLANET_WORLD_DATA_ROOT;
  if (!root) return;
  let failed = false;
  async function send() {
    try {
      await publishStatus(root!);
      failed = false;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return;
      if (!failed) console.error("Roman watch status will retry.");
      failed = true;
    }
    setTimeout(send, 20_000).unref();
  }
  void send();
}
