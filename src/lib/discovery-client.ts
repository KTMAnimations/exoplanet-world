import { apiErrorMessage, readApiResponse } from "./api-response.ts";

/** Longest a read waits for Discover to come back before showing its error. */
const RESTART_WAIT_MS = 15_000;
const RESTART_TEXT = /restoring its search index|Discover is restarting/;
let restart: Promise<void> | null = null;
let restarting = false;

const send = (path: string, method = "GET", data?: unknown, timeout = 35_000) => fetch(`/api/discovery/${path}`, { method, cache: "no-store", signal: AbortSignal.timeout(timeout), headers: data ? { "Content-Type": "application/json" } : undefined, body: data ? JSON.stringify(data) : undefined });
// The worker answers 503 with Retry-After while it restarts or its ledger is briefly busy.
const retryable = (response: Response) => response.status === 503 && response.headers.has("Retry-After");
const delay = (response: Response) => Math.min(30, Math.max(2, Number(response.headers.get("Retry-After")) || 5)) * 1000;
const announce = (value: boolean) => { restarting = value; window.dispatchEvent(new Event("discovery-restarting")); };

/** One probe per page waits out a restart; reads then retry instead of showing an error. */
function waitForDiscovery(path: string, response: Response) {
  restart ??= (async () => {
    const deadline = Date.now() + RESTART_WAIT_MS;
    try {
      while (Date.now() < deadline) {
        if (!restarting && retryable(response) && RESTART_TEXT.test(await response.clone().text().catch(() => ""))) announce(true);
        await new Promise(resolve => setTimeout(resolve, delay(response)));
        const remaining = deadline - Date.now();
        if (remaining <= 0) return;
        try { response = await send(path, "GET", undefined, remaining); } catch { continue; }
        // The front server answers 502 while the web service itself restarts.
        if (!retryable(response) && response.status !== 502) return;
      }
    } finally {
      restart = null;
      if (restarting) announce(false);
    }
  })();
  return restart;
}

export const discoveryRestarting = () => restarting;

export async function discoveryApi<T>(path: string, method = "GET", data?: unknown): Promise<T> {
  let response = await send(path, method, data);
  if (method === "GET" && retryable(response)) {
    await waitForDiscovery(path, response);
    response = await send(path);
  }
  if ([401, 403].includes(response.status)) window.dispatchEvent(new Event("discovery-locked"));
  return readApiResponse<T>(response, "Could not load discovery data");
}
export const discoveryErrorText = (error: unknown) => apiErrorMessage(error, "Could not complete this action");
