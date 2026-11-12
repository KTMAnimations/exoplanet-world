import { NextResponse } from "next/server";
import { clearAavsoSession } from "@/lib/aavso-session";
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
    // Sign-out clears this browser's cookies and its session row only. The stored
    // AAVSO credentials stay on the server so the next person can sign in with a
    // different AAVSO account without wiping this one's saved login. Forgetting
    // credentials is the separate, explicit "disconnect" action.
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
