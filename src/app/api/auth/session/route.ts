import { NextResponse } from "next/server";
import { clearAavsoSession, disconnectAavso } from "@/lib/aavso-session";
import {
  assertSameOrigin,
  clearSession,
  currentUser,
  deleteCurrentSession,
  refreshSession,
} from "@/lib/session";

export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const user = await currentUser();
    const response = NextResponse.json({ user });
    // Renew the login cookie on each visit so an active session never expires.
    if (user) await refreshSession(response);
    return response;
  } catch {
    return NextResponse.json({ user: null });
  }
}

export async function DELETE(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await currentUser();
    if (user) await disconnectAavso(user.id);
    await deleteCurrentSession();
    const response = NextResponse.json({ ok: true });
    clearSession(response);
    clearAavsoSession(response);
    return response;
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not sign out." }, { status: 500 });
  }
}
