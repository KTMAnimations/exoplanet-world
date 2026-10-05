import { NextResponse } from "next/server";
import { primaryPlot } from "@/lib/gallery-server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const { id } = await context.params;
    const plot = await primaryPlot(id);
    if (!plot) return NextResponse.json({ error: "Original plot not found." }, { status: 404 });
    return NextResponse.redirect(new URL(plot, request.url), { headers: { "Cache-Control": "no-store" } });
  } catch {
    return NextResponse.json({ error: "Could not open this submitted plot." }, { status: 503 });
  }
}
