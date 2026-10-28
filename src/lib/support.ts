export const SUPPORT_EMAIL = "royvaid@ucsb.edu";

export function supportUrl(jobId: string, stage: "reduction" | "submission" | "discovery" | "investigation"): string {
  const subject = `Exoplanet World ${stage} help`;
  const reference = stage === "investigation" ? `Investigation: https://exoplanet.world/discover/investigations/${encodeURIComponent(jobId)}` : stage === "discovery" ? `Search: https://exoplanet.world/discover/${encodeURIComponent(jobId)}` : `Observation: https://exoplanet.world/observations/${encodeURIComponent(jobId)}`;
  const body = `Please help with this ${stage === "discovery" ? "search" : stage}.\n\n${reference}\n\nWhat happened:\n`;
  // Include the run reference, never account credentials, raw logs or cookies.
  return `mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
}
