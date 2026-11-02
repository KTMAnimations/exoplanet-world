import { DashboardPage } from "@/components/transit-dashboard";

// One asteroid workspace stays mounted while its tabs change routes.
export default function AsteroidsLayout({ children }: { children: React.ReactNode }) {
  return <><DashboardPage view="asteroids" />{children}</>;
}
