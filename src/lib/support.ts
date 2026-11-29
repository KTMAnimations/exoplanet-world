export const SUPPORT_EMAIL = "royvaid@ucsb.edu";

export function supportUrl(jobId: string, stage: "reduction" | "submission"): string {
  const subject = `Exoplanet World ${stage} help`;
  const reference = `Observation: https://exoplanet.world/observations/${encodeURIComponent(jobId)}`;
  const body = `Please help with this ${stage}.\n\n${reference}\n\nWhat happened:\n`;
  // Include the run reference, never account credentials, raw logs or cookies.
  return `mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
}
