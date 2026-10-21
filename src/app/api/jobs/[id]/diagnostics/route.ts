import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { workerAction } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
type Context = { params: Promise<{ id: string }> };

async function handle(request: Request, context: Context, method: "GET" | "POST") {
  try {
    if (method === "POST") assertSameOrigin(request);
    const user = await requireUser();
    const { id } = await context.params;
    if (!/^[a-f0-9-]{36}$/i.test(id)) throw new Response("Observation not found.", { status: 404 });
    const result = await query<{ state: string; execution?: { kind: string } }>("SELECT state, execution FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!result.rows[0]) throw new Response("Observation not found.", { status: 404 });
    if (result.rows[0].execution?.kind === "local") throw new Response("Analyze comparisons in this observation's browser or local workspace.", { status: 409 });
    if (result.rows[0].state !== "ready") throw new Response("Check comparisons before starting EXOTIC.", { status: 409 });
    if (Number(request.headers.get("content-length") ?? 0) > 160_000) throw new Response("Request too large.", { status: 413 });
    const raw = method === "GET" ? new URL(request.url).searchParams.get("selection") ?? "" : await request.text();
    if (raw.length > 160_000) throw new Response("Request too large.", { status: 413 });
    let body;
    try { body = JSON.parse(raw); } catch { throw new Response("Invalid comparison selection.", { status: 422 }); }
    const params = new URL(request.url).searchParams;
    const action = method === "POST" && params.get("stop") === "true" ? "diagnostics/stop" : method === "POST" && params.get("status") === "true" ? "diagnostics/status" : "diagnostics";
    const payload = await workerAction(id, action, method, body);
    return NextResponse.json(payload, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not check comparisons. Try again." }, { status: 502 });
  }
}

export const GET = (request: Request, context: Context) => handle(request, context, "GET");
export const POST = (request: Request, context: Context) => handle(request, context, "POST");
