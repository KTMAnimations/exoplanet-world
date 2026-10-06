import { NextResponse } from "next/server";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { getAccountAstrometryKey, saveAccountAstrometryKey } from "@/lib/account-astrometry";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

async function handle(request: Request, method: "GET" | "PUT" | "DELETE") {
  try {
    if (method !== "GET") assertSameOrigin(request);
    const user = await requireUser();
    if (method === "PUT") {
      const raw = await request.text();
      if (raw.length > 300) return NextResponse.json({ error: "Invalid API key." }, { status: 422 });
      const body = JSON.parse(raw);
      if (typeof body?.api_key !== "string" || !/^[A-Za-z0-9_-]{8,128}$/.test(body.api_key.trim())) {
        return NextResponse.json({ error: "Enter a valid Astrometry.net API key." }, { status: 422 });
      }
      await saveAccountAstrometryKey(user.id, body.api_key.trim());
    } else if (method === "DELETE") await saveAccountAstrometryKey(user.id, null);
    return NextResponse.json({ configured: Boolean(await getAccountAstrometryKey(user.id)) }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    if (error instanceof SyntaxError) return NextResponse.json({ error: "Invalid API key." }, { status: 422 });
    return NextResponse.json({ error: "Could not update Astrometry.net account settings." }, { status: 502 });
  }
}
export const GET = (request: Request) => handle(request, "GET");
export const PUT = (request: Request) => handle(request, "PUT");
export const DELETE = (request: Request) => handle(request, "DELETE");
