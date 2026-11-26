import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
import { galleryCard, type GalleryCard } from "@/lib/gallery";
import { verifiedGallery } from "@/lib/gallery-server";

export const metadata: Metadata = {
  title: "Exoplanet Light Curve Gallery | Exoplanet World",
  description: "Explore verified exoplanet transit light curves and scientific contributions submitted to AAVSO through Exoplanet World.",
  alternates: { canonical: "/gallery" },
};

// The cards come from the database, so the page is rendered for each request.
export const dynamic = "force-dynamic";

/** The cards for the first HTML. A slow or failed lookup leaves the page to load them itself. */
async function firstCards(): Promise<GalleryCard[]> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const cards = verifiedGallery(() => {}).then(items => items.map(galleryCard));
    cards.catch(() => {});
    return await Promise.race([cards, new Promise<GalleryCard[]>(resolve => { timer = setTimeout(() => resolve([]), 2500); })]);
  } catch {
    return [];
  } finally {
    clearTimeout(timer);
  }
}

export default async function GalleryPage() {
  return <DashboardPage view="gallery" gallery={await firstCards()} />;
}
