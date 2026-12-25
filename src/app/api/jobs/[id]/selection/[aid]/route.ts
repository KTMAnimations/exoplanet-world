import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { referenceAid } from "@/lib/worker";
import { getAccountAstrometryKey } from "@/lib/account-astrometry";
import { catalogHost, type PlateSolverName } from "@/lib/reference-aids";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
type Context = { params: Promise<{ id: string; aid: string }> };

async function handle(request: Request, context: Context, method: "GET" | "POST" | "DELETE") {
  try {
    if (method !== "GET") assertSameOrigin(request);
    const user = await requireUser();
    const { id, aid } = await context.params;
    if ((aid !== "target-check" && aid !== "calibrate" && aid !== "solve" && aid !== "suggestions" && aid !== "catalog") || (["target-check", "calibrate", "catalog"].includes(aid) && method !== "POST") || (aid === "suggestions" && method === "DELETE")) {
      throw new Response("Image action not found.", { status: 404 });
    }
    if (!/^[a-f0-9-]{36}$/i.test(id)) throw new Response("Observation not found.", { status: 404 });
    const result = await query<{ state: string; execution?: { kind: string } }>("SELECT state, execution FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!result.rows[0]) throw new Response("Observation not found.", { status: 404 });
    if (result.rows[0].execution?.kind === "local") throw new Response("Analyze this observation in the browser where it runs.", { status: 409 });
    if (result.rows[0].state !== "ready") throw new Response("Identify stars before starting EXOTIC.", { status: 409 });
    let body: { reference_file: string; revision: string; calibrated?: boolean; api_key?: string; planet_name?: string;
      solver?: PlateSolverName; force?: boolean; target?: [number, number]; filter_name?: string; method?: string; spread_frames?: boolean };
    if (method === "POST") {
      if (Number(request.headers.get("content-length") ?? 0) > 2000) throw new Response("Request is too large.", { status: 413 });
      const raw = await request.text();
      if (raw.length > 2000) throw new Response("Request is too large.", { status: 413 });
      let input;
      try { input = JSON.parse(raw); } catch { throw new Response("Invalid image action.", { status: 422 }); }
      if (typeof input?.reference_file !== "string" || !input.reference_file || input.reference_file.length > 260
        || typeof input.revision !== "string" || !/^[a-f0-9]{64}$/.test(input.revision)) {
        throw new Response("Invalid reference image. Refresh the observation and select the frame again.", { status: 422 });
      }
      if (typeof input.calibrated !== "boolean") {
        throw new Response("Invalid calibration choice. Refresh the observation and try again.", { status: 422 });
      }
      if (input.api_key !== undefined && (typeof input.api_key !== "string" || !/^[A-Za-z0-9_-]{8,128}$/.test(input.api_key))) {
        throw new Response("Invalid Astrometry.net API key format.", { status: 422 });
      }
      body = { reference_file: input.reference_file, revision: input.revision, calibrated: input.calibrated,
        ...(input.api_key ? { api_key: input.api_key } : {}) };
      if (aid === "target-check") {
        if (!Array.isArray(input.target) || input.target.length !== 2 || !input.target.every((value: unknown) => typeof value === "number" && Number.isSafeInteger(value) && value >= 0)) {
          throw new Response("Select target coordinates inside the reference image.", { status: 422 });
        }
        body.target = input.target;
      }
      if (aid === "solve" || aid === "suggestions" || aid === "catalog") {
        if (typeof input.planet_name !== "string" || !catalogHost(input.planet_name)) {
          throw new Response("Confirm the full planet name before loading catalog guides.", { status: 422 });
        }
        body.planet_name = input.planet_name.trim();
        if (aid === "solve" && input.solver !== undefined && !["auto", "astrometry.net", "astap", "local-astrometry.net"].includes(input.solver)) {
          throw new Response("Choose a supported plate solver.", { status: 422 });
        }
        if (aid === "solve") {
          if (input.force !== undefined && typeof input.force !== "boolean") throw new Response("Invalid solve retry choice.", { status: 422 });
          body.solver = input.solver ?? "auto";
          body.force = input.force ?? false;
        }
        if (aid === "suggestions") {
          if (!Array.isArray(input.target) || input.target.length !== 2 || !input.target.every((value: unknown) => typeof value === "number" && Number.isSafeInteger(value) && value >= 0)
            || typeof input.filter_name !== "string" || !input.filter_name.trim() || input.filter_name.length > 80
            || !["hybrid", "aavso", "gaia"].includes(input.method)) throw new Response("Choose a target, filter and suggestion method.", { status: 422 });
          body.target = input.target; body.filter_name = input.filter_name; body.method = input.method;
          if (input.spread_frames === true) body.spread_frames = true;
        }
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
      if (aid === "suggestions") {
        const x = search.get("target_x") ?? "", y = search.get("target_y") ?? "";
        const filter = search.get("filter_name") ?? "", suggestionMethod = search.get("method") ?? "hybrid";
        const calibration = search.get("calibrated") ?? "false";
        if (!/^\d{1,8}$/.test(x) || !/^\d{1,8}$/.test(y) || !filter.trim() || filter.length > 80
          || !["hybrid", "aavso", "gaia"].includes(suggestionMethod) || !["true", "false"].includes(calibration)) {
          throw new Response("Choose a target, filter and suggestion method.", { status: 422 });
        }
        body.target = [Number(x), Number(y)]; body.filter_name = filter; body.method = suggestionMethod; body.calibrated = calibration === "true";
        if (search.get("spread_frames") === "true") body.spread_frames = true;
      }
    }
    let accountKey: string | null = null;
    if (aid === "solve" && method === "POST" && ["auto", "astrometry.net"].includes(body.solver as string)) {
      try { accountKey = await getAccountAstrometryKey(user.id); }
      catch {
        if (body.solver !== "auto") throw new Response("Could not read your Astrometry.net key. Save it again in your account settings.", { status: 422 });
        // Automatic solving can still start with the local solver.
      }
    }
    if (aid === "solve" && method === "POST" && accountKey) body.api_key = accountKey;
    const payload = await referenceAid(id, aid, method, body);
    if (aid === "solve" && accountKey) { payload.configured = true; payload.nova_configured = true; }
    if (aid === "solve" && method === "GET") {
      try {
        if (await getAccountAstrometryKey(user.id)) { payload.configured = true; payload.nova_configured = true; }
      } catch { /* Saved credentials must not block local solver status. */ }
    }
    return NextResponse.json(payload, { status: aid === "target-check" && payload?.retry === true ? 409 : 200,
      headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not prepare this image. Try again; manual selection still works." }, { status: 502 });
  }
}

export const GET = (request: Request, context: Context) => handle(request, context, "GET");
export const POST = (request: Request, context: Context) => handle(request, context, "POST");
export const DELETE = (request: Request, context: Context) => handle(request, context, "DELETE");
