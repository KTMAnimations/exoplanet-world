import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { assertSameOrigin } from "@/lib/session";
import { CONTRIBUTOR_COOKIE, CONTRIBUTOR_SECONDS, contributionRateLimit, contributorToken, verifyContributor } from "@/lib/discovery-contribution-security";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
const headers = { "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" };
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;

async function body(request: Request): Promise<Record<string, unknown>> {
  if (!request.headers.get("content-type")?.startsWith("application/json")) throw new Response("Send JSON.", { status: 415 });
  const reader = request.body?.getReader();
  if (!reader) throw new Response("Missing request.", { status: 400 });
  const chunks: Uint8Array[] = [];
  let bytes = 0;
  for (;;) {
    const item = await reader.read();
    if (item.done) break;
    bytes += item.value.length;
    if (bytes > 16_384) { await reader.cancel(); throw new Response("Request is too large.", { status: 413 }); }
    chunks.push(item.value);
  }
  try {
    const value = JSON.parse(Buffer.concat(chunks).toString());
    if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error();
    return value;
  } catch { throw new Response("Invalid request.", { status: 400 }); }
}

async function proxy(request: Request, context: { params: Promise<{ action: string[] }> }) {
  try {
    if (request.method !== "GET") assertSameOrigin(request);
    const parts = (await context.params).action;
    const status = request.method === "GET" && parts.length === 1 && parts[0] === "status";
    const poll = request.method === "POST" && parts.length === 1 && parts[0] === "poll";
    const inputs = request.method === "GET" && parts.length === 2 && parts[0] === "inputs" && uuid.test(parts[1]);
    const results = request.method === "POST" && parts.length === 2 && parts[0] === "results" && uuid.test(parts[1]);
    if (!status && !poll && !inputs && !results) return NextResponse.json({ error: "Not found." }, { status: 404, headers });
    const secret = process.env.EXOPLANET_WORLD_SESSION_SECRET ?? process.env.EXORELAY_SESSION_SECRET ?? "";
    if (secret.length < 32) return NextResponse.json({ error: "Browser contribution is unavailable." }, { status: 503, headers });
    const jar = await cookies();
    let token = jar.get(CONTRIBUTOR_COOKIE)?.value ?? "";
    let id = verifyContributor(token, secret);
    const data = request.method === "POST" ? await body(request) : undefined;
    if (!id && poll && data?.action === "start") {
      const address = request.headers.get("cf-connecting-ip") ?? request.headers.get("x-forwarded-for")?.split(",")[0] ?? "unavailable";
      if (!contributionRateLimit(address, secret, true)) return NextResponse.json({ error: "Too many new contribution sessions. Retry later." }, { status: 429, headers });
      token = contributorToken(secret); id = verifyContributor(token, secret)!;
    }
    if (!id) return NextResponse.json(status ? { state: "idle", submitted: 0, assignment: null, poll_seconds: 10 } : { error: "Click Contribute to start." }, { status: status ? 200 : 401, headers });
    if (!contributionRateLimit(id, secret)) return NextResponse.json({ error: "Retry shortly." }, { status: 429, headers });
    const base = (process.env.EXOPLANET_WORLD_WORKER_URL ?? process.env.EXORELAY_WORKER_URL ?? "http://127.0.0.1:8001").replace(/\/$/, "");
    const suffix = status ? "" : poll ? "/poll" : `/${inputs ? "inputs" : "results"}/${parts[1]}`;
    const url = new URL(`${base}/discovery-contribution/${id}${suffix}`);
    if (inputs) for (const key of ["instance", "attempt"]) {
      const value = new URL(request.url).searchParams.get(key) ?? "";
      if (!uuid.test(value)) return NextResponse.json({ error: "Invalid assignment." }, { status: 422, headers });
      url.searchParams.set(key, value);
    }
    const response = await fetch(url, { method: request.method, headers: {
      Authorization: `Bearer ${process.env.EXOPLANET_WORLD_WORKER_TOKEN ?? process.env.EXORELAY_WORKER_TOKEN ?? ""}`,
      "Content-Type": "application/json",
    }, body: data ? JSON.stringify(data) : undefined, cache: "no-store", signal: AbortSignal.timeout(35_000) });
    if (!response.ok) return NextResponse.json({ error: response.status === 409 ? "This search was reassigned. Continuing with another one."
      : response.status === 429 ? "Contributions are busy. Retrying shortly." : "Discovery is temporarily unavailable. Retrying shortly." }, { status: response.status, headers });
    if (inputs) return new Response(response.body, { headers: { ...headers, "Content-Type": "application/octet-stream" } });
    const result = NextResponse.json(await response.json(), { headers });
    if (poll) result.cookies.set(CONTRIBUTOR_COOKIE, contributorToken(secret, id), { httpOnly: true, sameSite: "strict",
      secure: new URL(request.url).protocol === "https:" || process.env.NODE_ENV === "production" && process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://") === true,
      path: "/api/discovery/contribute", maxAge: CONTRIBUTOR_SECONDS });
    return result;
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Discovery is temporarily unavailable. Retry shortly." }, { status: 503, headers });
  }
}

export const GET = proxy;
export const POST = proxy;
