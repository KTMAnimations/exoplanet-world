import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { assertSameOrigin } from "@/lib/session";
import { MOONS_COOKIE, MOONS_SESSION_SECONDS, moonsRateLimit, moonsToken, verifyMoonsToken } from "@/lib/moons-security";
import { forwardMoons, moonsBody, moonsEndpoint, moonsError, moonsHeaders } from "@/lib/moons-proxy";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export const maxDuration = 120;

async function proxy(request: Request, context: { params: Promise<{ action: string[] }> }) {
  try {
    if (request.method !== "GET") assertSameOrigin(request);
    const parts = (await context.params).action;
    const contribution = parts[0] === "contribute", action = contribution ? parts.slice(1) : parts;
    const secret = process.env.EXOPLANET_WORLD_SESSION_SECRET ?? process.env.EXORELAY_SESSION_SECRET ?? "";
    if (secret.length < 32) return Response.json({ error: "Moons is starting. Retry shortly." }, { status: 503, headers: moonsHeaders });
    const address = request.headers.get("cf-connecting-ip") ?? request.headers.get("x-forwarded-for")?.split(",")[0] ?? "unavailable";
    if (!contribution) {
      moonsEndpoint(action, request.method);
      if (!moonsRateLimit(`public:${address}`, secret)) return Response.json({ error: "Retry shortly." }, { status: 429, headers: moonsHeaders });
      return await forwardMoons(request, action);
    }
    const jar = await cookies();
    let peer = verifyMoonsToken(jar.get(MOONS_COOKIE)?.value ?? "", secret);
    // Validate the route before accepting a body or issuing a capability.
    moonsEndpoint(action, request.method, peer ?? "00000000-0000-4000-8000-000000000001");
    const body = request.method === "POST" ? await moonsBody(request, action) : undefined;
    if (!peer && action.join("/") === "poll" && body?.action === "start") {
      if (!moonsRateLimit(address, secret, true)) return Response.json({ error: "Too many new sessions. Retry later." }, { status: 429, headers: moonsHeaders });
      peer = verifyMoonsToken(moonsToken(secret), secret)!;
    }
    if (!peer) return Response.json(action.join("/") === "status" ? { peer: { submitted: 0, current_submitted: 0, active: false }, recent: [], previous: [], assignments: [], poll_seconds: 10 } : { error: "Start contribution to request work." }, { status: action.join("/") === "status" ? 200 : 401, headers: moonsHeaders });
    if (!moonsRateLimit(peer, secret)) return Response.json({ error: "Retry shortly." }, { status: 429, headers: moonsHeaders });
    const forwarded = await forwardMoons(request, action, peer, body);
    if (action.join("/") === "poll" && forwarded.ok) {
      const result = new NextResponse(forwarded.body, { status: forwarded.status, headers: forwarded.headers });
      result.cookies.set(MOONS_COOKIE, moonsToken(secret, peer), { httpOnly: true, sameSite: "strict",
        secure: new URL(request.url).protocol === "https:" || process.env.NODE_ENV === "production" && process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://") === true,
        path: "/api/moons/contribute", maxAge: MOONS_SESSION_SECONDS });
      return result;
    }
    return forwarded;
  } catch (error) { return moonsError(error); }
}

export const GET = proxy;
export const POST = proxy;
