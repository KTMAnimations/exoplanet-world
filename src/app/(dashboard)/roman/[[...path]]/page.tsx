import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { DashboardPage } from "@/components/transit-dashboard";

export const metadata: Metadata = {
  title: "Roman searches | Exoplanet World",
  robots: { index: false, follow: false },
};

export default async function RomanPage({ params }: { params: Promise<{ path?: string[] }> }) {
  const { path = [] } = await params;
  if (path.length && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(path[0])) notFound();
  if (path.length > 1 && !(path.length === 3 && path[1] === "results" && /^[0-9a-f]{24}$/.test(path[2]))) notFound();
  return <DashboardPage view="roman" />;
}
