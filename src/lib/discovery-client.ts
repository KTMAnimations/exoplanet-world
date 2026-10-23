import { apiErrorMessage, readApiResponse } from "./api-response.ts";

export async function discoveryApi<T>(path: string, method = "GET", data?: unknown): Promise<T> {
  const response = await fetch(`/api/discovery/${path}`, { method, cache: "no-store", signal: AbortSignal.timeout(35_000), headers: data ? { "Content-Type": "application/json" } : undefined, body: data ? JSON.stringify(data) : undefined });
  if ([401, 403].includes(response.status)) window.dispatchEvent(new Event("discovery-locked"));
  return readApiResponse<T>(response, "Could not load discovery data");
}
export const discoveryErrorText = (error: unknown) => apiErrorMessage(error, "Could not complete this action");
