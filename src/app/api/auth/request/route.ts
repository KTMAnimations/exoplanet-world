import { randomInt, randomUUID } from "node:crypto";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { assertSameOrigin, hashLoginCode } from "@/lib/session";

export const runtime = "nodejs";

function normalizeEmail(value: unknown) {
  if (typeof value !== "string") return null;
  const email = value.trim().toLowerCase();
  return /^\S+@\S+\.\S+$/.test(email) && email.length <= 254 ? email : null;
}

async function sendCode(email: string, code: string) {
  const apiKey = process.env.RESEND_API_KEY;
  const from = process.env.EXORELAY_EMAIL_FROM;
  if (!apiKey || !from) return false;
  const response = await fetch("https://api.resend.com/emails", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${apiKey}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      from,
      to: [email],
      subject: `${code} is your ExoRelay sign-in code`,
      text: `Your ExoRelay sign-in code is ${code}. It expires in 10 minutes.`,
    }),
    signal: AbortSignal.timeout(10_000),
  });
  if (!response.ok) throw new Error("Email provider rejected the sign-in message.");
  return true;
}

export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    const body = (await request.json()) as { email?: unknown };
    const email = normalizeEmail(body.email);
    if (!email) return NextResponse.json({ error: "Enter a valid email address." }, { status: 400 });

    const recent = await query<{ created_at: Date }>(
      `SELECT created_at FROM auth_codes
        WHERE email = $1 AND created_at > now() - interval '45 seconds'
        ORDER BY created_at DESC LIMIT 1`,
      [email],
    );
    if (recent.rows.length) {
      return NextResponse.json({ error: "A code was just sent. Wait a moment before requesting another." }, { status: 429 });
    }

    const code = randomInt(100_000, 1_000_000).toString();
    const codeId = randomUUID();
    await query(
      `INSERT INTO auth_codes (id, email, code_hash, expires_at)
       VALUES ($1, $2, $3, now() + interval '10 minutes')`,
      [codeId, email, hashLoginCode(email, code)],
    );

    const devLogin = process.env.EXORELAY_DEV_LOGIN === "true";
    let delivered = false;
    try {
      delivered = await sendCode(email, code);
    } catch (error) {
      await query("DELETE FROM auth_codes WHERE id = $1", [codeId]);
      throw error;
    }
    if (!delivered && !devLogin) {
      await query("DELETE FROM auth_codes WHERE id = $1", [codeId]);
      return NextResponse.json(
        { error: "Email delivery is not configured. Set RESEND_API_KEY or enable local login." },
        { status: 503 },
      );
    }
    return NextResponse.json({ sent: delivered, devCode: devLogin ? code : undefined });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json(
      { error: error instanceof Error ? error.message : "Could not create a sign-in code." },
      { status: 500 },
    );
  }
}
