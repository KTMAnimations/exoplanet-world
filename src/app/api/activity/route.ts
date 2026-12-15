import { appendActivity, parseActivity } from "@/lib/activity-log";
import { jsonBody } from "@/lib/request-body";
import { assertSameOrigin } from "@/lib/session";

export const runtime = "nodejs";

export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    const headers = request.headers;
    if (headers.get("dnt") === "1" || headers.get("sec-gpc") === "1"
      || /bot\b|crawler|spider|headless|preview|lighthouse|slurp/i.test(headers.get("user-agent") ?? "")) return new Response(null, { status: 204 });
    if (headers.get("content-type")?.split(";")[0] !== "application/json") return new Response(null, { status: 415 });
    const record = parseActivity(await jsonBody(request, 192));
    if (!record) return new Response(null, { status: 400 });
    return new Response(null, { status: await appendActivity(record) ? 204 : 429 });
  } catch (error) {
    if (error instanceof Response) return error;
    return new Response(null, { status: 503 });
  }
}
