export const CONNECTION_POLL_MS = 1200;

// Space successful status requests by their start times, even on slow connections.
export function startConnectionPoll() {
  const next = performance.now() + CONNECTION_POLL_MS;
  return () => Math.max(0, Math.ceil(next - performance.now()));
}
