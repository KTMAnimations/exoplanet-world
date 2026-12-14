import { LoaderCircle } from "lucide-react";

export default function DashboardLoading() {
  return <section className="records-empty" role="status">
    <LoaderCircle className="spin" aria-hidden="true" />
    <strong>Loading workspace</strong>
  </section>;
}
