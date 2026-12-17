import { randomUUID } from "node:crypto";
import { NextResponse } from "next/server";
import { attachPendingLogin, clearPendingLogin, loginOwner, pendingLogin } from "@/lib/aavso-login";
import { attachAavsoSession, connectionRouteError } from "@/lib/aavso-session";
import { query } from "@/lib/db";
import { assertSameOrigin, attachSession, createSession, deleteCurrentSession } from "@/lib/session";
import { recordSignIn } from "@/lib/sign-in-audit";
import { aavsoConnectionRequest } from "@/lib/submission";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const headers = { "Cache-Control": "no-store, private" };
type Profile = { observerCode: string; observer: unknown; equipment: unknown; setup: unknown };

export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    if (Number(request.headers.get("content-length") ?? 0) > 8192) return NextResponse.json({ error: "Sign-in request is too large." }, { status: 413, headers });
    const text = await request.text();
    if (Buffer.byteLength(text) > 8192) return NextResponse.json({ error: "Sign-in request is too large." }, { status: 413, headers });
    const body = JSON.parse(text);
    const username = typeof body?.username === "string" ? body.username.trim().toLowerCase() : "";
    const password = typeof body?.password === "string" ? body.password : "";
    if (!/^\S+@\S+\.\S+$/.test(username) || username.length > 320 || !password || password.length > 1024) return NextResponse.json({ error: "Enter your AAVSO email and password." }, { status: 400, headers });
    const owner = loginOwner(username);
    const service = await aavsoConnectionRequest("", { method: "POST", body: JSON.stringify({ owner_id: owner, username, password, remember_login: body.rememberLogin === true, create_account: body.createAccount === true }) });
    const { session, ...status } = await service.json();
    if (!/^[a-zA-Z0-9_-]{40,100}$/.test(session)) throw new Error("Invalid session handle");
    const response = NextResponse.json(status, { status: 202, headers });
    attachPendingLogin(response, owner, session, username);
    return response;
  } catch (error) {
    if (error instanceof SyntaxError) return NextResponse.json({ error: "Invalid sign-in request." }, { status: 400, headers });
    return connectionRouteError(error);
  }
}

export async function GET(request: Request) {
  try {
    const login = await pendingLogin();
    if (!login) return NextResponse.json({ state: "disconnected", connected: false }, { headers });
    const service = await aavsoConnectionRequest(`/${login.session}?owner_id=${login.owner}`, {}, 10_000);
    const { profile, ...status } = await service.json() as { state: string; connected: boolean; profile?: Profile };
    if (status.state !== "connected" || !profile) return NextResponse.json(status, { headers });
    const code = profile.observerCode;
    if (!/^[A-Z0-9-]{2,16}$/.test(code)) throw new Error("Invalid observer code");
    // The reviewed migration maps existing users; new accounts use an internal
    // placeholder in the legacy email column. Email never decides ownership.
    const created = await query<{ id: string }>(`INSERT INTO users (id, email, observer_code, aavso_profile)
      SELECT $1, $2, $3, $4::jsonb WHERE NOT EXISTS (SELECT 1 FROM aavso_accounts WHERE observer_code = $3) ON CONFLICT (email) DO NOTHING RETURNING id`,
      [randomUUID(), `${code.toLowerCase()}@aavso.account.invalid`, code, JSON.stringify(profile)]);
    await query(`INSERT INTO aavso_accounts (observer_code, user_id)
      SELECT $1, id FROM users WHERE email = $2
      ON CONFLICT (observer_code) DO NOTHING`, [code, `${code.toLowerCase()}@aavso.account.invalid`]);
    const result = await query<{ user_id: string }>("SELECT user_id FROM aavso_accounts WHERE observer_code = $1", [code]);
    const userId = result.rows[0].user_id;
    const saved = { observer: profile.observer, equipment: profile.equipment, setup: profile.setup, verifiedAt: new Date().toISOString() };
    await query("UPDATE users SET observer_code = $2, aavso_profile = $3::jsonb, aavso_email = COALESCE($4, aavso_email), updated_at = now() WHERE id = $1",
      [userId, code, JSON.stringify(saved), login.email ?? null]);
    await aavsoConnectionRequest(`/${login.session}/claim`, { method: "POST", body: JSON.stringify({ owner_id: login.owner, user_id: userId, observer_code: code }) });
    await deleteCurrentSession();
    const token = await createSession(userId);
    const response = NextResponse.json({ ...status, observerCode: code }, { headers });
    attachSession(response, token);
    attachAavsoSession(response, userId, login.session);
    clearPendingLogin(response);
    await recordSignIn(request.headers, code, created.rows[0]?.id === userId ? "signup" : "login")
      .catch(() => console.error("Could not save sign-in history."));
    return response;
  } catch (error) { return connectionRouteError(error); }
}

export async function DELETE(request: Request) {
  try {
    assertSameOrigin(request);
    const login = await pendingLogin();
    if (login) await aavsoConnectionRequest(`/${login.session}?owner_id=${login.owner}`, { method: "DELETE" });
    const response = NextResponse.json({ ok: true }, { headers });
    clearPendingLogin(response);
    return response;
  } catch (error) { return connectionRouteError(error); }
}
