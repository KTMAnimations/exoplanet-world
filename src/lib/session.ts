import { createHash, randomBytes } from "node:crypto";
import { cookies, headers } from "next/headers";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { recordActivity } from "@/lib/sign-in-audit";

const COOKIE_NAME = "exoplanet_world_session";
const LEGACY_COOKIE_NAME = "exorelay_session";
// Logins do not expire: a session stays valid on the server until the person
// signs out. Browsers cap a cookie's own lifetime (~400 days), so the cookie is
// set to that ceiling and refreshed on each visit to keep active users signed in
// indefinitely. deleteCurrentSession (sign-out) is the only thing that ends one.
const COOKIE_SECONDS = 60 * 60 * 24 * 400;

export type SessionUser = {
  id: string;
  email: string;
  displayName: string | null;
  observerCode: string | null;
  aavsoProfile: unknown;
};

type SessionRow = {
  id: string;
  email: string;
  display_name: string | null;
  observer_code: string | null;
  aavso_profile: unknown;
};

export function hashSessionToken(token: string) {
  return createHash("sha256").update(token).digest("hex");
}

export async function currentUser(): Promise<SessionUser | null> {
  const jar = await cookies();
  const token = jar.get(COOKIE_NAME)?.value ?? jar.get(LEGACY_COOKIE_NAME)?.value;
  if (!token) return null;
  const result = await query<SessionRow>(
    `SELECT u.id, u.email, u.display_name, a.observer_code, u.aavso_profile
       FROM sessions s
       JOIN users u ON u.id = s.user_id
       JOIN aavso_accounts a ON a.user_id = u.id
      WHERE s.token_hash = $1`,
    [hashSessionToken(token)],
  );
  const row = result.rows[0];
  if (!row) return null;
  if (row.observer_code) await recordActivity(await headers(), row.observer_code).catch(() => console.error("Could not save address history."));
  return {
    id: row.id,
    email: row.email,
    displayName: row.display_name,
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
  // expires_at is retained for schema compatibility but no longer gates sign-in;
  // a far-future value keeps the column meaningful without expiring the login.
  await query(
    `INSERT INTO sessions (token_hash, user_id, expires_at)
     VALUES ($1, $2, now() + interval '1000 years')`,
    [hashSessionToken(token), userId],
  );
  return token;
}

export function attachSession(response: NextResponse, token: string) {
  response.cookies.set(LEGACY_COOKIE_NAME, "", {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production" && process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://"),
    maxAge: 0,
    path: "/",
  });
  response.cookies.set(COOKIE_NAME, token, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production" && process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://"),
    maxAge: COOKIE_SECONDS,
    path: "/",
    priority: "high",
  });
}

/** Slide the login cookie forward on each visit so an active session never lapses. */
export async function refreshSession(response: NextResponse) {
  const jar = await cookies();
  const token = jar.get(COOKIE_NAME)?.value ?? jar.get(LEGACY_COOKIE_NAME)?.value;
  if (token) attachSession(response, token);
}

export function clearSession(response: NextResponse) {
  for (const name of [LEGACY_COOKIE_NAME, COOKIE_NAME]) response.cookies.set(name, "", {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production" && process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://"),
    maxAge: 0,
    path: "/",
  });
}

export function assertSameOrigin(request: Request) {
  const origin = request.headers.get("origin");
  const expected = new URL(process.env.NEXT_PUBLIC_APP_URL ?? request.url).origin;
  if (!origin || origin !== expected) {
    throw new Response("Cross-origin request rejected.", { status: 403 });
  }
}

export async function deleteCurrentSession() {
  const jar = await cookies();
  const token = jar.get(COOKIE_NAME)?.value ?? jar.get(LEGACY_COOKIE_NAME)?.value;
  if (token) await query("DELETE FROM sessions WHERE token_hash = $1", [hashSessionToken(token)]);
}
