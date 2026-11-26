import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";
export const metadata: Metadata = { title: "Exomoons | Exoplanet World", description: "A distributed search for exomoons in the transits of known planets.", robots: { index: false, follow: false } };
export default function MoonsPage() { return <DashboardPage view="moons" />; }
