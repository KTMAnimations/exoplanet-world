import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";

export const metadata: Metadata = {
  title: "New Reduction | Exoplanet World",
  robots: { index: false, follow: true },
};

export default function NewObservationPage() {
  return <DashboardPage view="workbench" />;
}
