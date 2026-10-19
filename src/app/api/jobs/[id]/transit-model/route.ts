import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { requireUser } from "@/lib/session";
import { workerAction } from "@/lib/worker";
import { catalogHost } from "@/lib/reference-aids";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function GET(request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    if (!/^[a-f0-9-]{36}$/i.test(id)) throw new Response("Observation not found.", { status: 404 });
    const owned = await query("SELECT id FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!owned.rows.length) throw new Response("Observation not found.", { status: 404 });
    const params = new URL(request.url).searchParams;
    const planet = params.get("planet_name") ?? "";
    if (planet.length > 80 || !catalogHost(planet)) throw new Response("Confirm a full planet name first.", { status: 422 });
    return NextResponse.json(await workerAction(id, "transit-model", "GET", {
      planet_name: planet, refresh: params.get("refresh") === "true", catalog: params.get("catalog") !== "false",
    }), { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not load NASA geometry." }, { status: 502 });
  }
}
