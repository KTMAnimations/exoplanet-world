import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
export const metadata: Metadata = { title: "Asteroid guide | Exoplanet World", robots: { index: false, follow: false } };
export default function Page() { return <DashboardPage view="asteroids" />; }
