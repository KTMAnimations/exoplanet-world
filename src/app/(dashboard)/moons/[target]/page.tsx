import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
export const metadata: Metadata = { title: "Exomoon evidence | Exoplanet World", robots: { index: false, follow: false } };
export default function MoonEvidencePage() { return <DashboardPage view="moons" />; }
