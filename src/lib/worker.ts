import type { Artifact, JobState } from "@/lib/jobs";
import type { ObservationReview, ReductionSelection } from "@/lib/reduction-selection";
import type { ReviewSessionSource } from "@/lib/observation-review-draft";
import type { ObservationInputs } from "@/lib/observation-inputs";
import { readApiPayload, apiErrorMessage } from "@/lib/api-response";

type WorkerQuality = {
  residual_scatter_percent: number | null;
  comparison_star: string | null;
  transit_depth_percent: number | null;
  transit_depth_uncertainty_percent: number | null;
  radius_ratio: number | null;
  radius_ratio_uncertainty: number | null;
};

export type WorkerStatus = {
  job_id: string;
  state: JobState;
  progress: number;
  message: string;
  target?: string | null;
  telescope?: string | null;
  observed_at?: string | null;
  frame_count?: number | null;
  artifacts?: Artifact[];
  quality?: WorkerQuality | null;
  error?: string | null;
  log_tail?: string;
};

function workerUrl() {
  return (process.env.EXOPLANET_WORLD_WORKER_URL ?? "http://127.0.0.1:8001").replace(/\/$/, "");
}

function headers() {
  const token = process.env.EXOPLANET_WORLD_WORKER_TOKEN;
  return {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
}

async function workerFetch(path: string, init: RequestInit, attempts = !init.method || init.method === "GET" ? 2 : 1, timeoutMs = 15_000) {
  let lastError: unknown;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    try {
      const response = await fetch(`${workerUrl()}${path}`, {
        ...init,
        signal: init.signal ? AbortSignal.any([init.signal, AbortSignal.timeout(timeoutMs)]) : AbortSignal.timeout(timeoutMs),
      });
      //archive refused before job creation
      if (attempt === 0 && path === "/jobs" && init.method === "POST" && response.status === 503
          && ["lookup", "capacity"].includes(response.headers.get("x-archive-retry") ?? "")) {
        //reuse unstarted import cleanup and backoff
        return new Response(response.body, { status: 409, headers: response.headers });
      }
      if (response.status < 500 || attempt === attempts - 1) return response;
      await response.body?.cancel();
    } catch (error) {
      lastError = error;
      if (init.signal?.aborted || attempt === attempts - 1) throw error;
    }
    await new Promise((resolve) => setTimeout(resolve, 350 * (attempt + 1)));
  }
  throw lastError instanceof Error ? lastError : new Error("EXOTIC worker did not respond.");
}

async function workerPayload<T = Record<string, unknown> & { detail?: string }>(response: Response, context: string): Promise<T> {
  if (response.status === 401 || response.status === 403) {
    await response.body?.cancel();
    throw new Response("Processing service unavailable. Try again later.", { status: 502 });
  }
  try { return await readApiPayload<T>(response, context); }
  catch (error) {
    //invalid success reply is gateway failure
    throw new Response(apiErrorMessage(error, context), { status: response.ok || response.status >= 500 ? 502 : response.status });
  }
}

export async function releaseSubmittedInputs(jobId: string, receiptUrl: string) {
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/submitted-inputs`, {
    method: "POST", headers: headers(), cache: "no-store",
    body: JSON.stringify({ receipt_url: receiptUrl }),
  });
  //browser runs have no server inputs
  if (response.status === 404) return;
  if (!response.ok) throw new Error(`Submitted-input cleanup returned ${response.status}.`);
}

export async function observationInputs(jobId: string, action?: "touch" | "offload" | "reclaim", workspace?: unknown): Promise<ObservationInputs> {
  const endpoint = action === "reclaim" ? "offload" : action;
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/inputs${endpoint ? "/" + endpoint : ""}`, {
    ...(endpoint === "offload" ? { body: JSON.stringify(action === "reclaim" ? { reclaim: true } : { workspace }) } : {}),
    method: action ? "POST" : "GET", headers: headers(), cache: "no-store",
  });
  const result = await workerPayload<ObservationInputs & { detail?: string }>(response, "Could not check observation inputs");
  if (!response.ok) throw new Response(result.detail ?? "Could not check observation inputs.", { status: response.status });
  return result;
}

//asking account, downloads run one by one
export async function restoreObservationInputs(jobId: string, observerCode: string | null, account: string): Promise<WorkerStatus> {
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/inputs/restore`, {
    method: "POST", headers: headers(), body: JSON.stringify({ observer_code: observerCode, account }), cache: "no-store",
  });
  const result = await workerPayload<WorkerStatus & { detail?: string }>(response, "Could not restore observation inputs");
  if (!response.ok) throw new Response(result.detail ?? "Could not restore observation inputs.", { status: response.status });
  return result;
}

export async function expiredInputUploads(): Promise<{ job_id: string; expired_at: number }[]> {
  const response = await workerFetch("/storage/expired-inputs", { headers: headers(), cache: "no-store" });
  if (!response.ok) throw new Error("Could not check expired inputs.");
  return (await workerPayload<{ items: { job_id: string; expired_at: number }[] }>(response, "Could not check expired inputs")).items;
}

export async function observationInputStatuses(jobIds: string[]): Promise<Record<string, ObservationInputs>> {
  if (!jobIds.length) return {};
  if (jobIds.length > 100) {
    const statuses: Record<string, ObservationInputs> = {};
    for (let i = 0; i < jobIds.length; i += 100)
      Object.assign(statuses, await observationInputStatuses(jobIds.slice(i, i + 100)));
    return statuses;
  }
  const response = await workerFetch("/storage/input-status", {
    method: "POST", headers: headers(), cache: "no-store", body: JSON.stringify(jobIds),
  }, 2); //read only despite post, retry restarts
  if (!response.ok) throw new Error("Could not check observation expiry.");
  return (await workerPayload<{ items: Record<string, ObservationInputs> }>(response, "Could not check observation expiry")).items;
}

//source bytes held on server now
export async function sourceUsage(jobIds: string[]): Promise<number> {
  if (!jobIds.length) return 0;
  const response = await workerFetch("/storage/input-usage", {
    method: "POST", headers: headers(), cache: "no-store", body: JSON.stringify(jobIds),
  }, 2); //read only despite post
  if (!response.ok) throw new Error("Could not check source storage.");
  const { bytes } = await workerPayload<{ bytes: number }>(response, "Could not check source storage");
  if (typeof bytes !== "number" || !Number.isFinite(bytes)) throw new Error("Could not check source storage.");
  return bytes;
}

export async function getWorkerBrowserSource(jobId: string, options?: { disk?: boolean; frame?: number; source?: string; metadata?: boolean; prepare?: boolean; signal?: AbortSignal }) {
  const params = new URLSearchParams();
  if (options?.disk) params.set("disk", "true");
  if (options?.metadata) params.set("metadata_only", "true");
  if (options?.prepare) params.set("prepare_only", "true");
  if (options?.frame !== undefined) { params.set("frame", String(options.frame)); params.set("source_sha256", options.source ?? ""); }
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/browser-source${params.size ? `?${params}` : ""}`,
    { headers: headers(), cache: "no-store", signal: options?.signal }, 1, 120_000);
  if (!response.ok) {
    const body = await workerPayload(response, "Original observation unavailable");
    throw new Response(typeof body.detail === "string" ? body.detail : "Original observation is unavailable.", { status: response.status < 500 ? response.status : 502 });
  }
  return response;
}

export async function getWorkerBrowserPrefetch(jobId: string, params: URLSearchParams, signal: AbortSignal) {
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/browser-prefetch?${params}`,
    { headers: headers(), cache: "no-store", signal }, 1, params.has("token") ? 1_260_000 : 120_000);
  if (!response.ok) {
    const body = await workerPayload(response, "Could not copy archive inputs");
    throw new Response(typeof body.detail === "string" ? body.detail : "Archive inputs unavailable.", {status:response.status < 500 ? response.status : 502});
  }
  return response;
}

//single frame help, never starts reduction
export async function browserPlateSolve(jobId: string, context: Record<string, unknown>, method: string, image?: Uint8Array) {
  const response = await workerFetch(`/browser/jobs/${encodeURIComponent(jobId)}/solve?${new URLSearchParams({ context: JSON.stringify(context) })}`, {
    method, headers: { ...headers(), "Content-Type": "application/fits" }, cache: "no-store",
    ...(image ? { body: new Blob([image as Uint8Array<ArrayBuffer>], { type: "application/fits" }) } : {}),
  }, 1, 90_000);
  const payload = await workerPayload(response, "Could not load the worker response");
  if (!response.ok) throw new Response(typeof payload.detail === "string" ? payload.detail : "Could not plate solve this reference frame.", { status: response.status < 500 ? response.status : 502 });
  return payload;
}

export async function createWorkerJob(input: {
  jobId: string;
  archivePath: string;
  observerCode: string | null;
  //asking account, downloads run one by one
  account: string;
  inspectOnly?: boolean;
  microObservatoryRun?: string;
  lcoRun?: string;
  liverpoolRun?: string;
  liverpoolQuery?: import("@/lib/liverpool").LiverpoolQuery;
  lcoQuery?: import("@/lib/lco").LcoQuery;
  archiveProvider?: import("@/lib/raw-archives").RawArchiveProvider;
  archiveRun?: string;
  archiveQuery?: import("@/lib/raw-archives").RawArchiveQuery;
}) {
  const archive = Boolean(input.microObservatoryRun || input.lcoRun || input.liverpoolRun || input.archiveRun);
  const response = await workerFetch("/jobs", {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({
      job_id: input.jobId,
      archive_path: input.archivePath,
      observer_code: input.observerCode ?? "",
      account: input.account,
      inspect_only: input.inspectOnly ?? false,
      ...(input.microObservatoryRun ? { microobservatory_run: input.microObservatoryRun } : {}),
      ...(input.liverpoolRun ? { liverpool_run: input.liverpoolRun, liverpool_query: input.liverpoolQuery } : {}),
      ...(input.lcoRun ? { lco_run: input.lcoRun, lco_query: input.lcoQuery } : {}),
      ...(input.archiveRun ? { archive_provider: input.archiveProvider, archive_run: input.archiveRun, archive_query: input.archiveQuery } : {}),
    }),
    cache: "no-store",
  }, 3, (input.lcoRun || input.liverpoolRun || input.archiveRun) ? 90_000 : 15_000);
  const payload = (await workerPayload(response, "Could not read the worker response")) as WorkerStatus | { detail?: string } | null;
  if (!response.ok) {
    const detail = payload && "detail" in payload ? payload.detail : null;
    //retries reuse the existing archive manifest
    if (input.inspectOnly && response.status === 409 && detail === "Waiting for your other download to finish.") {
      throw new Response(detail, { status: 409 });
    }
    if (archive) throw new Response(detail || "Could not start the archive import.", { status: response.status < 500 ? response.status : 502 });
    throw new Error(detail || `EXOTIC worker returned ${response.status}.`);
  }
  return payload as WorkerStatus;
}

export async function browseMicroObservatory() {
  const response = await workerFetch("/microobservatory", { headers: headers(), cache: "no-store" }, 1, 40_000);
  const payload = await workerPayload(response, "Could not load the worker response");
  if (!response.ok) throw new Response(payload.detail ?? "Could not load the archive.", { status: 502 });
  return payload as import("@/lib/microobservatory").ArchiveListing;
}

//public catalog data only for finder chart
export async function finderChartImage(planetName: string, orientation: string | null = null, field: string | null = null): Promise<Uint8Array<ArrayBuffer>> {
  const params = new URLSearchParams({ planet_name: planetName });
  if (orientation !== null) params.set("orientation", orientation);
  if (field !== null) params.set("field", field);
  const response = await workerFetch(`/finder-chart?${params}`, { headers: headers(), cache: "no-store" }, 1, 90_000);
  if (response.ok && response.headers.get("content-type")?.startsWith("image/png")) return new Uint8Array(await response.arrayBuffer());
  if (response.ok) { await response.body?.cancel(); throw new Response("Finder chart unavailable. Try again.", { status: 502 }); }
  const payload = await workerPayload(response, "Finder chart unavailable. Try again.");
  throw new Response(payload.detail ?? "Finder chart unavailable. Try again.", { status: response.status === 422 ? 422 : 502 });
}

//saved ps table used while nasa offline
export async function savedNasaCatalog(): Promise<Response> {
  const response = await workerFetch("/nasa-ps", { headers: headers(), cache: "no-store" }, 1, 60_000);
  const retrieved = response.headers.get("x-exoplanet-world-retrieved-at"), checksum = response.headers.get("x-exoplanet-world-sha256");
  if (response.ok && retrieved && checksum) return response;
  await response.body?.cancel();
  throw new Response("No saved NASA catalog is available.", { status: response.status === 404 ? 404 : 502 });
}

export async function browseLco(search: import("@/lib/lco").LcoQuery, cached = false, refresh = false) {
  const response = await workerFetch(`/lco?${new URLSearchParams({...search,...(cached ? {cached:"true"} : {}),...(refresh ? {refresh:"true"} : {})})}`, { headers: headers(), cache: "no-store" }, 1, 90_000);
  const payload = await workerPayload(response, "Could not load the worker response");
  if (!response.ok) throw new Response(payload.detail ?? "Could not search LCO.", { status: response.status < 500 ? response.status : 502 });
  return payload as import("@/lib/microobservatory").ArchiveListing;
}

export async function browseRecentLco(refresh = false, filters: Record<string, string> = {}) {
  const params = new URLSearchParams({ ...filters, ...(refresh ? { refresh: "true" } : {}) });
  const response = await workerFetch(`/lco/recent?${params}`, { headers: headers(), cache: "no-store" }, 1, 15_000);
  const payload = await workerPayload(response, "Could not load the worker response");
  if (!response.ok) throw new Response(payload.detail ?? "Could not load recent LCO hosts.", { status: response.status < 500 ? response.status : 502 });
  return payload as import("@/lib/lco").LcoRecentListing;
}

export async function startWorkerJob(jobId: string, observerCode: string, selection: ReductionSelection) {
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/run`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ observer_code: observerCode, selection }),
    cache: "no-store",
  }, 1);
  const payload = (await workerPayload(response, "Could not read the worker response")) as WorkerStatus | { detail?: unknown } | null;
  if (!response.ok) {
    const detail = payload && "detail" in payload ? payload.detail : null;
    const message = typeof detail === "string" ? detail : Array.isArray(detail)
      ? detail.map((item: { msg?: string }) => item.msg ?? "Invalid reduction selection").join(" ")
      : `EXOTIC worker returned ${response.status}.`;
    throw new Response(message, { status: response.status < 500 ? response.status : 502 });
  }
  return payload as WorkerStatus;
}

export function getWorkerReview(jobId: string, prepare?: boolean): Promise<ObservationReview>;
export function getWorkerReview(jobId: string, prepare: boolean | "handoff"): Promise<ReviewSessionSource>;
export async function getWorkerReview(jobId: string, prepare: boolean | "handoff" = true): Promise<ReviewSessionSource> {
  const query = prepare === "handoff" ? "?prepare=false&handoff=true" : prepare ? "" : "?prepare=false";
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/review${query}`, { headers: headers(), cache: "no-store" }, 1, 90_000);
  if (!response.ok) {
    const payload = await workerPayload(response, "Could not read the worker response") as { detail?: string } | null;
    throw new Response(payload?.detail ?? "Could not load observation images.", { status: response.status });
  }
  return workerPayload<ReviewSessionSource>(response, "Could not load observation images");
}

//one original frame at 512 px
export async function getWorkerImportPreview(jobId: string, frame: number) {
  return workerFetch(`/jobs/${encodeURIComponent(jobId)}/import-preview?frame=${frame}`, { headers: headers(), cache: "no-store" }, 1, 30_000);
}

export async function getWorkerFrame(jobId: string, index: number, view: "uploaded" | "calibrated" = "uploaded", resolution: "full" | "preview" = "full", encoding: "float64" | "lossless" = "float64") {
  return workerFetch(`/jobs/${encodeURIComponent(jobId)}/frames/${index}?view=${view}&resolution=${resolution}&pixel_encoding=${encoding}`, { headers: headers(), cache: "no-store" }, 1, 90_000);
}

export async function workerFramePreparation(jobId: string, revision: string, retry = false) {
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/review/preparation?${new URLSearchParams({ revision })}`, {
    method: retry ? "POST" : "GET", headers: headers(), cache: "no-store",
  });
  const payload = await workerPayload(response, "Could not load the worker response");
  if (!response.ok) throw new Response(payload?.detail ?? "Could not prepare frames.", { status: response.status });
  return payload;
}

export async function workerAction(jobId: string, action: "diagnostics" | "diagnostics/status" | "diagnostics/stop" | "report" | "package" | "submission-files" | "refit" | "transit-model" | "observing-setup" | "refit-filter" | "reopen", method: "GET" | "POST", body?: unknown) {
  const transit = (typeof body === "string" ? { planet_name: body } : body) as { planet_name?: string; refresh?: boolean; catalog?: boolean } | undefined;
  const search = action === "diagnostics" && method === "GET" ? `?${new URLSearchParams({ selection: JSON.stringify(body) })}` : action === "transit-model" ? `?${new URLSearchParams({
    planet_name: transit?.planet_name ?? "", ...(transit?.refresh ? { refresh: "true" } : {}), ...(transit?.catalog === false ? { catalog: "false" } : {}),
  })}` : action === "refit-filter" && method === "GET" ? `?${new URLSearchParams(body as Record<string, string>)}` : "";
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/${action}${search}`, {
    method, headers: headers(), cache: "no-store", ...(method === "POST" ? { body: JSON.stringify(body) } : {}),
  }, 1, 25_000);
  const payload = await workerPayload(response, "Could not read the worker response");
  const detail: unknown = payload?.detail;
  if (!response.ok) throw new Response(typeof detail === "string" ? detail : Array.isArray(detail) ? detail.map((item: { msg?: string }) => item.msg ?? "Invalid observation setting").join(" ") : "Could not process this observation.", { status: response.status < 500 ? response.status : 502 });
  return payload;
}

export async function referenceAid(jobId: string, aid: "target-check" | "calibrate" | "solve" | "suggestions" | "catalog", method: "GET" | "POST" | "DELETE",
  body?: { reference_file: string; revision: string; calibrated?: boolean; api_key?: string; planet_name?: string;
    solver?: string; force?: boolean; target?: [number, number]; filter_name?: string; method?: string; spread_frames?: boolean }) {
  const search = method !== "POST" && body ? `?${new URLSearchParams({ reference_file: body.reference_file, revision: body.revision,
    ...(body.planet_name ? { planet_name: body.planet_name } : {}),
    ...(aid === "suggestions" && body.target ? { target_x: String(body.target[0]), target_y: String(body.target[1]),
      filter_name: body.filter_name ?? "", calibrated: String(Boolean(body.calibrated)), method: body.method ?? "hybrid",
      ...(body.spread_frames ? { spread_frames: "true" } : {}) } : {}) })}` : "";
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/selection/${aid}${search}`, {
    method, headers: headers(), cache: "no-store", ...(method === "POST" ? { body: JSON.stringify(body) } : {}),
  }, 1, aid === "target-check" ? 75_000 : aid === "calibrate" || method === "GET" ? 60_000 : 25_000);
  const payload = await workerPayload(response, "Could not read the worker response");
  if (aid === "target-check" && response.status === 409 && payload?.retry === true) return payload;
  if (!response.ok) throw new Response(typeof payload?.detail === "string" ? payload.detail : "Could not prepare the reference image.",
    { status: response.status < 500 ? response.status : 502 });
  return payload;
}

export async function getWorkerJob(jobId: string) {
  const response = await fetch(`${workerUrl()}/jobs/${encodeURIComponent(jobId)}`, {
    headers: headers(),
    cache: "no-store",
    signal: AbortSignal.timeout(8_000),
  });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`EXOTIC worker returned ${response.status}.`);
  return workerPayload<WorkerStatus>(response, "Could not check reduction status");
}

export async function cancelWorkerJob(jobId: string, edit = false) {
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/${edit ? "stop-and-edit" : "cancel"}`, {
    method: "POST", headers: headers(), cache: "no-store",
  });
  if (response.status === 404) return null;
  const payload = await workerPayload(response, "Could not read the worker response") as WorkerStatus | { detail?: string } | null;
  if (!response.ok) {
    const detail = payload && "detail" in payload ? payload.detail : null;
    throw new Response(detail ?? "Could not stop EXOTIC. Try again.", { status: response.status === 409 ? 409 : 502 });
  }
  return payload as WorkerStatus;
}

export async function removeWorkerUpload(jobId: string) {
  //repeat delete is safe, retry busy refusals
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}`, {
    method: "DELETE", headers: headers(), cache: "no-store",
  }, 3);
  if (!response.ok) {
    const payload = await workerPayload(response, "Could not read the worker response") as { detail?: string } | null;
    throw new Response(payload?.detail ?? "Could not remove this upload.", { status: response.status === 409 ? 409 : response.status === 503 ? 503 : 502 });
  }
}

export async function workerHealth() {
  const response = await fetch(`${workerUrl()}/health`, {
    headers: headers(),
    cache: "no-store",
    signal: AbortSignal.timeout(3_000),
  });
  return response.ok;
}

export async function publishedTransitModel(input: { planet_name: string; report: string; params: string | null; curve: string | null; catalog: boolean; refresh: boolean }) {
  const response = await workerFetch("/transit-model", {
    method: "POST", headers: headers(), cache: "no-store", body: JSON.stringify(input),
  }, 1, 25_000);
  if (!response.ok) throw new Error("Could not load published transit parameters.");
  return workerPayload<import("@/lib/transit-comparison").TransitComparison>(response, "Could not load transit parameters");
}

export async function importLocalResult(jobId: string, attempt: string, sourceSha256: string, observerCode: string) {
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/import-local`, {
    method: "POST", headers: headers(), cache: "no-store",
    body: JSON.stringify({ archive_path: `${jobId}/local-${attempt}.zip`, attempt, source_sha256: sourceSha256, observer_code: observerCode }),
  }, 1, 120_000);
  const result = await workerPayload(response, "Could not validate local results");
  if (!response.ok) throw new Response(typeof result.detail === "string" ? result.detail : "Could not validate local results.", { status: response.status < 500 ? response.status : 502 });
  return result as { metadata: { target: string; telescope: string; observed_at: string; frame_count: number }; artifacts: Artifact[]; quality: NonNullable<import("@/lib/jobs").JobRow["quality"]> };
}

export async function saveWorkerExclusions(jobId: string, body: { revision: string; excluded_frames: string[] }) {
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/review`, {
    method: "PATCH", headers: headers(), cache: "no-store", body: JSON.stringify(body),
  });
  const payload = await workerPayload(response, "Could not read the worker response");
  if (!response.ok) throw new Response(typeof payload?.detail === "string" ? payload.detail : "Could not save frame exclusions.",
    { status: response.status < 500 ? response.status : 502 });
  return payload;
}


export async function workerWorkspace(jobId: string, body?: Record<string, unknown>) {
  const response = await workerFetch(`/jobs/${encodeURIComponent(jobId)}/workspace`, { method: body ? "POST" : "GET", headers: headers(), cache: "no-store", ...(body ? { body: JSON.stringify(body) } : {}) }, 1, 90_000);
  const payload = await workerPayload(response, "Could not load the worker response");
  if (!response.ok) throw new Response(typeof payload.detail === "string" ? payload.detail : "Could not transfer the observation workspace.", { status: response.status < 500 ? response.status : 502 });
  return payload as { busy: boolean; source_available: boolean; source_restore?: "archive" | "upload" | null; workspace: Record<string, unknown> | null; status?: WorkerStatus };
}

export async function browseLiverpool(search: import("@/lib/liverpool").LiverpoolQuery, selected?: string) {
  const response = await workerFetch(`/liverpool?${new URLSearchParams({ ...search, ...(selected ? { selected } : {}) })}`, { headers: headers(), cache: "no-store" }, 1, 90_000);
  const payload = await workerPayload(response, "Could not read Liverpool search results.");
  if (!response.ok) throw new Response(payload.detail ?? "Could not search Liverpool.", { status: response.status < 500 ? response.status : 502 });
  return payload as import("@/lib/liverpool").LiverpoolListing;
}

export async function browseRecentLiverpool() {
  const response = await workerFetch("/liverpool/recent", { headers: headers(), cache: "no-store" }, 1, 15_000);
  const payload = await workerPayload(response, "Could not load Liverpool observations.");
  if (!response.ok) throw new Response(payload.detail ?? "Could not load Liverpool observations.", { status: 502 });
  return payload as import("@/lib/liverpool").LiverpoolListing;
}

export async function browseRawArchive(provider: import("@/lib/raw-archives").RawArchiveProvider, search: import("@/lib/raw-archives").RawArchiveQuery, selected?: string) {
  const response = await workerFetch(`/archives/${provider}?${new URLSearchParams({ ...search, ...(selected ? { selected } : {}) })}`, { headers: headers(), cache: "no-store" }, 1, 90_000);
  const payload = await workerPayload(response, "Could not read archive search results.");
  if (!response.ok) throw new Response(payload.detail ?? "Could not search this archive.", { status: response.status < 500 ? response.status : 502 });
  return payload as import("@/lib/raw-archives").RawArchiveListing;
}

export async function browseRecentRawArchive(provider: import("@/lib/raw-archives").RawArchiveProvider) {
  const response = await workerFetch(`/archives/${provider}/recent`, { headers: headers(), cache: "no-store" }, 1, 15_000);
  const payload = await workerPayload(response, "Could not load archive observations.");
  if (!response.ok) throw new Response(payload.detail ?? "Could not load archive observations.", { status: 502 });
  return payload as import("@/lib/raw-archives").RawArchiveListing;
}

export type AavsoRecordCount = { first: number; through: number; records: number; excluded: number[]; checked: number | null };

//aavso exoplanet records since first submission
export async function aavsoRecordCount(seen?: number): Promise<AavsoRecordCount> {
  const response = await workerFetch(`/aavso/record-count${seen ? `?seen=${seen}` : ""}`, { headers: headers(), cache: "no-store" }, 1, 10_000);
  const payload = await workerPayload(response, "Could not read the AAVSO record count.");
  if (!response.ok) throw new Response(payload.detail ?? "Could not read the AAVSO record count.", { status: 502 });
  return payload as AavsoRecordCount;
}

// The Roman gateway supplies a server-side owner and a verified route suffix.
export function romanWatchRegistration(signal: AbortSignal) {
  return workerFetch("/roman-watch", { method: "GET", signal, headers: headers(), cache: "no-store", redirect: "error" }, 1);
}

export function romanWorker(owner: string, suffix: string, options: { method: "GET" | "POST"; body?: string; signal: AbortSignal }) {
  return workerFetch('/roman/' + encodeURIComponent(owner) + suffix, {
    ...options, headers: headers(), cache: "no-store", redirect: "error",
  }, 1, 90_000);
}
