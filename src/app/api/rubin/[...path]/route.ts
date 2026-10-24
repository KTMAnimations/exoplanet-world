import { assertSameOrigin } from "@/lib/session";
import { discoveryBody, discoveryError, requireDiscovery } from "@/lib/discovery-access";

export const dynamic = "force-dynamic";
const uuid = "[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}";

async function proxy(request: Request, context: { params: Promise<{ path: string[] }> }) {
  try {
    if (request.method !== "GET") assertSameOrigin(request);
    const user = await requireDiscovery("Rubin");
    const endpoint = (await context.params).path.join("/");
    const allowed = request.method === "GET"
      ? new RegExp(`^(status|jobs|jobs/${uuid}(/export|/figures/figure-[a-f0-9]{20}-band_(median|linear)[.]png)?)$`)
      : request.method === "POST" ? new RegExp(`^jobs(/${uuid})?$`) : new RegExp(`^jobs/${uuid}$`);
    if (!allowed.test(endpoint)) return new Response("Not found.", { status: 404 });
    const body = request.method === "POST" ? await discoveryBody(request, 128_000) : undefined;
    const origin = (process.env.EXOPLANET_WORLD_WORKER_URL ?? process.env.EXORELAY_WORKER_URL ?? "http://127.0.0.1:8001").replace(/\/$/, "");
    // Identity is always taken from the authenticated session, never the body or
    // query string. RSP credentials remain exclusively in the worker environment.
    const response = await fetch(`${origin}/rubin/${encodeURIComponent(user.id)}/${endpoint}`, {
      method: request.method,
      headers: { Authorization: `Bearer ${process.env.EXOPLANET_WORLD_WORKER_TOKEN ?? process.env.EXORELAY_WORKER_TOKEN ?? ""}`, "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body), cache: "no-store", signal: AbortSignal.timeout(30_000),
    });
    const headers = new Headers({ "Cache-Control": "private, no-store", "Content-Type": response.headers.get("Content-Type") ?? "application/json", "X-Content-Type-Options": "nosniff" });
    if (response.headers.has("Content-Disposition")) headers.set("Content-Disposition", response.headers.get("Content-Disposition")!);
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      return Response.json({ error: typeof data?.detail === "string" ? data.detail : response.status === 422 ? "Check the Rubin roster and experiment settings." : "Rubin request failed. Retry the saved experiment." }, { status: response.status, headers });
    }
    return new Response(response.body, { status: response.status, headers });
  } catch (error) { return discoveryError(error); }
}

export const GET = proxy;
export const POST = proxy;
export const DELETE = proxy;
