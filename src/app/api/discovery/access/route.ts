import { NextResponse } from "next/server";
import { currentUser, requireUser, assertSameOrigin } from "@/lib/session";
import { discoveryAccess, discoveryBody, discoveryCookie, discoveryError, unlockDiscovery } from "@/lib/discovery-access";
export const dynamic = "force-dynamic";
const headers = { "Cache-Control": "private, no-store" };
export async function GET() {
  try {
    const user = await currentUser();
    return NextResponse.json(user ? { signed_in: true, ...await discoveryAccess(user) } : { signed_in: false, unlocked: false }, { headers });
  } catch (error) { return discoveryError(error); }
}
export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const body = await discoveryBody(request);
    if (typeof body?.password !== "string") return NextResponse.json({ error: "Enter the discovery password." }, { status: 400, headers });
    const token = await unlockDiscovery(user, body.password);
    const response = NextResponse.json({ unlocked: true }, { headers });
    discoveryCookie(response, token);
    return response;
  } catch (error) { return discoveryError(error); }
}
export async function DELETE(request: Request) {
  try {
    assertSameOrigin(request);
    const response = NextResponse.json({ unlocked: false }, { headers });
    discoveryCookie(response, "");
    return response;
  } catch (error) { return discoveryError(error); }
}
