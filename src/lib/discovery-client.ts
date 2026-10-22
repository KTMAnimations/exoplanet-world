export async function discoveryApi<T>(path: string, method = "GET", data?: unknown): Promise<T> {
  const response = await fetch(`/api/discovery/${path}`, { method, cache: "no-store", signal: AbortSignal.timeout(35_000), headers: data ? { "Content-Type": "application/json" } : undefined, body: data ? JSON.stringify(data) : undefined });
  if ([401, 403].includes(response.status)) window.dispatchEvent(new Event("discovery-locked"));
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload) throw new Error(payload?.error ?? "Could not load. Retry or contact support.");
  return payload as T;
}
export const discoveryErrorText = (error: unknown) => error instanceof TypeError ? "Connection lost. Retry." : error instanceof Error && error.name === "TimeoutError" ? "Request timed out. Retry." : error instanceof Error ? error.message : "Something went wrong. Try again.";
