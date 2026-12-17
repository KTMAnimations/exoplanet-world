import "server-only";
import { createHmac, timingSafeEqual } from "node:crypto";
import { cookies } from "next/headers";
import type { NextResponse } from "next/server";

const COOKIE = "exoplanet_aavso_login";
type Login = { owner: string; session: string; expires: number; email?: string };
function mac(value: string) {
  const secret = (process.env.EXOPLANET_WORLD_SESSION_SECRET ?? process.env.EXORELAY_SESSION_SECRET);
  if (!secret || secret.length < 32) throw new Error("Session authentication is not configured.");
  return createHmac("sha256", secret).update(`aavso-login:${value}`).digest("hex");
}
export function loginOwner(username: string) {
  const value = mac(username.trim().toLowerCase());
  return `${value.slice(0, 8)}-${value.slice(8, 12)}-4${value.slice(13, 16)}-a${value.slice(17, 20)}-${value.slice(20, 32)}`;
}
export async function pendingLogin(): Promise<Login | null> {
  const value = (await cookies()).get(COOKIE)?.value;
  if (!value) return null;
  const [payload, signature] = value.split(".");
  if (!payload || !signature) return null;
  const actual = Buffer.from(signature);
  const expected = Buffer.from(mac(payload));
  if (actual.length !== expected.length || !timingSafeEqual(actual, expected)) return null;
  try {
    const login = JSON.parse(Buffer.from(payload, "base64url").toString()) as Login;
    if (!(login.expires > Date.now() && /^[a-f0-9-]{36}$/.test(login.owner) && /^[a-zA-Z0-9_-]{40,100}$/.test(login.session))) return null;
    // Only the email that produced this owner is saved with the account.
    return typeof login.email === "string" && loginOwner(login.email) === login.owner ? login : { ...login, email: undefined };
  } catch { return null; }
}
export function attachPendingLogin(response: NextResponse, owner: string, session: string, email?: string) {
  const payload = Buffer.from(JSON.stringify({ owner, session, expires: Date.now() + 1_200_000, email })).toString("base64url");
  response.cookies.set(COOKIE, `${payload}.${mac(payload)}`, { httpOnly: true, sameSite: "strict", secure: process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://") ?? false, maxAge: 1200, path: "/" });
}
export function clearPendingLogin(response: NextResponse) {
  response.cookies.set(COOKIE, "", { httpOnly: true, sameSite: "strict", secure: process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://") ?? false, maxAge: 0, path: "/" });
}
