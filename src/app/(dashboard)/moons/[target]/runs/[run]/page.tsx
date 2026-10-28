import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
export const metadata: Metadata = { title: "Exomoon search results | Exoplanet World", robots: { index: false, follow: false } };
export default function ExomoonRunPage() { return <DashboardPage view="moons" />; }
