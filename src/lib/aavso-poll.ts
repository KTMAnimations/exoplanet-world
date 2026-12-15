import { ApiResponseError, readApiResponse } from "@/lib/api-response";

export const CONNECTION_POLL_MS = 1200;

// Space successful status requests by their start times, even on slow connections.
export function startConnectionPoll() {
  const next = performance.now() + CONNECTION_POLL_MS;
  return () => Math.max(0, Math.ceil(next - performance.now()));
}

type ConnectionStatus = { connected?: boolean; state?: string; percent?: number; message?: string };

// Only retry the connection read. The caller owns the single authorized upload.
export async function waitForSubmissionConnection(
  signal: AbortSignal,
  progress: (percent: number, message: string) => void,
): Promise<"connected" | "sign-in"> {
  const deadline = performance.now() + 210_000;
  let failures = 0;
  let percent = 1;
  while (performance.now() < deadline) {
    signal.throwIfAborted();
    const remaining = startConnectionPoll();
    const timeout = AbortSignal.timeout(Math.max(1, Math.min(15_000, Math.ceil(deadline - performance.now()))));
    try {
      const response = await fetch("/api/aavso/connection", { cache: "no-store", signal: AbortSignal.any([signal, timeout]) });
      if (response.status === 428) return "sign-in";
      const status = await readApiResponse<ConnectionStatus>(response, "Could not check the AAVSO connection");
      signal.throwIfAborted();
      if (performance.now() >= deadline) break;
      if (status.connected === true) return "connected";
      if (status.state === "failed" || status.state === "verification" || status.state === "disconnected") return "sign-in";
      if (status.state !== "connecting") throw new Error("Incomplete AAVSO connection status. Try again.");
      failures = 0;
      percent = status.percent ?? percent;
      progress(percent, status.message ?? "Reconnecting your saved AAVSO login…");
    } catch (error) {
      signal.throwIfAborted();
      const temporary = timeout.aborted || error instanceof TypeError
        || (error instanceof ApiResponseError && (error.status === 408 || error.status >= 500));
      if (!temporary || ++failures > 2) throw error;
      progress(percent, "Retrying the AAVSO connection check…");
    }
    const delay = remaining();
    if (delay > 0) await new Promise(resolve => setTimeout(resolve, delay));
  }
  throw new Error("AAVSO reconnection is still in progress. Try again shortly.");
}
