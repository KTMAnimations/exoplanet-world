import { assertSameOrigin } from "@/lib/session";
import { discoveryBody, discoveryError, requireDiscovery } from "@/lib/discovery-access";
import { automaticBody, automaticEndpoint, BROWSER_CONTRIBUTOR, forwardAutomatic } from "@/lib/asteroid-automatic";

export const dynamic = "force-dynamic";
const uuid = "[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}";
const track = "[a-f0-9]{20}";

async function proxy(request: Request, context: { params: Promise<{ path: string[] }> }) {
  try {
    if (request.method !== "GET") assertSameOrigin(request);
    const user = await requireDiscovery("Asteroids");
    const parts = (await context.params).path;
    if (parts[0] === "auto") return await automatic(request, user.id, parts);
    const endpoint = parts.join("/");
    const allowed = request.method === "GET"
      ? new RegExp(`^(catalog|history|findings|runs|measurer|reports|reports/batches/[a-f0-9]{12}/ades|objects(/(known|track|flag)-[A-Za-z0-9_.-]{1,60})?|jobs|jobs/${uuid}(/export|/tracks/${track}/frames/[0-9]{1,2}(/pixels)?|/ztf/(measurements|[A-Za-z0-9_]{1,60}/preview)|/device/${track}/(packet|preliminary|targets|(files|sources|known)/[0-9]{1,2}|previews/[0-9]{1,2}(/pixels)?))?)$`)
      : request.method === "POST" ? new RegExp(`^(measurer|reports/(approve|check|batches(/[a-f0-9]{12})?)|runs/[a-f0-9]{32}/open|jobs(/${uuid}(/tracks/${track}/(review|images|followup)|/ztf/(finish|[A-Za-z0-9_]{1,60}/(measure|skip))|/device/${track}/(run|preliminary(/result)?|result|failure|flags(/${track}/result)?))?)?)$`)
        : new RegExp(`^jobs/${uuid}$`);
    if (!allowed.test(endpoint)) return new Response("Not found.", { status: 404 });
    let body = request.method === "POST" ? await discoveryBody(request, endpoint.endsWith('/result') ? 24 * 1024 * 1024 : endpoint.endsWith('/failure') ? 256 * 1024 : 4096) : undefined;
    if (request.method === "POST" && (endpoint.endsWith("/review") || endpoint.endsWith("/flags") || endpoint.endsWith("/ztf/finish") || endpoint === "measurer")) {
      const code = user.observerCode?.trim().toUpperCase();
      if (!code || !/^[A-Z0-9]{1,10}$/.test(code)) {
        return Response.json({ error: "Connect your AAVSO observer code before classifying." }, { status: 422 });
      }
      // Identity comes only from the authenticated session, never from the browser.
      body = endpoint === "measurer" ? { name: body?.name, consent: body?.consent, observer_code: code }
        : endpoint.endsWith("/ztf/finish") ? { observer_code: code, reviewer_id: user.id }
        : { decision: body?.decision, ...(endpoint.endsWith('/flags') ? { marks: body?.marks, excluded_frames: body?.excluded_frames, reanalyze: body?.reanalyze, target: body?.target } : {}), observer_code: code, reviewer_id: user.id };
    }
    const origin = (process.env.EXOPLANET_WORLD_WORKER_URL ?? process.env.EXORELAY_WORKER_URL ?? "http://127.0.0.1:8001").replace(/\/$/, "");
    const response = await fetch(`${origin}/asteroids/${encodeURIComponent(user.id)}/${endpoint}`, {
      method: request.method, headers: {
        Authorization: `Bearer ${process.env.EXOPLANET_WORLD_WORKER_TOKEN ?? process.env.EXORELAY_WORKER_TOKEN ?? ""}`,
        "Content-Type": "application/json",
      }, body: body === undefined ? undefined : JSON.stringify(body), cache: "no-store", signal: AbortSignal.timeout(endpoint.includes('/device/') ? 120_000 : 30_000),
    });
    const headers = new Headers({ "Cache-Control": "private, no-store", "Content-Type": response.headers.get("Content-Type") ?? "application/json", "X-Content-Type-Options": "nosniff" });
    if (response.headers.has("Content-Disposition")) headers.set("Content-Disposition", response.headers.get("Content-Disposition")!);
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      return Response.json({ error: typeof data?.detail === "string" ? data.detail : "The asteroid request failed. Retry your saved sequence." }, { status: response.status, headers });
    }
    return new Response(response.body, { status: response.status, headers });
  } catch (error) { return discoveryError(error); }
}

/** Automatic search from this browser. The account summary is `auto/route.ts`. */
async function automatic(request: Request, owner: string, parts: string[]) {
  const key = parts[1] ?? "", endpoint = automaticEndpoint(parts.slice(2), request.method);
  if (!BROWSER_CONTRIBUTOR.test(key) || !endpoint) return new Response("Not found.", { status: 404 });
  const body = request.method === "POST" ? automaticBody(endpoint.suffix, await discoveryBody(request, endpoint.limit), "browser") : undefined;
  return forwardAutomatic(request, owner, `auto/${key}/${endpoint.suffix}`, endpoint, body);
}

export const GET = proxy;
export const POST = proxy;
export const DELETE = proxy;
