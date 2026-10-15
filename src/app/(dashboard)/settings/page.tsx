import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";

export const metadata: Metadata = {
  title: "Settings | Exoplanet World",
  robots: { index: false, follow: true },
};

export default function SettingsPage() {
  return <DashboardPage view="settings" />;
}
