import { candidateInformationMessage, candidateInformationPrefix } from "./planet-parameters.ts";

export function reductionFailure(job: { target?: string | null; message: string; error?: string | null }) {
  const missingRow = job.error?.includes("NASA recognizes the selected identity but has no transiting-planet parameter row");
  const explicitCandidate = job.error?.includes(candidateInformationPrefix);
  if (missingRow || explicitCandidate) {
    const candidate = explicitCandidate || /^(TOI|KOI|EPIC)[ _-]?\d+(?:\.\d{2})?$/i.test(job.target?.trim() ?? "");
    return { needsParameters: true, title: candidate ? "Insufficient candidate information" : "Fit parameters unavailable",
      message: candidate ? candidateInformationMessage : "We couldn't obtain the stellar and orbital parameters needed for a full EXOTIC fit of this target. The images may still be usable. Review the target and provide the missing fit parameters before trying again.",
      action: "Review fit parameters" };
  }
  return { needsParameters: false, title: job.message, message: job.error ?? "EXOTIC could not finish this observation.", action: "Retry this upload" };
}
