import { readFile, stat } from "node:fs/promises";
import { join } from "node:path";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { requireUser } from "@/lib/session";
import { parseQuickLook } from "@/lib/quick-look";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const headers = { "Cache-Control": "private, no-store" };

export async function GET(_request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireUser();
    const { id } = await context.params;
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) {
      return NextResponse.json({ error: "Observation not found." }, { status: 404, headers });
    }
    const owned = await query<{ state: string; error: string | null }>("SELECT state, error FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!owned.rows[0]) return NextResponse.json({ error: "Observation not found." }, { status: 404, headers });
    //keep preliminary curve for failure page
    const { state, error } = owned.rows[0];
    const stoppedAtFit = state === "failed" && Boolean(error?.includes("predicted mid-transit is outside these frames"));
    if (state !== "running" && !stoppedAtFit) return NextResponse.json({ preview: null }, { headers });
    const folder = join((process.env.EXOPLANET_WORLD_WORK_ROOT ?? process.env.EXORELAY_WORK_ROOT) ?? join(process.cwd(), "runtime", "work"), id);
    //preliminary fit or growing aperture sums
    for (const name of state === "running" ? ["quick-look.json", "quick-look.registration.json"] : ["quick-look.json"]) {
      const file = join(folder, name);
      try {
        if ((await stat(/*stops turbopack tracing this path*/ file)).size > 4 * 1024 * 1024) continue;
        const preview = parseQuickLook(JSON.parse(await readFile(/*stops turbopack tracing this path*/ file, "utf8")));
        if (preview) return NextResponse.json({ preview }, { headers });
      } catch {
        //preview is optional and replaced atomically
      }
    }
    return NextResponse.json({ preview: null }, { headers });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Preview temporarily unavailable." }, { status: 503, headers });
  }
}
