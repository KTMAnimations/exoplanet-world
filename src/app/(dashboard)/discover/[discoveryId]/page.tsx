import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
export const metadata: Metadata = { title: "TESS search | Exoplanet World", robots: { index: false, follow: false } };
export default function DiscoverySearchPage() { return <DashboardPage view="discover" />; }
