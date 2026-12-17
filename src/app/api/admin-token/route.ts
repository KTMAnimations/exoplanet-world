import { createHash, timingSafeEqual } from "node:crypto";
import { NextResponse } from "next/server";
import { assertSameOrigin, requireUser } from "@/lib/session";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const headers = { "Cache-Control": "private, no-store" };

// Unlocks features that are still being tried out, such as auto mode. The token keeps them out of
// sight; it grants nothing an account cannot already do by hand. Set EXOPLANET_WORLD_ADMIN_TOKEN to change it.
const digest = (value: string) => createHash("sha256").update(value).digest();

export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    await requireUser();
    const raw = await request.text();
    if (raw.length > 1000) return NextResponse.json({ error: "Admin token not accepted." }, { status: 403, headers });
    const token = (JSON.parse(raw) as { token?: unknown } | null)?.token;
    const expected = process.env.EXOPLANET_WORLD_ADMIN_TOKEN || "admintoken";
    if (typeof token !== "string" || !timingSafeEqual(digest(token), digest(expected))) {
      return NextResponse.json({ error: "Admin token not accepted." }, { status: 403, headers });
    }
    return NextResponse.json({ unlocked: true }, { headers });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers });
    if (error instanceof SyntaxError) return NextResponse.json({ error: "Admin token not accepted." }, { status: 400, headers });
    return NextResponse.json({ error: "Could not check the admin token. Try again." }, { status: 502, headers });
  }
}
