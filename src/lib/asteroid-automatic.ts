/** Automatic asteroid search: endpoint allowlist shared by the browser and helper routes. */
export const BROWSER_CONTRIBUTOR = /^browser-[a-f0-9]{16}$/;
const PACKET = "[a-f0-9]{20}";
const SHA = /^[a-f0-9]{64}$/;
export const AUTOMATIC_SLOTS = 32;

export type AutomaticEndpoint = { suffix: string; limit: number; stream: boolean };

/** The part of a contributor path after its key, or null when it is not an allowed endpoint. */
export function automaticEndpoint(parts: string[], method: string): AutomaticEndpoint | null {
  const joined = parts.join("/");
  if (method === "POST" && ["claim", "heartbeat", "release"].includes(joined)) return { suffix: joined, limit: 8192, stream: false };
  const input = joined.match(new RegExp(`^fields/${PACKET}/(sources|files|known)/[0-9]{1,2}$`));
  if (input && method === "GET") return { suffix: joined, limit: 0, stream: input[1] === "files" };
  const output = joined.match(new RegExp(`^fields/${PACKET}/(result|failure)$`));
  if (output && method === "POST") return { suffix: joined, limit: output[1] === "result" ? 24 * 1024 * 1024 : 512 * 1024, stream: false };
  return null;
}

/** Identity and runtime come from the authenticated route, never from the client. */
export function automaticBody(suffix: string, body: unknown, runtime: "browser" | "native") {
  if (suffix !== "claim") return suffix === "heartbeat" || suffix === "release" ? {} : body;
  const value = (body && typeof body === "object" ? body : {}) as { implementation_sha256?: unknown };
  const hashes = value.implementation_sha256;
  const valid = runtime === "native" && hashes && typeof hashes === "object" && !Array.isArray(hashes)
    && Object.entries(hashes).length <= 16 && Object.entries(hashes).every(([name, hash]) => /^[a-z_]{1,40}\.py$/.test(name) && typeof hash === "string" && SHA.test(hash));
  return { runtime, ...(valid ? { implementation_sha256: hashes } : {}) };
}

export async function forwardAutomatic(request: Request, owner: string, path: string, endpoint: AutomaticEndpoint | null, body?: unknown) {
  const origin = (process.env.EXOPLANET_WORLD_WORKER_URL ?? process.env.EXORELAY_WORKER_URL ?? "http://127.0.0.1:8001").replace(/\/$/, "");
  const response = await fetch(`${origin}/asteroids/${encodeURIComponent(owner)}/${path}`, {
    method: request.method, cache: "no-store", body: body === undefined ? undefined : JSON.stringify(body),
    headers: { Authorization: `Bearer ${process.env.EXOPLANET_WORLD_WORKER_TOKEN ?? process.env.EXORELAY_WORKER_TOKEN ?? ""}`, "Content-Type": "application/json" },
    // Sources are fetched from the public archive on first request.
    signal: AbortSignal.any([request.signal, AbortSignal.timeout(endpoint?.suffix.includes("/sources/") || endpoint?.suffix.endsWith("/result") ? 170_000 : 60_000)]),
  });
  const headers = new Headers({ "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Content-Type": response.headers.get("Content-Type") ?? "application/json" });
  if (response.headers.has("Content-Length") && endpoint?.stream) headers.set("Content-Length", response.headers.get("Content-Length")!);
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    headers.set("Content-Type", "application/json");
    return Response.json({ error: typeof data?.detail === "string" ? data.detail : "Automatic asteroid search is unavailable. Retrying." }, { status: response.status, headers });
  }
  return new Response(response.body, { status: response.status, headers });
}
