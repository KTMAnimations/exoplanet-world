import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";

export const metadata: Metadata = {
  title: "Exoplanet World | Exoplanet Watch Observations",
  description: "Reduce NASA Exoplanet Watch observations with EXOTIC, review transit light curves, and submit your results to AAVSO.",
  alternates: { canonical: "/observations" },
  robots: { index: false, follow: true },
};

export default function ObservationsPage() {
  return <DashboardPage view="observations" />;
}
