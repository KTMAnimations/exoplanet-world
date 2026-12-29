import { NextResponse } from "next/server";
import { observerLeaderboard } from "@/lib/leaderboard-server";
import { galleryCard } from "@/lib/gallery";
import { galleryPreview, verifiedGallery } from "@/lib/gallery-server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  try {
    const view = new URL(request.url).searchParams.get("view");
    if (view === "leaderboard") {
      return NextResponse.json(await observerLeaderboard(), { headers: { "Cache-Control": "no-store" } });
    }
    let partial = false;
    const compact = view === "preview" || view === "cards";
    const items = view === "preview" ? await galleryPreview() : await verifiedGallery(
      compact ? () => { partial = true; } : undefined);
    const contributions = compact ? items.map(galleryCard) : items;
    return NextResponse.json({ contributions, ...(partial ? {partial} : {}) }, { headers: { "Cache-Control": "no-store" } });
  } catch {
    return NextResponse.json({ error: "Could not load the public archive." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
