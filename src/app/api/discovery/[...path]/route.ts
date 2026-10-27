import { assertSameOrigin } from "@/lib/session";
import { discoveryBody, discoveryError, requireDiscovery } from "@/lib/discovery-access";
import { query as databaseQuery } from "@/lib/db";
export const dynamic = "force-dynamic";
const uuid = "[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}";
async function proxy(request: Request, context: { params: Promise<{ path: string[] }> }) {
  try {
    if (request.method !== "GET") assertSameOrigin(request);
    const user = await requireDiscovery();
    const endpoint = (await context.params).path.join("/");
    const allowed = request.method === "GET" ? new RegExp(`^(survey(/export|/signals/${uuid}/[1-6]/curve)?|second-look(/signals(/${uuid}(/curve)?)?)?|toi-followup(/[0-9]{1,5}[.][0-9]{2}/periods)?|hunt(/dips(/${uuid})?)?|candidate-targets|investigations(/${uuid})?|catalog|jobs|jobs/${uuid}(/export|/figures/figure-[0-9]{1,13}-(lightcurve|periodogram|fold-[1-6]|vetting-[1-6]|joint-[1-6]|source-[1-6]|neighbors-[1-6])[.]png)?)$`) : request.method === "POST" ? new RegExp(`^(survey|second-look(/signals/${uuid})?|hunt/dips/${uuid}|investigations(/candidates|/${uuid})?|jobs(/${uuid})?)$`) : request.method === "DELETE" ? new RegExp(`^(jobs/${uuid}|investigations/${uuid}(/data|/request)?)$`) : new RegExp(`^investigations/${uuid}$`);
    if (!allowed.test(endpoint)) return new Response("Not found.", { status: 404 });
    const body = request.method === "POST" ? await discoveryBody(request) : undefined;
    if (endpoint === "investigations/candidates" && body && typeof body === "object" && "observation_id" in body && body.observation_id != null) {
      if (typeof body.observation_id !== "string" || !new RegExp(`^${uuid}$`).test(body.observation_id)) throw new Response("Choose a valid observation.", { status: 422 });
      const owned = await databaseQuery("SELECT id FROM jobs WHERE id = $1 AND user_id = $2", [body.observation_id, user.id]);
      if (!owned.rows.length) throw new Response("Observation not found.", { status: 404 });
    }
    const origin = ((process.env.EXOPLANET_WORLD_WORKER_URL ?? process.env.EXORELAY_WORKER_URL) ?? "http://127.0.0.1:8001").replace(/\/$/, "");
    const url = new URL(`${origin}/discovery/${encodeURIComponent(user.id)}/${endpoint}`);
    const query = new URL(request.url).searchParams;
    for (const key of ["name", "tic", "sector", "source", "page", "summary", "view", "tag", "hidden", "review", "group", "scope", "after", "reach", "unobserved", "campaign"]) if (query.has(key)) url.searchParams.set(key, query.get(key)!);
    const response = await fetch(url, { method: request.method, headers: { Authorization: `Bearer ${(process.env.EXOPLANET_WORLD_WORKER_TOKEN ?? process.env.EXORELAY_WORKER_TOKEN) ?? ""}`, "Content-Type": "application/json" },
      body: request.method === "POST" ? JSON.stringify(body) : undefined, cache: "no-store", signal: AbortSignal.timeout(endpoint === "catalog" ? 120_000 : 30_000) });
    const headers = new Headers({ "Cache-Control": "private, no-store", "Content-Type": response.headers.get("Content-Type") ?? "application/json", "X-Content-Type-Options": "nosniff" });
    if (response.headers.has("Content-Disposition")) headers.set("Content-Disposition", response.headers.get("Content-Disposition")!);
    if (!response.ok) {
      if (response.headers.has("Retry-After")) headers.set("Retry-After", response.headers.get("Retry-After")!);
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
