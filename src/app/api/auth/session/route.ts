import { NextResponse } from "next/server";
import { clearAavsoBrowser, disconnectAavsoBrowser } from "@/lib/aavso-browser";
import {
  assertSameOrigin,
  clearSession,
  currentUser,
  deleteCurrentSession,
} from "@/lib/session";

export const dynamic = "force-dynamic";

export async function GET() {
  try {
    return NextResponse.json({ user: await currentUser() });
  } catch {
    return NextResponse.json({ user: null });
  }
}

export async function DELETE(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await currentUser();
    if (user) await disconnectAavsoBrowser(user.id);
    await deleteCurrentSession();
    const response = NextResponse.json({ ok: true });
    clearSession(response);
    clearAavsoBrowser(response);
    return response;
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not sign out." }, { status: 500 });
  }
}
