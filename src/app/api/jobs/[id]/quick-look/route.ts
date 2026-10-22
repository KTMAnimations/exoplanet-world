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
    const owned = await query<{ state: string }>("SELECT state FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    if (!owned.rows[0]) return NextResponse.json({ error: "Observation not found." }, { status: 404, headers });
    if (owned.rows[0].state !== "running") return NextResponse.json({ preview: null }, { headers });
    const file = join((process.env.EXOPLANET_WORLD_WORK_ROOT ?? process.env.EXORELAY_WORK_ROOT) ?? join(process.cwd(), "runtime", "work"), id, "quick-look.json");
    try {
      if ((await stat(/* turbopackIgnore: true */ file)).size > 4 * 1024 * 1024) return NextResponse.json({ preview: null }, { headers });
      const preview = parseQuickLook(JSON.parse(await readFile(/* turbopackIgnore: true */ file, "utf8")));
      return NextResponse.json({ preview }, { headers });
    } catch {
      // The preview is optional and is atomically replaced by the worker.
      return NextResponse.json({ preview: null }, { headers });
    }
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Preview temporarily unavailable." }, { status: 503, headers });
  }
}
