import { Mail } from "lucide-react";
import { supportUrl } from "@/lib/support";
import styles from "./support-link.module.css";

export function SupportLink({ jobId, stage }: { jobId: string; stage: "reduction" | "submission" }) {
  return <a className={`text-button ${styles.link}`} href={supportUrl(jobId, stage)}><Mail size={16} aria-hidden="true" /><span>Contact support</span></a>;
}
