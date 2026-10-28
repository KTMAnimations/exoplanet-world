import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
export const metadata: Metadata = { title: "Asteroids | Exoplanet World", robots: { index: false, follow: false } };
export default function AsteroidsPage() { return <DashboardPage view="asteroids" />; }
