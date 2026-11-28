import { NextResponse } from "next/server";
import { aavsoSession, attachAavsoSession, clearAavsoSession, connectionRouteError, disconnectAavso } from "@/lib/aavso-session";
import { query } from "@/lib/db";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { aavsoConnectionRequest } from "@/lib/submission";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Profile = { observerCode: string; observer: unknown; equipment: unknown; setup: unknown };
type ConnectionStatus = { state: "connecting" | "verification" | "connected" | "failed"; connected: boolean; percent: number; message: string; errorCode?: string; profile?: Profile };
const noStore = { "Cache-Control": "no-store, private" };

export async function GET(request: Request) {
  try {
    const user = await requireUser();
    const preload = new URL(request.url).searchParams.get("preload") === "1";
    const session = await aavsoSession(user.id);
    const resume = async () => {
      if (preload || !user.observerCode) return NextResponse.json({ state: "disconnected", connected: false }, { headers: noStore });
      const restored = await aavsoConnectionRequest("/resume", { method: "POST", body: JSON.stringify({ owner_id: user.id, user_id: user.id, observer_code: user.observerCode }) });
      const { session: restoredSession, ...status } = await restored.json();
      if (!/^[a-zA-Z0-9_-]{40,100}$/.test(restoredSession)) throw new Error("Invalid session handle");
      const result = NextResponse.json(status, { headers: noStore });
      attachAavsoSession(result, user.id, restoredSession);
      return result;
    };
    if (!session) return await resume();
    let response;
    try { response = await aavsoConnectionRequest(`/${session}?owner_id=${encodeURIComponent(user.id)}${preload ? "&preload=true" : ""}`, {}, 10_000); }
    catch (error) { if (error instanceof Response && error.status === 428) return await resume(); throw error; }
    const { profile, ...status } = await response.json() as ConnectionStatus;
    if (status.state === "connected" && profile) {
      if (!/^[A-Z0-9-]{2,16}$/.test(profile.observerCode)) throw new Error("Invalid observer code");
      if (profile.observerCode !== user.observerCode) throw new Response("Sign out to use a different AAVSO account.", { status: 409 });
      if (preload) return NextResponse.json({ connected: true, observerCode: profile.observerCode }, { headers: noStore });
      const saved = { observer: profile.observer, equipment: profile.equipment, setup: profile.setup, verifiedAt: new Date().toISOString() };
      await query("UPDATE users SET observer_code = $2, aavso_profile = $3::jsonb, updated_at = now() WHERE id = $1", [user.id, profile.observerCode, JSON.stringify(saved)]);
      return NextResponse.json({ ...status, observerCode: profile.observerCode, setup: profile.setup }, { headers: noStore });
    }
    return NextResponse.json(preload ? { connected:false } : status, { headers: noStore });
  } catch (error) {
    return connectionRouteError(error);
  }
}

export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    if (Number(request.headers.get("content-length") ?? 0) > 8_192) return NextResponse.json({ error: "Sign-in request is too large." }, { status: 413 });
    const text = await request.text();
    if (Buffer.byteLength(text) > 8_192) return NextResponse.json({ error: "Sign-in request is too large." }, { status: 413 });
    const body = JSON.parse(text) as Record<string, unknown>;
    if (!body || typeof body !== "object" || Array.isArray(body)) return NextResponse.json({ error: "Invalid sign-in request." }, { status: 400 });
    let jobId: string | null = null;
    if (body.jobId !== undefined && body.jobId !== null) {
      if (typeof body.jobId !== "string" || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(body.jobId)) return NextResponse.json({ error: "Observation not found." }, { status: 404 });
      const job = await query<{ id: string }>("SELECT id FROM jobs WHERE id = $1 AND user_id = $2 AND state IN ('ready','succeeded')", [body.jobId, user.id]);
      if (!job.rows[0]) return NextResponse.json({ error: "Upload and inspect your ZIP first." }, { status: 404 });
      jobId = job.rows[0].id;
    }
    if (body.prepare === true) {
      const session = await aavsoSession(user.id);
      if (!session) return NextResponse.json({ error: "Sign in to AAVSO again." }, { status: 428 });
      const response = await aavsoConnectionRequest(`/${session}/prepare`, { method: "POST", body: JSON.stringify({ owner_id: user.id, job_id: jobId }) });
      return NextResponse.json(await response.json(), { status: 202, headers: noStore });
    }
    const username = typeof body.username === "string" ? body.username.trim() : "";
    const password = typeof body.password === "string" ? body.password : "";
    if (!username.includes("@") || /\s/.test(username) || username.length > 320 || !password || password.length > 1024) return NextResponse.json({ error: "Enter your AAVSO email and password." }, { status: 400 });
    const response = await aavsoConnectionRequest("", {
      method: "POST",
      body: JSON.stringify({ owner_id: user.id, expected_code: user.observerCode, username, password, job_id: jobId, remember_login: body.rememberLogin === true, create_account: body.createAccount === true && !user.observerCode }),
    });
    const { session, ...status } = await response.json() as ConnectionStatus & { session: string };
    if (!/^[a-zA-Z0-9_-]{40,100}$/.test(session)) throw new Error("Invalid session handle");
    const result = NextResponse.json(status, { status: 202, headers: noStore });
    attachAavsoSession(result, user.id, session);
    return result;
  } catch (error) {
    if (error instanceof SyntaxError) return NextResponse.json({ error: "Invalid sign-in request." }, { status: 400 });
    return connectionRouteError(error);
  }
}

export async function DELETE(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    await disconnectAavso(user.id);
    const response = NextResponse.json({ ok: true }, { headers: noStore });
    clearAavsoSession(response);
    return response;
  } catch (error) {
    return connectionRouteError(error);
  }
}
