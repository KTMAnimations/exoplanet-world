import { NextResponse } from "next/server";
import { publicTransitInputs } from "@/lib/gallery-server";
import { publishedTransitModel } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request, context: { params: Promise<{ id: string }> }) {
  const headers = { "Cache-Control": "no-store" };
  try {
    const { id } = await context.params;
    const input = await publicTransitInputs(id);
    if (!input) return NextResponse.json({ error: "Submitted observation not found." }, { status: 404, headers });
    const search = new URL(request.url).searchParams;
    const model = await publishedTransitModel({ ...input, catalog: search.get("catalog") !== "false", refresh: search.get("refresh") === "true" });
    return NextResponse.json(model, { headers });
  } catch {
    return NextResponse.json({ error: "Could not load published transit parameters. Retry in a moment." }, { status: 503, headers });
  }
}
