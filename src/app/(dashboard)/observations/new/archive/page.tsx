import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";

export const metadata: Metadata = {
  title: "Public Archive | Exoplanet World",
  robots: { index: false, follow: true },
};

export default function PublicArchivePage() {
  return <DashboardPage view="workbench" />;
}
