import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { DashboardPage } from "@/components/transit-dashboard";

export const metadata: Metadata = {
  title: "Observation | Exoplanet World",
  robots: { index: false, follow: true },
};

export default async function ObservationPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) notFound();
  return <DashboardPage view="workbench" />;
}
