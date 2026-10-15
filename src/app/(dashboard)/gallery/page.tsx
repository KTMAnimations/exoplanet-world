import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";

export const metadata: Metadata = {
  title: "Exoplanet Light Curve Gallery | Exoplanet World",
  description: "Explore verified exoplanet transit light curves and scientific contributions submitted to AAVSO through Exoplanet World.",
  alternates: { canonical: "/gallery" },
};

export default function GalleryPage() {
  return <DashboardPage view="gallery" />;
}
