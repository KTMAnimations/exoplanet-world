import { NextRequest, NextResponse } from "next/server";

export const dynamic = "force-dynamic";

const AAVSO_API = "https://apps.aavso.org/v2/api";

type AavsoPayload = Record<string, unknown> | unknown[] | string | null;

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
    const body = (await request.json()) as { token?: unknown };
    token = typeof body.token === "string" ? body.token.trim() : "";
  } catch {
    return NextResponse.json({ error: "Expected a JSON request." }, { status: 400 });
  }

  if (!token || token.length > 512) {
    return NextResponse.json({ error: "A valid token is required." }, { status: 400 });
  }

  const headers = {
    Authorization: `Token ${token}`,
    Accept: "application/json",
  };

  try {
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
          error: "AAVSO rejected the token.",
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

    return NextResponse.json({
      connected: true,
      observer,
      equipment,
    });
  } catch {
    return NextResponse.json(
      { error: "AAVSO could not be reached. Try again shortly." },
      { status: 502 },
    );
  }
}
