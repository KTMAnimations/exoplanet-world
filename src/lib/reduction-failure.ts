import { candidateInformationMessage, candidateInformationPrefix } from "./planet-parameters.ts";
import { archiveImportNeedsServer } from "./reduction-execution.ts";
import { conciseErrorMessage } from "./api-response.ts";

export function reductionFailure(job: { target?: string | null; message: string; error?: string | null; state?: string;
  sourceName?: string; sourceSize?: number; progress?: number; execution?: { runtime?: string } | null }) {
  if (job.state && archiveImportNeedsServer({ ...job, state: job.state })) {
    return { needsParameters: false, title: "Archive import stopped", message: conciseErrorMessage(job.error ?? "The archive import did not finish. Try again.", "Could not import this observation"),
      action: "Retry archive import" };
  }
  const missingRow = job.error?.includes("NASA recognizes the selected identity but has no transiting-planet parameter row");
  const explicitCandidate = job.error?.includes(candidateInformationPrefix);
  if (missingRow || explicitCandidate) {
    const candidate = explicitCandidate || /^(TOI|KOI|EPIC)[ _-]?\d+(?:\.\d{2})?$/i.test(job.target?.trim() ?? "");
    return { needsParameters: true, title: candidate ? "Insufficient candidate information" : "Fit parameters unavailable",
      message: candidate ? candidateInformationMessage : "Fit parameters unavailable. Check the target and provide the missing values.",
      action: "Review fit parameters" };
  }
  return { needsParameters: false, title: job.message, message: conciseErrorMessage(job.error ?? "EXOTIC could not finish this observation.", "Could not finish this observation"), action: "Try again" };
}
