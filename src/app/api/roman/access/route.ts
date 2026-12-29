import { NextResponse } from "next/server";
import { assertSameOrigin } from "@/lib/session";
import { jsonBody } from "@/lib/request-body";
import { clearRomanAccess, romanAccessExpires, unlockRoman } from "@/lib/roman-access";

export const runtime = "nodejs";
const headers = {
  "Cache-Control": "private, no-store",
  "Cross-Origin-Resource-Policy": "same-origin",
  "X-Robots-Tag": "noindex, nofollow",
  "X-Content-Type-Options": "nosniff",
};

function success() {
  return NextResponse.json({ ok: true }, { headers });
}

async function failure(error: unknown) {
  const res = error instanceof Response ? error : new Response("Private access is unavailable.", { status: 503 });
  const result = NextResponse.json({ error: await res.text() }, { status: res.status, headers });
  const retry = res.headers.get("retry-after");
  if (retry) result.headers.set("Retry-After", retry);
  return result;
}

export async function GET() {
  return (await romanAccessExpires()) ? success() : NextResponse.json({ ok: false }, { status: 403, headers });
}

export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    if (request.headers.get("content-type")?.split(";")[0].trim().toLowerCase() !== "application/json") {
      return failure(new Response("JSON required.", { status: 415 }));
    }
    const body = await jsonBody(request, 2048);
    if (typeof body?.password !== "string" || !body.password || body.password.length > 256) {
      return failure(new Response("Enter the password.", { status: 400 }));
    }
    const result = success();
    await unlockRoman(request, body.password, result);
    return result;
  } catch (error) {
    return failure(error);
  }
}

export async function DELETE(request: Request) {
  try {
    assertSameOrigin(request);
    const result = success();
    clearRomanAccess(result);
    return result;
  } catch (error) {
    return failure(error);
  }
}
