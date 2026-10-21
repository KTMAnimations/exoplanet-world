import { Mail } from "lucide-react";
import { supportUrl } from "@/lib/support";

export function SupportLink({ jobId, stage }: { jobId: string; stage: "reduction" | "submission" }) {
  return <a className="text-button" href={supportUrl(jobId, stage)}><Mail size={16} /> Contact support</a>;
}
