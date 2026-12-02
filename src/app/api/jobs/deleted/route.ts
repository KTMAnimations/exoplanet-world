import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { jsonBody } from "@/lib/request-body";
import { assertSameOrigin, requireUser } from "@/lib/session";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Which of a browser's saved observations this account deleted. Only a recorded deletion counts:
 * a run that is merely absent from the account may be one the browser has not saved to it yet. */
export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const body = await jsonBody(request) as { ids?: unknown };
    const ids = Array.isArray(body.ids) ? [...new Set(body.ids.filter((id): id is string => typeof id === "string" && UUID.test(id)))].slice(0, 200) : [];
    if (!ids.length) return NextResponse.json({ deleted: [] });
    const result = await query<{ job_id: string }>(`SELECT t.job_id FROM local_job_tombstones t
      WHERE t.user_id = $1 AND t.job_id = ANY($2::uuid[]) AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.id = t.job_id)`, [user.id, ids]);
    return NextResponse.json({ deleted: result.rows.map(row => row.job_id) }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not check deleted observations." }, { status: 500 });
  }
}
