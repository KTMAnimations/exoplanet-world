import { requireLocalDevice } from "@/lib/local-runner-server";
import { discoveryBody, discoveryError } from "@/lib/discovery-access";
import { AUTOMATIC_SLOTS, automaticBody, automaticEndpoint, forwardAutomatic } from "@/lib/asteroid-automatic";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 180;

/** Paired helpers search public fields as `device-<id>-<slot>` contributors of their own account. */
async function proxy(request: Request, context: { params: Promise<{ action: string[] }> }) {
  try {
    if ((process.env.EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED ?? process.env.EXORELAY_LOCAL_EXECUTION_ENABLED) !== "true") throw new Response("Local execution is unavailable.", { status: 503 });
    const device = await requireLocalDevice(request);
    const [scope, slot, ...rest] = (await context.params).action;
    const index = Number(slot);
    const endpoint = automaticEndpoint(rest, request.method);
    if (scope !== "slots" || !/^[0-9]{1,2}$/.test(slot ?? "") || index >= AUTOMATIC_SLOTS || !endpoint || !device.user_id) return new Response("Not found.", { status: 404 });
    if (request.method === "POST" && !request.headers.get("content-type")?.startsWith("application/json")) throw new Response("Send JSON.", { status: 415 });
    const body = request.method === "POST" ? automaticBody(endpoint.suffix, await discoveryBody(request, endpoint.limit), "native") : undefined;
    return await forwardAutomatic(request, device.user_id, `auto/device-${device.id}-${index}/${endpoint.suffix}`, endpoint, body);
  } catch (error) { return discoveryError(error); }
}

export const GET = proxy;
export const POST = proxy;
