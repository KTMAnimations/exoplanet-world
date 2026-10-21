import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
export const metadata: Metadata = { title: "Discover | Exoplanet World", robots: { index: false, follow: false } };
export default function DiscoverPage() { return <DashboardPage view="discover" />; }
