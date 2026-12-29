import { jsonBody } from "@/lib/request-body";
import { romanAccessExpires } from "@/lib/roman-access";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { romanWorker } from "@/lib/worker";

export const runtime = "nodejs";

type Context = { params: Promise<{ path?: string[] }> };
const runId = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const resultId = /^[a-f0-9]{24}$/;
const plots = new Set(["overview", "events", "residuals", "pixels", "history", "field", "ogle"]);
const privateHeaders = {
  "Cache-Control": "private, no-store",
  "X-Content-Type-Options": "nosniff",
  "Cross-Origin-Resource-Policy": "same-origin",
};

function failure(status: number, error: string) {
  return Response.json({ error }, { status, headers: privateHeaders });
}

// Owner identity and authorization headers come from the session and server.
// Only the following resources may be requested through the worker gateway.
function resource(parts: string[], method: "GET" | "POST") {
  if (!parts.length) return "json";
  if (method === "POST" && parts.length === 1 && parts[0] === "inventory") return "json";
  if (!runId.test(parts[0])) return;
  if (parts.length === 1) return "json";
  if (parts.length === 2 && parts[1] === "export" && method === "GET") return "zip";
  if (parts[1] !== "results" || !resultId.test(parts[2] ?? "")) return;
  if (parts.length === 3) return "json";
  if (method !== "GET") return;
  if (parts.length === 4 && parts[3] === "export") return "zip";
  if (parts.length === 5 && parts[3] === "plot" && plots.has(parts[4])) return "png";
}

async function route(request: Request, context: Context, method: "GET" | "POST") {
  try {
    if (method === "POST") assertSameOrigin(request);
    const user = await requireUser();
    if (!(await romanAccessExpires())) {
      const denied = failure(403, "Enter the workspace password.");
      denied.headers.set("X-Roman-Locked", "1");
      return denied;
    }
    const { path = [] } = await context.params;
    const kind = resource(path, method);
    if (!kind) return failure(404, "Roman resource unavailable.");
    const query = new URLSearchParams();
    if (method === "GET" && (path.length === 1 || (kind === "zip" && path.length === 2))) {
      const params = new URL(request.url).searchParams;
      const keys = path.length === 1 ? ["filter", "q", "limit", "offset", "revision"] : ["revision"];
      for (const key of keys) {
        const value = params.get(key);
        if (value !== null) {
          if (value.length > 128) return failure(400, "Query value too long.");
          query.set(key, value);
        }
      }
    }
    const suffix = (path.length ? "/" + path.join("/") : "") + (query.size ? "?" + query : "");
    let body: string | undefined;
    if (method === "POST") {
      const input = await jsonBody(request, 10 * 1024 * 1024);
      if (!input || typeof input !== "object" || Array.isArray(input)) return failure(400, "Expected a JSON object.");
      body = JSON.stringify(input);
    }
    const response = await romanWorker(user.id, suffix, { method, body, signal: request.signal });
    if (!response.ok) {
      if (response.status === 401 || response.status === 403 || response.status >= 500) {
        await response.body?.cancel();
        if (response.status === 507) return failure(507, "Worker storage is low.");
        if (response.status === 503 && path[0] === "inventory") return failure(503, "MAST inventory is unavailable. Try again shortly.");
        return failure(502, "Roman processing is unavailable. Try again shortly.");
      }
      const data = await response.json().catch(() => ({}));
      const error = typeof data?.detail === "string" ? data.detail : "Invalid Roman request.";
      return failure(response.status, error);
    }
    const type = { json: "application/json", png: "image/png", zip: "application/zip" }[kind];
    if (response.headers.get("content-type")?.split(";")[0] !== type) {
      await response.body?.cancel();
      return failure(502, "Unexpected worker response.");
    }
    const headers = new Headers(privateHeaders);
    headers.set("Content-Type", type);
    if (kind === "zip") headers.set("Content-Disposition", 'attachment; filename="roman-' + (path[2] || path[0]) + '.zip"');
    return new Response(response.body, { status: response.status, headers });
  } catch (error) {
    if (error instanceof Response) return failure(error.status, await error.text());
    if (error instanceof Error && error.name === "TimeoutError") return failure(504, "The worker timed out.");
    return failure(502, "Roman processing is unavailable. Try again shortly.");
  }
}

export function GET(request: Request, context: Context) {
  return route(request, context, "GET");
}

export function POST(request: Request, context: Context) {
  return route(request, context, "POST");
}
