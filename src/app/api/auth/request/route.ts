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
      subject: `${code} is your Exoplanet World sign-in code`,
      text: `Your Exoplanet World sign-in code is ${code}. It expires in 10 minutes. If you did not request this code, you can ignore this email.`,
      html: `
        <div style="background:#f4f7f5;padding:32px 16px;font-family:Arial,sans-serif;color:#11191f">
          <div style="max-width:480px;margin:0 auto;background:#ffffff;border:1px solid #dfe6e2;border-radius:12px;padding:32px">
            <p style="margin:0 0 24px;color:#00875a;font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase">Exoplanet World</p>
            <h1 style="margin:0 0 12px;font-size:24px">Your sign-in code</h1>
            <p style="margin:0 0 22px;color:#59636f;font-size:14px;line-height:1.5">Enter this code in the Exoplanet World window. It expires in 10 minutes.</p>
            <p style="margin:0;padding:16px;background:#eef8f3;border-radius:8px;font-family:monospace;font-size:30px;font-weight:700;letter-spacing:.2em;text-align:center">${code}</p>
            <p style="margin:22px 0 0;color:#7a848c;font-size:12px;line-height:1.5">If you did not request this code, you can ignore this email.</p>
          </div>
        </div>`,
    }),
    signal: AbortSignal.timeout(10_000),
  });
  if (!response.ok) {
    const error = (await response.json().catch(() => null)) as { message?: unknown } | null;
    const message = typeof error?.message === "string" ? error.message : "";
    if (response.status === 403 && /testing emails|verify a domain/i.test(message)) {
      throw new Error("Email delivery is still in Resend test mode. Verify a sending domain before inviting users.");
    }
    throw new Error("Email provider rejected the sign-in message.");
  }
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
        { error: "Email sign-in is not configured on this deployment." },
        { status: 503 },
      );
    }
    if (!delivered && devLogin) {
      console.info(`[Exoplanet World development login] ${email}: ${code}`);
    }
    return NextResponse.json({ sent: delivered });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json(
      { error: error instanceof Error ? error.message : "Could not create a sign-in code." },
      { status: 500 },
    );
  }
}
