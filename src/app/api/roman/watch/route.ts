import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { romanAccessExpires } from "@/lib/roman-access";
import { currentReport } from "@/lib/roman-watch-report";
import { romanWatchRegistration, romanWorker } from "@/lib/worker";
import type { RomanRun, RomanRunDetail, RomanWatchPreview } from "@/lib/roman-types";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const headers = {
  "Cache-Control": "private, no-store",
  "X-Content-Type-Options": "nosniff",
  "Cross-Origin-Resource-Policy": "same-origin",
  "X-Robots-Tag": "noindex, nofollow",
};

function failure(status: number, error: string) {
  return Response.json({ error }, { status, headers });
}

type Registration = { owner: string; image: string; catalog: string };

async function registration(root: string, signal: AbortSignal): Promise<Registration | null> {
  try {
    return JSON.parse(await readFile(join(root, "account-settings", "roman-watch.json"), "utf8"));
  } catch (error) {
    // After a web host change the worker can still identify its own service runs.
    // Never override a malformed or unreadable operator configuration.
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    const reply = await romanWatchRegistration(signal);
    if (!reply.ok) {
      await reply.body?.cancel();
      if (reply.status === 404) return null;
      throw error;
    }
    return reply.json();
  }
}

function brief({ state, progress, revision }: Pick<RomanRun, "state" | "progress" | "revision">) {
  return { state, progress, revision };
}

async function summary(settings: Registration, signal: AbortSignal) {
  const reply = await romanWorker(settings.owner, "", { method: "GET", signal });
  if (!reply.ok) {
    await reply.body?.cancel();
    return failure(502, "Watch status unavailable.");
  }
  const { runs }: { runs: RomanRun[] } = await reply.json();
  function status(kind: "image" | "catalog") {
    const run = runs.find(r => r.id === settings[kind] && r.release_product === kind &&
      r.mode === "archive" && r.data_kind === "science");
    if (run) return brief(run);
  }
  const image = status("image"), catalog = status("catalog");
  if (!image || !catalog) return failure(404, "Unknown watch.");
  return Response.json({ image, catalog }, { headers });
}

// The dashboard only needs the first two signals in the worker's review order.
// Keep the full roster, coverage diagnostics and run settings off the polling path.
function preview(run: RomanRunDetail): RomanWatchPreview {
  const { state, progress, watch, revision, last_archive_check, next_check, counts, total_results } = run;
  return {
    state, progress, watch, revision, last_archive_check, next_check, total_results,
    counts: { exposures: counts.exposures, searched: counts.searched },
    has_error: !!run.error, warnings: run.warnings.length,
    results: run.results.slice(0, 2).map(({ id, source_id, kind, disposition, snr, period_days, duration_hours, event_count }) =>
      ({ id, source_id, kind, disposition, snr, period_days, duration_hours, event_count })),
  };
}

// This read-only view has its own service workspace. No lookup by personal
// account, arbitrary run ID or caller-provided worker path is allowed.
export async function GET(request: Request) {
  if (!await romanAccessExpires()) {
    const response = failure(403, "Enter the workspace password.");
    response.headers.set("X-Roman-Locked", "1");
    return response;
  }
  const params = new URL(request.url).searchParams;
  if (params.has("summary") && (params.size !== 1 || params.get("summary") !== "1")) {
    return failure(400, "Invalid summary.");
  }
  const product = params.get("product");
  const compact = params.has("preview");
  if (compact && (params.size !== 2 || params.get("preview") !== "1" || !product)) {
    return failure(400, "Invalid preview.");
  }
  const result = params.get("result");
  const file = params.get("file");
  const offset = params.get("offset") ?? "0";
  const revision = params.get("revision");
  if ((product !== null && product !== "image" && product !== "catalog") ||
    (product === null && !params.has("summary")) ||
    (result !== null && !/^[0-9a-f]{24}$/.test(result)) ||
    (file !== null && file !== "plot" && file !== "zip") ||
    (file === "plot" && !result) || (result && !file) ||
    !/^\d{1,6}$/.test(offset) || (revision !== null && !/^[1-9]\d{0,7}$/.test(revision))) {
    return failure(400, "Invalid product or result.");
  }
  try {
    const root = process.env.EXOPLANET_WORLD_DATA_ROOT;
    if (!root) return failure(503, "Watch unavailable.");
    const settings = await registration(root, request.signal);
    if (!settings) {
      const report = currentReport();
      if (!report) return failure(503, "Waiting for current watch status.");
      if (file || result || revision || offset !== "0") return failure(404, "Evidence unavailable.");
      return Response.json(product === null
        ? { image: brief(report.image), catalog: brief(report.catalog) }
        : report[product], { headers });
    }
    if (!uuid.test(settings.owner)) return failure(503, "Watch unavailable.");
    if (product === null) {
      if (!uuid.test(settings.image) || !uuid.test(settings.catalog)) return failure(503, "Watch unavailable.");
      return await summary(settings, request.signal);
    }
    const run = settings[product];
    if (!uuid.test(run)) return failure(503, "Watch unavailable.");
    const get = (path: string) => romanWorker(settings.owner, "/" + run + path,
      { method: "GET", signal: request.signal });
    const query = new URLSearchParams({ limit: file ? "1" : compact ? "2" : "25", offset, filter: "signals" });
    if (revision) query.set("revision", revision);
    const detail = await get("?" + query);
    if (!detail.ok) {
      await detail.body?.cancel();
      return failure(detail.status === 404 ? 404 : 502, "Watch results unavailable.");
    }
    const data: RomanRunDetail = await detail.json();
    if (data.id !== run || data.release_product !== product || data.mode !== "archive" ||
      data.data_kind !== "science" || data.config.program !== 1420 ||
      data.config.product !== product || data.config.band !== "F146") return failure(404, "Unknown watch.");
    if (!file) return Response.json(compact ? preview(data) : data, { headers });
    const suffix = result ? "/results/" + result + (file === "plot" ? "/plot/overview" : "/export")
      : "/export?revision=" + data.revision;
    const reply = await get(suffix);
    const mime = file === "plot" ? "image/png" : "application/zip";
    if (!reply.ok || reply.headers.get("content-type")?.split(";")[0] !== mime) {
      await reply.body?.cancel();
      return failure(404, "Evidence unavailable.");
    }
    const download: Record<string, string> = file === "zip" ? { "Content-Disposition":
      'attachment; filename="roman-1420-' + product + '-' + (result || data.revision) + '.zip"' } : {};
    return new Response(reply.body, { headers: { ...headers, "Content-Type": mime, ...download } });
  } catch {
    return failure(503, "Watch unavailable. Try again shortly.");
  }
}
