import { createHash, createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";

const COOKIE_NAME = "exorelay_session";
const SESSION_SECONDS = 60 * 60 * 24 * 30;

export type SessionUser = {
  id: string;
  email: string;
  observerCode: string | null;
  aavsoProfile: unknown;
};

type SessionRow = {
  id: string;
  email: string;
  observer_code: string | null;
  aavso_profile: unknown;
};

function secret() {
  const value = process.env.EXORELAY_SESSION_SECRET;
  if (!value || value.length < 32) {
    throw new Error("EXORELAY_SESSION_SECRET must contain at least 32 characters.");
  }
  return value;
}

export function hashSessionToken(token: string) {
  return createHash("sha256").update(token).digest("hex");
}

export function hashLoginCode(email: string, code: string) {
  return createHmac("sha256", secret()).update(`${email}:${code}`).digest("hex");
}

export function codesMatch(left: string, right: string) {
  const a = Buffer.from(left, "hex");
  const b = Buffer.from(right, "hex");
  return a.length === b.length && timingSafeEqual(a, b);
}

export async function currentUser(): Promise<SessionUser | null> {
  const token = (await cookies()).get(COOKIE_NAME)?.value;
  if (!token) return null;
  const result = await query<SessionRow>(
    `SELECT u.id, u.email, u.observer_code, u.aavso_profile
       FROM sessions s
       JOIN users u ON u.id = s.user_id
      WHERE s.token_hash = $1 AND s.expires_at > now()`,
    [hashSessionToken(token)],
  );
  const row = result.rows[0];
  if (!row) return null;
  return {
    id: row.id,
    email: row.email,
    observerCode: row.observer_code,
    aavsoProfile: row.aavso_profile,
  };
}

export async function requireUser() {
  const user = await currentUser();
  if (!user) throw new Response("Authentication required.", { status: 401 });
  return user;
}

export async function createSession(userId: string) {
  const token = randomBytes(32).toString("base64url");
  await query(
    `INSERT INTO sessions (token_hash, user_id, expires_at)
     VALUES ($1, $2, now() + interval '30 days')`,
    [hashSessionToken(token), userId],
  );
  return token;
}

export function attachSession(response: NextResponse, token: string) {
  response.cookies.set(COOKIE_NAME, token, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production" && process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://"),
    maxAge: SESSION_SECONDS,
    path: "/",
    priority: "high",
  });
}

export function clearSession(response: NextResponse) {
  response.cookies.set(COOKIE_NAME, "", {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production" && process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://"),
    maxAge: 0,
    path: "/",
  });
}

export function assertSameOrigin(request: Request) {
  const origin = request.headers.get("origin");
  if (!origin) return;
  const expected = new URL(process.env.NEXT_PUBLIC_APP_URL ?? request.url).origin;
  if (origin !== expected && origin !== new URL(request.url).origin) {
    throw new Response("Cross-origin request rejected.", { status: 403 });
  }
}

export async function deleteCurrentSession() {
  const token = (await cookies()).get(COOKIE_NAME)?.value;
  if (token) await query("DELETE FROM sessions WHERE token_hash = $1", [hashSessionToken(token)]);
}
