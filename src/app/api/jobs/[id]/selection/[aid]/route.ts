import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { referenceAid } from "@/lib/worker";
import { getAccountAstrometryKey } from "@/lib/account-astrometry";
import { catalogHost } from "@/lib/reference-aids";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
type Context = { params: Promise<{ id: string; aid: string }> };

async function handle(request: Request, context: Context, method: "GET" | "POST" | "DELETE") {
  try {
    if (method !== "GET") assertSameOrigin(request);
    const user = await requireUser();
    const { id, aid } = await context.params;
    if ((aid !== "calibrate" && aid !== "solve") || (aid === "calibrate" && method !== "POST")) {
      throw new Response("Image action not found.", { status: 404 });
    }
    if (!/^[a-f0-9-]{36}$/i.test(id)) throw new Response("Observation not found.", { status: 404 });
    const result = await query<{ state: string }>("SELECT state FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!result.rows[0]) throw new Response("Observation not found.", { status: 404 });
    if (result.rows[0].state !== "ready") throw new Response("Identify stars before starting EXOTIC.", { status: 409 });
    let body: { reference_file: string; revision: string; calibrated?: boolean; api_key?: string; planet_name?: string };
    if (method === "POST") {
      if (Number(request.headers.get("content-length") ?? 0) > 2000) throw new Response("Request is too large.", { status: 413 });
      const raw = await request.text();
      if (raw.length > 2000) throw new Response("Request is too large.", { status: 413 });
      let input;
      try { input = JSON.parse(raw); } catch { throw new Response("Invalid image action.", { status: 422 }); }
      if (typeof input?.reference_file !== "string" || !input.reference_file || input.reference_file.length > 260
        || typeof input.revision !== "string" || !/^[a-f0-9]{64}$/.test(input.revision)
        || typeof input.calibrated !== "boolean"
        || (input.api_key !== undefined && (typeof input.api_key !== "string" || !/^[A-Za-z0-9_-]{8,128}$/.test(input.api_key)))) {
        throw new Response("Invalid reference image or API key.", { status: 422 });
      }
      body = { reference_file: input.reference_file, revision: input.revision, calibrated: input.calibrated,
        ...(input.api_key ? { api_key: input.api_key } : {}) };
      if (aid === "solve") {
        if (typeof input.planet_name !== "string" || !catalogHost(input.planet_name)) {
          throw new Response("Confirm the full planet name before loading catalog guides.", { status: 422 });
        }
        body.planet_name = input.planet_name.trim();
      }
    } else {
      const search = new URL(request.url).searchParams;
      const reference_file = search.get("reference_file") ?? "";
      const revision = search.get("revision") ?? "";
      if (!reference_file || reference_file.length > 260 || !/^[a-f0-9]{64}$/.test(revision)) {
        throw new Response("Invalid reference image.", { status: 422 });
      }
      body = { reference_file, revision };
      const planet_name = search.get("planet_name") ?? "";
      if (!catalogHost(planet_name)) throw new Response("Confirm the full planet name before loading catalog guides.", { status: 422 });
      body.planet_name = planet_name.trim();
    }
    const accountKey = aid === "solve" ? await getAccountAstrometryKey(user.id) : null;
    if (aid === "solve" && method === "POST" && accountKey) body.api_key = accountKey;
    const payload = await referenceAid(id, aid, method, body);
    if (aid === "solve" && accountKey) payload.configured = true;
    return NextResponse.json(payload, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not prepare this image. Try again; manual selection still works." }, { status: 502 });
  }
}

export const GET = (request: Request, context: Context) => handle(request, context, "GET");
export const POST = (request: Request, context: Context) => handle(request, context, "POST");
export const DELETE = (request: Request, context: Context) => handle(request, context, "DELETE");
