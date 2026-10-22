import { assertSameOrigin } from "@/lib/session";
import { discoveryBody, discoveryError, requireDiscovery } from "@/lib/discovery-access";
export const dynamic = "force-dynamic";
const uuid = "[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}";
async function proxy(request: Request, context: { params: Promise<{ path: string[] }> }) {
  try {
    if (request.method !== "GET") assertSameOrigin(request);
    const user = await requireDiscovery();
    const endpoint = (await context.params).path.join("/");
    const allowed = request.method === "GET" ? new RegExp(`^(survey(/export)?|investigations(/${uuid})?|catalog|jobs|jobs/${uuid}(/export|/figures/figure-[0-9]{1,13}-(lightcurve|periodogram|fold-[1-6]|vetting-[1-6]|joint-[1-6]|source-[1-6])[.]png)?)$`) : request.method === "POST" ? new RegExp(`^(survey|investigations(/${uuid})?|jobs(/${uuid})?)$`) : new RegExp(`^${request.method === "PUT" ? "investigations" : "(jobs|investigations)"}/${uuid}$`);
    if (!allowed.test(endpoint)) return new Response("Not found.", { status: 404 });
    const origin = ((process.env.EXOPLANET_WORLD_WORKER_URL ?? process.env.EXORELAY_WORKER_URL) ?? "http://127.0.0.1:8001").replace(/\/$/, "");
    const url = new URL(`${origin}/discovery/${encodeURIComponent(user.id)}/${endpoint}`);
    const query = new URL(request.url).searchParams;
    for (const key of ["tic", "sector", "source", "page", "summary", "view"]) if (query.has(key)) url.searchParams.set(key, query.get(key)!);
    const response = await fetch(url, { method: request.method, headers: { Authorization: `Bearer ${(process.env.EXOPLANET_WORLD_WORKER_TOKEN ?? process.env.EXORELAY_WORKER_TOKEN) ?? ""}`, "Content-Type": "application/json" },
      body: request.method === "POST" ? JSON.stringify(await discoveryBody(request)) : undefined, cache: "no-store", signal: AbortSignal.timeout(endpoint === "catalog" ? 120_000 : 30_000) });
    const headers = new Headers({ "Cache-Control": "private, no-store", "Content-Type": response.headers.get("Content-Type") ?? "application/json", "X-Content-Type-Options": "nosniff" });
    if (response.headers.has("Content-Disposition")) headers.set("Content-Disposition", response.headers.get("Content-Disposition")!);
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      return Response.json({ error: typeof data?.detail === "string" ? data.detail : response.status === 422 ? "Check the target, sectors and period range." : "Discovery request failed. Retry or contact support." }, { status: response.status, headers });
    }
    return new Response(response.body, { status: response.status, headers });
  } catch (error) { return discoveryError(error); }
}
export const GET = proxy;
export const POST = proxy;
export const DELETE = proxy;
export const PUT = proxy;
