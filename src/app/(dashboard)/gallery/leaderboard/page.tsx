import type { Metadata } from "next";
import { DashboardPage } from "@/components/transit-dashboard";

export const metadata: Metadata = {
  title: "Observer leaderboard | Exoplanet World",
  description: "Compare observer contributions by AAVSO submissions, unique planets and frames processed.",
  alternates: { canonical: "/gallery/leaderboard" },
};

export default function LeaderboardPage() {
  return <DashboardPage view="gallery" />;
}
