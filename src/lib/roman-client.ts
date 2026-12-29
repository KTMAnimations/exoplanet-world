import { readApiResponse } from "./api-response.ts";
import type { RomanInventory, RomanMode, RomanOrigin, RomanRequest, RomanResultDetail, RomanRun, RomanSearch, RomanSkyGroup, RomanSkyHistory } from "./roman-types.ts";

export const curveColumns = "source_id,time,time_system,band,flux,error,exposure_s,quality";
export const sourceColumns = "source_id,ra_deg,dec_deg";
export const bands = ["F146", "F062", "F087", "F106", "F129", "F158", "F184", "F213"];
export const programs = { 1420: "Galactic bulge", 1054: "Commissioning", 1018: "Large Magellanic Cloud" };
export const filters = {
  signals: "All signals", transit: "Transit search", lensing: "Microlensing search",
  rising: "Rising events", anomaly: "Lens anomalies", counterpart: "Possible counterparts",
  check_field: "Field concerns", inconclusive: "Inconclusive",
  unreviewed: "Unreviewed", follow_up: "Follow-up", uncertain: "Uncertain", rejected: "Rejected",
  all: "All results",
};
export type RomanFilter = keyof typeof filters;
export const pageSize = 50;
export type RomanQuery = { filter: RomanFilter; q: string; offset: number; revision?: number };

export function queryFrom(params: Pick<URLSearchParams, "get">): RomanQuery {
  const value = params.get("filter");
  const offset = Number(params.get("offset"));
  const revision = Number(params.get("revision"));
  return {
    filter: value && Object.hasOwn(filters, value) ? value as RomanFilter : "signals",
    q: (params.get("q") ?? "").trim().slice(0, 128),
    revision: Number.isSafeInteger(revision) && revision > 0 ? revision : undefined,
    offset: Number.isSafeInteger(offset) && offset > 0 && offset % pageSize === 0 ? offset : 0,
  };
}

// Only propagate known search parameters into source links.
export function querySuffix({ filter, q, offset, revision }: RomanQuery): string {
  const params = new URLSearchParams();
  if (revision) params.set("revision", String(revision));
  if (filter !== "signals") params.set("filter", filter);
  if (q) params.set("q", q);
  if (offset) params.set("offset", String(offset));
  return params.size ? `?${params}` : "";
}

export function activeTask(result: Pick<RomanResultDetail, "activity">) {
  const task = result.activity;
  return task?.state === "queued" || task?.state === "running" ? task : undefined;
}

export function runActions({ state, mode, watch, field_refit }: Pick<RomanRun, "mode" | "state" | "watch" | "field_refit">) {
  const actions: ("pause" | "resume" | "cancel" | "refresh" | "stop_watch")[] = [];
  const active = state === "running" || state === "queued" || state === "waiting";
  if (active) actions.push("pause");
  if (state === "paused" || state === "failed" || state === "cancelled") actions.push("resume");
  if (!field_refit && (mode === "archive" || mode === "commissioning") && (state === "complete" || state === "waiting" || state === "failed")) actions.push("refresh");
  if (watch) actions.push("stop_watch");
  if (active || state === "paused") actions.push("cancel");
  return actions;
}

export async function readCSV(entry: FormDataEntryValue | null, kind: "curve" | "sources") {
  const curve = kind === "curve";
  if (!entry || typeof entry === "string" || !entry.size) throw new Error("Choose a non-empty CSV file.");
  if (entry.size > (curve ? 8 * 1024 * 1024 : 256 * 1024)) {
    throw new Error(curve ? "Light curves must fit in 8 MiB." : "The source list must fit in 256 KiB.");
  }
  const bytes = await entry.arrayBuffer();
  try {
    const csv = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    if (!csv.trim() || csv.includes("\0")) throw new Error();
    return csv;
  } catch {
    throw new Error("Use a CSV file saved as UTF-8 text.");
  }
}

function utcDay(value: string): string {
  const date = new Date(value + "T00:00:00Z");
  if (Number.isNaN(date.valueOf()) || date.toISOString().slice(0, 10) !== value) throw new Error("Choose valid UTC dates.");
  return date.toISOString();
}

// Construct a fresh request so hidden options from another mode never leak into a run.
export async function romanRequest(mode: RomanMode, fields: FormData): Promise<RomanRequest> {
  const value = (name: string) => String(fields.get(name) ?? "").trim();
  const name = value("name");
  const request: RomanRequest = name ? { mode, name } : { mode };
  if (mode === "benchmark" || mode === "demo") request.seed = Number(value("seed") || 1420);
  if (mode === "benchmark") {
    request.trials = Number(value("trials") || 12);
    request.include_pixels = fields.has("include_pixels");
    const background = fields.get("light_curve_csv");
    if (background && typeof background !== "string" && background.name) {
      request.light_curve_csv = await readCSV(background, "curve");
    }
    return request;
  }

  request.search = (value("search") || "both") as RomanSearch;
  request.min_snr = Number(value("min_snr") || 7);
  if (request.search !== "lensing") {
    request.min_period_days = Number(value("min_period_days") || 0.5);
    request.max_period_days = Number(value("max_period_days") || 10);
    if (!(request.min_period_days < request.max_period_days)) {
      throw new Error("Set a maximum period longer than the minimum.");
    }
  }
  if (mode === "demo") return request;
  request.catalog_checks = fields.has("catalog_checks");
  request.max_sources = Number(value("max_sources") || (mode === "archive" ? 100 : 1000));
  if (mode === "upload") {
    request.light_curve_csv = await readCSV(fields.get("light_curve_csv"), "curve");
    return request;
  }

  request.product = value("product") === "image" ? "image" : "catalog";
  const ramp = value("ramp_policy");
  if (request.product === "image" && (ramp === "strict" || ramp === "recovered" || ramp === "partial" || ramp === "uniform")) {
    request.ramp_policy = ramp;
  }
  request.max_exposures = Number(value("max_exposures") || (mode === "commissioning" ? 37 : 120));
  if (mode === "commissioning") return request;
  const program = Number(value("program"));
  if (program !== 1054 && program !== 1018 && program !== 1420) throw new Error("Choose a supported Roman program.");
  request.program = program;
  request.detector = value("detector");
  request.band = value("band");
  if (value("window") === "visits") {
    const visits = value("visits").split(/[\s,]+/).filter(Boolean);
    if (!visits.length || !visits.every(id => /^\d{19}$/.test(id))) {
      throw new Error("Use 19-digit visit IDs separated by commas or spaces.");
    }
    request.visits = [...new Set(visits)];
    if (request.visits.length > 100) throw new Error("Use up to 100 visit IDs.");
    const prefix = String(program).padStart(5, "0");
    if (request.visits.some(id => !id.startsWith(prefix))) {
      throw new Error(`Each visit ID for this program must begin with ${prefix}.`);
    }
  } else {
    request.start_utc = utcDay(value("start_utc"));
    request.end_utc = utcDay(value("end_utc"));
    const days = (Date.parse(request.end_utc) - Date.parse(request.start_utc)) / 86_400_000;
    if (days < 1 || days > 14) throw new Error("Select a UTC window of 1 to 14 days. The end date is excluded.");
    if (program === 1420) request.watch = fields.has("watch");
  }
  if (value("ra_deg") || value("dec_deg")) {
    if (!value("ra_deg") || !value("dec_deg")) throw new Error("Provide both right ascension and declination.");
    request.ra_deg = Number(value("ra_deg"));
    request.dec_deg = Number(value("dec_deg"));
    if (!(request.ra_deg >= 0 && request.ra_deg < 360 && Math.abs(request.dec_deg) <= 90)) {
      throw new Error("Use 0° ≤ RA < 360° and −90° ≤ Dec ≤ 90°.");
    }
  }
  const file = fields.get("sources_csv");
  if (file && typeof file !== "string" && file.name) request.sources_csv = await readCSV(file, "sources");
  return request;
}

function checkAccess(response: Response) {
  if (response.status === 403 && response.headers.get("X-Roman-Locked") && typeof window !== "undefined") {
    window.dispatchEvent(new Event("roman-locked"));
  }
}

export async function romanRead<T>(path: string, signal: AbortSignal) {
  const response = await fetch(`/api/roman${path}`, { cache: "no-store", signal });
  checkAccess(response);
  return readApiResponse<T>(response, "Could not load Roman data");
}

export async function romanPost<T>(path: string, payload: unknown) {
  const body = JSON.stringify(payload);
  if (new Blob([body]).size > 10 * 1024 * 1024) throw new Error("The encoded request exceeds 10 MiB. Use a smaller CSV.");
  const response = await fetch(`/api/roman${path}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body,
  });
  checkAccess(response);
  return readApiResponse<T>(response, "Could not update the search");
}

type InventoryUpdate<T> = T | {
  request_id: string;
  message: string;
  status: "running" | "cancelled" | "failed";
};

// Keep slow archive queries off the lifetime of any individual HTTP request.
// Each poll extends the metadata-only query. Stop it if this page goes away.
export function checkInventory(request: RomanRequest, signal: AbortSignal, progress: (message: string) => void) {
  const body = { ...request, background: true };
  delete body.sources_csv;
  delete body.light_curve_csv;
  return inventoryJob<RomanInventory>(body, signal, progress);
}

export function checkSky(origin: RomanOrigin, before: string, signal: AbortSignal, progress: (message: string) => void) {
  return inventoryJob<RomanSkyHistory>({
    background: true, sky_origin: origin, ...(before ? { end_utc: utcDay(before) } : {}),
  }, signal, progress);
}

export function targetSelection(group: RomanSkyGroup, product: "image" | "catalog",
  policy: NonNullable<RomanRequest["ramp_policy"]>, additional: boolean, limit: number) {
  const visits = additional ? group.additional_visits : group.visits;
  const datasets = additional ? group.additional_datasets : group.datasets;
  const { program, detector, band } = group;
  if (program !== 1054 && program !== 1420 && program !== 1018) throw new Error("Use the local tools for this program.");
  if (visits.length < 1 || visits.length > 100) throw new Error("Select between 1 and 100 visits.");
  if (datasets.length < 1 || datasets.length > 200) throw new Error("Select between 1 and 200 detector records.");
  if (!Number.isInteger(limit) || limit < 1 || limit > (product === "catalog" ? 2000 : 200)) {
    throw new Error("Check the exposure limit.");
  }
  return {
    program, detector, band, product, visits, datasets, max_exposures: limit,
    ...(product === "image" ? { ramp_policy: policy } : {}),
  } satisfies Omit<RomanRequest, "mode">;
}

async function inventoryJob<T extends RomanInventory | RomanSkyHistory>(body: object, signal: AbortSignal, progress: (message: string) => void) {
  signal.throwIfAborted();
  let update = await romanPost<InventoryUpdate<T>>("/inventory", body);
  while ("status" in update) {
    const { status, request_id, message } = update;
    if (status !== "running") throw new Error(message);
    progress(message);
    if (!signal.aborted) await new Promise<void>(resolve => {
      const finish = () => {
        clearTimeout(timer);
        signal.removeEventListener("abort", finish);
        resolve();
      };
      const timer = setTimeout(finish, 2000);
      signal.addEventListener("abort", finish, { once: true });
    });
    if (signal.aborted) {
      await romanPost("/inventory", { request_id, cancel: true }).catch(() => {});
      signal.throwIfAborted();
    }
    update = await romanPost<InventoryUpdate<T>>("/inventory", { request_id });
  }
  signal.throwIfAborted();
  return update;
}
