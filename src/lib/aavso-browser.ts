import "server-only";

import { createHmac, timingSafeEqual } from "node:crypto";
import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { connectedBrowserRequest } from "@/lib/submission";

const COOKIE = "exoplanet_aavso_browser";
const MAX_AGE = 12 * 60 * 60;

function sign(value: string) {
  const secret = process.env.EXORELAY_SESSION_SECRET;
  if (!secret || secret.length < 32) throw new Error("Session authentication is not configured.");
  return createHmac("sha256", secret).update(`aavso-browser:${value}`).digest("base64url");
}

export async function aavsoBrowserSession(userId: string) {
  const value = (await cookies()).get(COOKIE)?.value;
  if (!value) return null;
  const [payload, signature] = value.split(".");
  if (!payload || !signature) return null;
  const actual = Buffer.from(signature);
  const expected = Buffer.from(sign(payload));
  if (actual.length !== expected.length || !timingSafeEqual(actual, expected)) return null;
  try {
    const data = JSON.parse(Buffer.from(payload, "base64url").toString()) as { owner: string; session: string; expires: number };
    return data.owner === userId && data.expires > Date.now() && /^[a-zA-Z0-9_-]{40,100}$/.test(data.session) ? data.session : null;
  } catch {
    return null;
  }
}

export function attachAavsoBrowser(response: NextResponse, userId: string, session: string) {
  const payload = Buffer.from(JSON.stringify({ owner: userId, session, expires: Date.now() + MAX_AGE * 1000 })).toString("base64url");
  response.cookies.set(COOKIE, `${payload}.${sign(payload)}`, {
    httpOnly: true,
    sameSite: "strict",
    secure: process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://") ?? false,
    maxAge: MAX_AGE,
    path: "/",
  });
}

export function clearAavsoBrowser(response: NextResponse) {
  response.cookies.set(COOKIE, "", { httpOnly: true, sameSite: "strict", secure: process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://") ?? false, maxAge: 0, path: "/" });
}

export async function disconnectAavsoBrowser(userId: string) {
  const session = await aavsoBrowserSession(userId);
  if (session) await connectedBrowserRequest(`/${session}?owner_id=${encodeURIComponent(userId)}`, { method: "DELETE" }).catch(() => undefined);
}

export async function browserRouteError(error: unknown) {
  if (error instanceof Response) {
    return NextResponse.json({ error: await error.text() }, { status: error.status, headers: { "Cache-Control": "no-store" } });
  }
  return NextResponse.json({ error: "The connected AAVSO browser could not be reached. Try again." }, { status: 502, headers: { "Cache-Control": "no-store" } });
}
