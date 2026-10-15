import { TransitDashboard } from "@/components/transit-dashboard";

export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  return <TransitDashboard>{children}</TransitDashboard>;
}
