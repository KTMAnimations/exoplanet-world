import { NextResponse } from "next/server";
import { requireUser } from "@/lib/session";
import { catalogHost } from "@/lib/reference-aids";
import { finderChartImage } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

// A rendered chart of public catalog data. It is not tied to an observation so
// browser-run reviews, whose observations stay on the device, can show it too.
export async function GET(request: Request) {
  try {
    await requireUser();
    const planet = (new URL(request.url).searchParams.get("planet_name") ?? "").trim();
    if (!catalogHost(planet)) {
      throw new Response("Enter the full planet name to load its finder chart.", { status: 422 });
    }
    const image = await finderChartImage(planet);
    return new Response(image, { headers: {
      "Content-Type": "image/png", "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
    } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers: { "Cache-Control": "private, no-store" } });
    return NextResponse.json({ error: "Finder chart unavailable. Try again." }, { status: 502, headers: { "Cache-Control": "private, no-store" } });
  }
}
