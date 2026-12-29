import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
import { firstGallery } from "@/lib/gallery-first";

export const metadata: Metadata = {
  title: "Exoplanet Light Curve Gallery | Exoplanet World",
  description: "Explore verified exoplanet transit light curves and scientific contributions submitted to AAVSO through Exoplanet World.",
  alternates: { canonical: "/gallery" },
};

//render gallery page per request
export const dynamic = "force-dynamic";

export default async function GalleryPage({ searchParams }: { searchParams: Promise<{ observer?: string | string[] }> }) {
  const { observer } = await searchParams;
  const code = typeof observer === "string" && /^[a-z0-9]{1,10}$/i.test(observer) ? observer.toUpperCase() : undefined;
  const { cards, complete } = await firstGallery();
  return <DashboardPage view="gallery" gallery={cards} observer={code} complete={complete} />;
}
