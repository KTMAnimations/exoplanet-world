import { NextResponse } from "next/server";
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
    await deleteCurrentSession();
    const response = NextResponse.json({ ok: true });
    clearSession(response);
    return response;
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not sign out." }, { status: 500 });
  }
}
