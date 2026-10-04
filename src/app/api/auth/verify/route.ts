import { randomUUID } from "node:crypto";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import {
  assertSameOrigin,
  attachSession,
  codesMatch,
  createSession,
  hashLoginCode,
} from "@/lib/session";

export const runtime = "nodejs";

type CodeRow = { id: string; code_hash: string; attempts: number };
type UserRow = { id: string; email: string; observer_code: string | null; aavso_profile: unknown };

export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    const body = (await request.json()) as { email?: unknown; code?: unknown };
    const email = typeof body.email === "string" ? body.email.trim().toLowerCase() : "";
    const code = typeof body.code === "string" ? body.code.replace(/\D/g, "") : "";
    if (!/^\S+@\S+\.\S+$/.test(email) || !/^\d{6}$/.test(code)) {
      return NextResponse.json({ error: "Enter the six-digit code." }, { status: 400 });
    }

    const codeResult = await query<CodeRow>(
      `SELECT id, code_hash, attempts FROM auth_codes
        WHERE email = $1 AND consumed_at IS NULL AND expires_at > now() AND attempts < 5
        ORDER BY created_at DESC LIMIT 1`,
      [email],
    );
    const active = codeResult.rows[0];
    if (!active) return NextResponse.json({ error: "That code expired. Request a new one." }, { status: 401 });

    const match = codesMatch(active.code_hash, hashLoginCode(email, code));
    if (!match) {
      await query("UPDATE auth_codes SET attempts = attempts + 1 WHERE id = $1", [active.id]);
      return NextResponse.json({ error: "That code is not correct." }, { status: 401 });
    }

    const userResult = await query<UserRow>(
      `INSERT INTO users (id, email)
       VALUES ($1, $2)
       ON CONFLICT (email) DO UPDATE SET updated_at = now()
       RETURNING id, email, observer_code, aavso_profile`,
      [randomUUID(), email],
    );
    await query("UPDATE auth_codes SET consumed_at = now() WHERE id = $1", [active.id]);
    const user = userResult.rows[0];
    const token = await createSession(user.id);
    const response = NextResponse.json({
      user: {
        id: user.id,
        email: user.email,
        observerCode: user.observer_code,
        aavsoProfile: user.aavso_profile,
      },
    });
    attachSession(response, token);
    return response;
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not complete sign in." }, { status: 500 });
  }
}
