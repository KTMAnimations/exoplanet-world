import { requireLocalDevice } from "@/lib/local-runner-server";
import { forwardMoons, moonsBody, moonsError } from "@/lib/moons-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 120;

async function proxy(request: Request, context: { params: Promise<{ action: string[] }> }) {
  try {
    if ((process.env.EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED ?? process.env.EXORELAY_LOCAL_EXECUTION_ENABLED) !== "true") throw new Response("Local execution is unavailable.", { status: 503 });
    const device = await requireLocalDevice(request);
    const parts = (await context.params).action;
    return await forwardMoons(request, parts, device.id, request.method === "POST" ? await moonsBody(request, parts) : undefined);
  } catch (error) { return moonsError(error); }
}

export const GET = proxy;
export const POST = proxy;
