import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
import { firstGallery } from "@/lib/gallery-first";

export const metadata: Metadata = {
  title: "Exoplanet Light Curve Gallery | Exoplanet World",
  description: "Explore verified exoplanet transit light curves and scientific contributions submitted to AAVSO through Exoplanet World.",
  alternates: { canonical: "/gallery" },
};

// The cards come from the database, so the page is rendered for each request.
export const dynamic = "force-dynamic";

export default async function GalleryPage() {
  const { cards, complete } = await firstGallery();
  return <DashboardPage view="gallery" gallery={cards} complete={complete} />;
}
