import { MOONS_KEY, MOONS_UUID } from "@/lib/moons-security";

export const moonsHeaders = { "Cache-Control": "private, no-store, no-transform", "X-Content-Type-Options": "nosniff" };

export function moonsEndpoint(parts: string[], method: string, peer?: string) {
  const joined = parts.join("/");
  if (!peer) {
    if (method === "GET" && ["summary", "targets", "runs"].includes(joined)) return `/moons/${joined}`;
    if (method === "GET" && parts.length === 3 && parts[0] === "runs" && MOONS_KEY.test(parts[1]) && parts[2] === "curves") return `/moons/${joined}`;
    if (parts[0] === "targets" && MOONS_KEY.test(parts[1] ?? "")) {
      if (parts.length === 2 && method === "GET") return `/moons/targets/${parts[1]}`;
      if (parts.length === 3 && parts[2] === "prioritize" && method === "POST") return `/moons/targets/${parts[1]}/prioritize`;
    }
  } else if (MOONS_UUID.test(peer)) {
    const base = `/moons/contribute/${peer}`;
    if (method === "GET" && joined === "status") return base;
    if (method === "POST" && joined === "poll") return `${base}/poll`;
    if (parts[0] === "tasks" && MOONS_KEY.test(parts[1] ?? "")) {
      if (method === "GET" && parts.length === 4 && ["inputs", "context"].includes(parts[2]) && MOONS_KEY.test(parts[3])) return `${base}/${joined}`;
      if (method === "POST" && parts.length === 3 && ["checkpoint", "results", "release"].includes(parts[2])) return `${base}/${joined}`;
    }
  }
  throw new Response("Endpoint not found.", { status: 404 });
}

export async function moonsBody(request: Request, parts: string[]) {
  if (!request.headers.get("content-type")?.startsWith("application/json")) throw new Response("Send JSON.", { status: 415 });
  const limit = parts.at(-1) === "results" ? 2 * 1024 ** 2 + 4096 : parts.at(-1) === "checkpoint" ? 512 * 1024 + 4096 : 16_384;
  const reader = request.body?.getReader();
  if (!reader) throw new Response("Missing request.", { status: 400 });
  const chunks: Uint8Array[] = []; let bytes = 0;
  for (;;) {
    const item = await reader.read(); if (item.done) break;
    bytes += item.value.length;
    if (bytes > limit) { await reader.cancel(); throw new Response("Result exceeds its size limit.", { status: 413 }); }
    chunks.push(item.value);
  }
  try {
    const value = JSON.parse(Buffer.concat(chunks).toString());
    if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error();
    return value as Record<string, unknown>;
  } catch { throw new Response("Invalid request.", { status: 400 }); }
}

export async function forwardMoons(request: Request, parts: string[], peer?: string, body?: Record<string, unknown>) {
  const endpoint = moonsEndpoint(parts, request.method, peer);
  const base = (process.env.EXOPLANET_WORLD_WORKER_URL ?? process.env.EXORELAY_WORKER_URL ?? "http://127.0.0.1:8001").replace(/\/$/, "");
  const url = new URL(base + endpoint), incoming = new URL(request.url);
  if (parts[0] === "targets" && parts.length === 2 && incoming.searchParams.has("run")) {
    const run = incoming.searchParams.get("run")!;
    if (!MOONS_KEY.test(run)) throw new Response("Invalid run.", { status: 422 });
    url.searchParams.set("run", run);
  }
  if (parts[0] === "runs" && parts[2] === "curves" && incoming.searchParams.has("cycle")) {
    const cycle = incoming.searchParams.get("cycle")!;
    if (!/^-?\d{1,8}$/.test(cycle) || Math.abs(Number(cycle)) > 10_000_000) throw new Response("Invalid transit.", { status: 422 });
    url.searchParams.set("cycle", cycle);
  }
  if (parts[0] === "tasks" && request.method === "GET") for (const name of ["instance", "attempt"]) {
    const value = incoming.searchParams.get(name) ?? "";
    if (!MOONS_UUID.test(value)) throw new Response("Invalid assignment.", { status: 422 });
    url.searchParams.set(name, value);
  }
  if (parts.length === 1 && ["targets", "runs"].includes(parts[0])) for (const name of ["search", "offset", "limit", "view"]) {
    const value = incoming.searchParams.get(name); if (value !== null) url.searchParams.set(name, value.slice(0, 100));
  }
  const headers = new Headers({ Authorization: `Bearer ${process.env.EXOPLANET_WORLD_WORKER_TOKEN ?? process.env.EXORELAY_WORKER_TOKEN ?? ""}` });
  if (body) headers.set("Content-Type", "application/json");
  const input = parts[0] === "tasks" && parts[2] === "inputs";
  if (input && incoming.searchParams.has("prepare")) {
    if (incoming.searchParams.get("prepare") !== "async") throw new Response("Invalid input preparation mode.", { status: 422 });
    url.searchParams.set("prepare", "async");
  }
  if (input) for (const name of ["Range", "If-Range"]) {
    const value = request.headers.get(name); if (value && value.length < 150) headers.set(name, value);
  }
  const response = await fetch(url, { method: request.method, headers, body: body ? JSON.stringify(body) : undefined,
    cache: "no-store", signal: AbortSignal.any([request.signal, AbortSignal.timeout(input ? 90_000 : 40_000)]) });
  const outgoing = new Headers(moonsHeaders);
  for (const name of ["Content-Type", "Content-Length", "ETag", "Accept-Ranges", "Content-Range", "X-Moons-SHA256", "Retry-After"]) {
    const value = response.headers.get(name); if (value) outgoing.set(name, value);
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    outgoing.delete("Content-Length"); outgoing.set("Content-Type", "application/json");
    return new Response(JSON.stringify({ error: typeof payload?.detail === "string" ? payload.detail : "Exomoons is unavailable. Retry shortly." }), { status: response.status, headers: outgoing });
  }
  return new Response(response.body, { status: response.status, headers: outgoing });
}

export function moonsError(error: unknown) {
  if (error instanceof Response) return error.text().then(message => {
    const headers = new Headers(moonsHeaders);
    if (error.headers.has("Retry-After")) headers.set("Retry-After", error.headers.get("Retry-After")!);
    return Response.json({ error: message }, { status: error.status, headers });
  });
  return Response.json({ error: "Exomoons is unavailable. Retry shortly." }, { status: 503, headers: moonsHeaders });
}
