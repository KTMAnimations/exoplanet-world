import { query, transaction } from "@/lib/db";
import { assertSameOrigin } from "@/lib/session";
import { discoveryError, requireDiscovery } from "@/lib/discovery-access";
import { localJson, requireLocalDevice } from "@/lib/local-runner-server";

const UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
const noStore = { "Cache-Control": "private, no-store" };
const enabled = () => (process.env.EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED ?? process.env.EXORELAY_LOCAL_EXECUTION_ENABLED) === "true";
let uploadsInFlight = 0;
const databaseConnections = Number((process.env.EXOPLANET_WORLD_DATABASE_POOL_SIZE ?? process.env.EXORELAY_DATABASE_POOL_SIZE) ?? 8);
// Keep at least half the pool available for device checks, heartbeats and the UI.
const uploadLimit = Math.max(1, Math.min(4, Math.floor((Number.isFinite(databaseConnections) ? databaseConnections : 8) / 2)));
type Computer = { id: string; name: string; last_seen_at: string; port: number };

async function worker(owner: string, endpoint: string, init?: RequestInit) {
  const origin = (process.env.EXOPLANET_WORLD_WORKER_URL ?? process.env.EXORELAY_WORKER_URL ?? "http://127.0.0.1:8001").replace(/\/$/, "");
  const headers = new Headers(init?.headers);
  headers.set("Authorization", `Bearer ${process.env.EXOPLANET_WORLD_WORKER_TOKEN ?? process.env.EXORELAY_WORKER_TOKEN ?? ""}`);
  const response = await fetch(`${origin}/discovery/${owner}/computers${endpoint}`, { ...init, headers,
    cache: "no-store", signal: init?.signal ?? AbortSignal.timeout(30_000) });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    // Keep Retry-After, so the browser waits out a worker restart instead of showing an error.
    throw new Response(typeof payload?.detail === "string" ? payload.detail : "Discovery computers are temporarily unavailable.",
      { status: response.status, headers: response.headers.has("Retry-After") ? { "Retry-After": response.headers.get("Retry-After")! } : undefined });
  }
  return response;
}

export async function discoveryComputers(request: Request, id?: string) {
  try {
    if (request.method !== "GET") assertSameOrigin(request);
    const user = await requireDiscovery();
    if (!enabled()) return Response.json({ enabled: false, computers: [] }, { headers: noStore });
    const devices = (await query<Computer>(`SELECT id, name, port, last_seen_at FROM local_devices
      WHERE user_id = $1 AND revoked_at IS NULL AND expires_at > now() AND token_hash NOT LIKE 'browser:%'
      ORDER BY created_at DESC`, [user.id])).rows;
    if (request.method === "GET" && !id) {
      const payload = await (await worker(user.id, "")).json();
      const statuses = new Map<string, Record<string, unknown>>((payload.computers ?? []).map((item: Record<string, unknown>) => [item.id, item]));
      return Response.json({ enabled: true, computers: devices.map(device => ({
        enabled: false, online: false, state: "not_connected", job: null, ...statuses.get(device.id),
        id: device.id, name: device.name,
      })) }, { headers: noStore });
    }
    if (request.method !== "POST" || !id || !UUID.test(id) || !devices.some(device => device.id === id)) {
      throw new Response("Computer not found.", { status: 404 });
    }
    const body = await localJson(request);
    if (typeof body.enabled !== "boolean") throw new Response("Choose whether discovery is enabled.", { status: 422 });
    const response = await worker(user.id, `/${id}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: body.enabled }) });
    return Response.json(await response.json(), { headers: noStore });
  } catch (error) { return discoveryError(error); }
}

export async function localDiscovery(request: Request, action: string[]) {
  try {
    if (!enabled()) throw new Response("Local execution is unavailable.", { status: 503 });
    const device = await requireLocalDevice(request);
    if (request.method !== "POST") throw new Response("Method not allowed.", { status: 405 });
    if (action.join("/") === "poll") {
      const body = await localJson(request);
      const response = await worker(device.user_id!, `/${device.id}/poll`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...body, name: device.name }) });
      // Assignment checksums include Python's exact numeric representations.
      // Parsing here would turn e.g. 5700.0 into 5700 before the helper sees it.
      return new Response(response.body, { status: response.status,
        headers: { ...noStore, "Content-Type": "application/json" } });
    }
    if (action.length !== 3 || action[0] !== "jobs" || !UUID.test(action[1]) || action[2] !== "results") {
      throw new Response("Local discovery endpoint not found.", { status: 404 });
    }
    const attempt = request.headers.get("x-local-attempt") ?? "";
    const checksum = request.headers.get("x-content-sha256") ?? "";
    if (!UUID.test(attempt) || !/^[a-f0-9]{64}$/.test(checksum)) throw new Response("Invalid evidence identity.", { status: 422 });
    if (request.headers.get("content-type") !== "application/zip" || !request.body) throw new Response("Send a discovery evidence ZIP.", { status: 415 });
    // Leave database connections available for heartbeats and site requests.
    // Do not queue uploads here: helpers retry while renewing their leases.
    if (uploadsInFlight >= uploadLimit) throw new Response("Discovery evidence sync is busy. Retry shortly.", {
      status: 503, headers: { "Retry-After": "10" },
    });
    uploadsInFlight++;
    try {
      let size = 0;
      const stream = request.body.pipeThrough(new TransformStream<Uint8Array, Uint8Array>({ transform(chunk, controller) {
        size += chunk.byteLength;
        if (size > 512 * 1024 ** 2) throw new Error("Discovery package exceeds 512 MiB.");
        controller.enqueue(chunk);
      } }));
      // Recheck connection and hold its row through publication so revocation and
      // accepting a completed result have a definite order.
      return await transaction(async client => {
        const active = await client.query("SELECT id FROM local_devices WHERE id=$1 AND user_id=$2 AND revoked_at IS NULL AND expires_at>now() FOR SHARE", [device.id, device.user_id]);
        if (!active.rows.length) throw new Response("Computer connection revoked.", { status: 401 });
        const init: RequestInit & { duplex: "half" } = { method: "POST", body: stream, duplex: "half",
          signal: AbortSignal.any([request.signal, AbortSignal.timeout(150_000)]),
          headers: { "Content-Type": "application/zip", "x-local-attempt": attempt, "x-content-sha256": checksum } };
        const response = await worker(device.user_id!, `/${device.id}/results/${action[1]}`, init);
        return Response.json(await response.json(), { headers: noStore });
      });
    } finally { uploadsInFlight--; }
  } catch (error) { return discoveryError(error); }
}
