export const SUPPORT_EMAIL = "royvaid@ucsb.edu";

export function supportUrl(jobId: string, stage: "reduction" | "submission"): string {
  const subject = `Exoplanet World ${stage} help`;
  const body = `Please help with this ${stage}.\n\nObservation: https://exoplanet.world/observations/${encodeURIComponent(jobId)}\n\nWhat happened:\n`;
  // Include the run reference, never account credentials, raw logs or cookies.
  return `mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
}
