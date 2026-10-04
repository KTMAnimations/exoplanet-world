import { NextResponse } from "next/server";
import { aavsoBrowserSession, attachAavsoBrowser, browserRouteError, clearAavsoBrowser, disconnectAavsoBrowser } from "@/lib/aavso-browser";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { connectedBrowserRequest } from "@/lib/submission";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const user = await requireUser();
    const session = await aavsoBrowserSession(user.id);
    if (!session) return NextResponse.json({ error: "Connect your AAVSO browser." }, { status: 428 });
    const response = await connectedBrowserRequest(`/${session}?owner_id=${encodeURIComponent(user.id)}`, {}, 15_000);
    return NextResponse.json(await response.json(), { headers: { "Cache-Control": "no-store, private" } });
  } catch (error) {
    return browserRouteError(error);
  }
}

export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    if (Number(request.headers.get("content-length") ?? 0) > 16_384) return NextResponse.json({ error: "Browser request is too large." }, { status: 413 });
    const body = await request.json() as Record<string, unknown>;
    if (body.type === "connect") {
      const existing = await aavsoBrowserSession(user.id);
      if (existing && body.reset !== true) {
        try {
          await connectedBrowserRequest(`/${existing}?owner_id=${encodeURIComponent(user.id)}`, {}, 15_000);
          return NextResponse.json({ ready: true });
        } catch { /* Recreate expired sessions. */ }
      }
      const response = await connectedBrowserRequest("", {
        method: "POST",
        body: JSON.stringify({ owner_id: user.id, expected_code: user.observerCode, viewport_width: typeof body.viewportWidth === "number" ? body.viewportWidth : 1280 }),
      });
      const payload = await response.json() as { session: string };
      const result = NextResponse.json({ ready: true });
      attachAavsoBrowser(result, user.id, payload.session);
      return result;
    }
    const session = await aavsoBrowserSession(user.id);
    if (!session) return NextResponse.json({ error: "Connect your AAVSO browser." }, { status: 428 });
    const { type, x, y, text, key, delta_x, delta_y } = body;
    await connectedBrowserRequest(`/${session}/action`, {
      method: "POST",
      body: JSON.stringify({ owner_id: user.id, type, x, y, text, key, delta_x, delta_y }),
    });
    return NextResponse.json({ ok: true }, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    return browserRouteError(error);
  }
}

export async function DELETE(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    await disconnectAavsoBrowser(user.id);
    const response = NextResponse.json({ ok: true });
    clearAavsoBrowser(response);
    return response;
  } catch (error) {
    return browserRouteError(error);
  }
}
