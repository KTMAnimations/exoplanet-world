import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
export const metadata: Metadata = { title: "Investigations · Discover | Exoplanet World", robots: { index: false, follow: false } };
export default function InvestigationsPage() { return <DashboardPage view="discover" />; }
