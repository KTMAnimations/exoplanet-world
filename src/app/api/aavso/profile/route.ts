import { NextRequest, NextResponse } from "next/server";
import { query } from "@/lib/db";
import { assertSameOrigin, requireUser } from "@/lib/session";

export const dynamic = "force-dynamic";

const AAVSO_API = "https://apps.aavso.org/v2/api";

type AavsoPayload = Record<string, unknown> | unknown[] | string | null;

function observerCode(payload: AavsoPayload): string | null {
  if (typeof payload === "string") {
    const value = payload.trim().toUpperCase();
    return /^[A-Z0-9-]{2,16}$/.test(value) ? value : null;
  }
  if (!payload || Array.isArray(payload)) return null;
  for (const key of ["obscode", "observer_code", "observerCode", "code"]) {
    const value = payload[key];
    if (typeof value === "string" && /^[A-Z0-9-]{2,16}$/.test(value.trim().toUpperCase())) {
      return value.trim().toUpperCase();
    }
  }
  for (const value of Object.values(payload)) {
    if (value && typeof value === "object") {
      const nested = observerCode(value as AavsoPayload);
      if (nested) return nested;
    }
  }
  return null;
}

async function readPayload(response: Response): Promise<AavsoPayload> {
  const contentType = response.headers.get("content-type") ?? "";
  if (contentType.includes("application/json")) {
    return response.json() as Promise<AavsoPayload>;
  }
  return response.text();
}

export async function POST(request: NextRequest) {
  let token = "";
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const body = (await request.json()) as { token?: unknown };
    token = typeof body.token === "string" ? body.token.trim() : "";
    if (!token || token.length > 512) {
      return NextResponse.json({ error: "A valid AAVSO API token is required." }, { status: 400 });
    }

    const headers = {
      Authorization: `Token ${token}`,
      Accept: "application/json",
    };

    const [observerResponse, equipmentResponse] = await Promise.all([
      fetch(`${AAVSO_API}/accounts/obscode`, {
        headers,
        cache: "no-store",
        signal: AbortSignal.timeout(10_000),
      }),
      fetch(`${AAVSO_API}/equipment`, {
        headers,
        cache: "no-store",
        signal: AbortSignal.timeout(10_000),
      }),
    ]);

    if (!observerResponse.ok || !equipmentResponse.ok) {
      return NextResponse.json(
        {
          error: "AAVSO rejected the API token.",
          observerStatus: observerResponse.status,
          equipmentStatus: equipmentResponse.status,
        },
        { status: observerResponse.status === 401 || equipmentResponse.status === 401 ? 401 : 502 },
      );
    }

    const [observer, equipment] = await Promise.all([
      readPayload(observerResponse),
      readPayload(equipmentResponse),
    ]);
    const code = observerCode(observer);
    if (!code) {
      return NextResponse.json(
        { error: "AAVSO did not return an observer code for this account." },
        { status: 409 },
      );
    }
    if (code !== user.observerCode) {
      return NextResponse.json({ error: "This token belongs to a different AAVSO account. Sign out to switch accounts." }, { status: 409 });
    }
    const profile = { observer, equipment, verifiedAt: new Date().toISOString() };
    await query(
      "UPDATE users SET observer_code = $2, aavso_profile = $3::jsonb, updated_at = now() WHERE id = $1",
      [user.id, code, JSON.stringify(profile)],
    );
    return NextResponse.json({ connected: true, observerCode: code, observer, equipment });
  } catch (error) {
    if (error instanceof Response) return error;
    if (error instanceof SyntaxError) {
      return NextResponse.json({ error: "Expected a JSON request." }, { status: 400 });
    }
    return NextResponse.json(
      { error: "AAVSO could not be reached. Try again shortly." },
      { status: 502 },
    );
  }
}
