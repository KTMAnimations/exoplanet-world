import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
export const metadata: Metadata = { title: "Report · Discover | Exoplanet World", robots: { index: false, follow: false } };
export default function InvestigationPage() { return <DashboardPage view="discover" />; }
