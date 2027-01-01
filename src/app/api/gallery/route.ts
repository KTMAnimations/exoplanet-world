import { NextResponse } from "next/server";
import { observerLeaderboard } from "@/lib/leaderboard-server";
import { galleryCard } from "@/lib/gallery";
import { galleryPreview, verifiedGallery } from "@/lib/gallery-server";
import { galleryCards } from "@/lib/gallery-first";
import { refreshPlanetIndex } from "@/lib/planet-index";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  try {
    const view = new URL(request.url).searchParams.get("view");
    if (view === "leaderboard") {
      return NextResponse.json(await observerLeaderboard(), { headers: { "Cache-Control": "no-store" } });
    }
    if (view === "planets") {
      return NextResponse.json(await refreshPlanetIndex(), { headers: { "Cache-Control": "no-store" } });
    }
    if (view === "cards") {
      const { cards, complete } = await galleryCards(true);
      return NextResponse.json({ contributions: cards, ...(!complete && { partial: true }) }, { headers: { "Cache-Control": "no-store" } });
    }
    const contributions = view === "preview" ? (await galleryPreview()).map(galleryCard) : await verifiedGallery();
    return NextResponse.json({ contributions }, { headers: { "Cache-Control": "no-store" } });
  } catch {
    return NextResponse.json({ error: "Could not load the public archive." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
