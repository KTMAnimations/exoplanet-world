import { NextResponse } from "next/server";
import { clearAavsoSession } from "@/lib/aavso-session";
import { clearRomanAccess } from "@/lib/roman-access";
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
    //renew login cookie on every visit
    if (user) await refreshSession(response);
    return response;
  } catch {
    return NextResponse.json({ user: null });
  }
}

export async function DELETE(request: Request) {
  try {
    assertSameOrigin(request);
    //sign out keeps stored aavso credentials
    await deleteCurrentSession();
    const response = NextResponse.json({ ok: true });
    clearSession(response);
    clearAavsoSession(response);
    clearRomanAccess(response);
    return response;
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not sign out." }, { status: 500 });
  }
}
