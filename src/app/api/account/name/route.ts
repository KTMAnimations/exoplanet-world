import { NextResponse } from "next/server";
import { ACCOUNT_NAME_LIMIT, normalizeAccountName } from "@/lib/account-name";
import { query } from "@/lib/db";
import { assertSameOrigin, requireUser } from "@/lib/session";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const headers = { "Cache-Control": "private, no-store" };

export async function PUT(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const raw = await request.text();
    if (raw.length > 2000) return NextResponse.json({ error: "Name is too long." }, { status: 413, headers });
    const name = normalizeAccountName((JSON.parse(raw) as { name?: unknown } | null)?.name);
    if (!name) return NextResponse.json({ error: `Enter your name, up to ${ACCOUNT_NAME_LIMIT} characters.` }, { status: 422, headers });
    await query("UPDATE users SET display_name = $2, updated_at = now() WHERE id = $1", [user.id, name]);
    return NextResponse.json({ name }, { headers });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers });
    if (error instanceof SyntaxError) return NextResponse.json({ error: "Invalid name." }, { status: 400, headers });
    return NextResponse.json({ error: "Could not save your name. Try again." }, { status: 502, headers });
  }
}
