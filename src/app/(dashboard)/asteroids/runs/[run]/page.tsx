import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
export const metadata: Metadata = { title: "Asteroid run | Exoplanet World", robots: { index: false, follow: false } };
export default function AsteroidRunPage() { return <DashboardPage view="asteroids" />; }
