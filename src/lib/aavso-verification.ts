import "server-only";
import { NextResponse } from "next/server";
import { pendingLogin } from "@/lib/aavso-login";
import { aavsoSession, connectionRouteError } from "@/lib/aavso-session";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { aavsoConnectionRequest } from "@/lib/submission";

const headers = { "Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff" };
async function owner(signIn: boolean) {
  if (signIn) {
    const login = await pendingLogin();
    if (!login) throw new Response("Sign in to AAVSO again.", { status: 428 });
    return { id: login.owner, session: login.session };
  }
  const user = await requireUser();
  const session = await aavsoSession(user.id);
  if (!session) throw new Response("Sign in to AAVSO again.", { status: 428 });
  return { id: user.id, session };
}
export async function verificationFrame(signIn: boolean) {
  try {
    const account = await owner(signIn);
    const response = await aavsoConnectionRequest(`/${account.session}/verification?owner_id=${account.id}`, {}, 15_000);
    return new Response(await response.arrayBuffer(), { headers: { ...headers, "Content-Type": "image/jpeg" } });
  } catch (error) { return connectionRouteError(error); }
}
export async function verificationAction(request: Request, signIn: boolean) {
  try {
    assertSameOrigin(request);
    const account = await owner(signIn);
    if (Number(request.headers.get("content-length") ?? 0) > 8192) return NextResponse.json({ error: "Verification input is too large." }, { status: 413, headers });
    const text = await request.text();
    if (Buffer.byteLength(text) > 8192) return NextResponse.json({ error: "Verification input is too large." }, { status: 413, headers });
    const body = JSON.parse(text);
    const response = await aavsoConnectionRequest(`/${account.session}/verification?owner_id=${account.id}`, { method: "POST", body: JSON.stringify(body) }, 15_000);
    return NextResponse.json(await response.json(), { headers });
  } catch (error) {
    if (error instanceof SyntaxError) return NextResponse.json({ error: "Invalid verification input." }, { status: 400, headers });
    return connectionRouteError(error);
  }
}
