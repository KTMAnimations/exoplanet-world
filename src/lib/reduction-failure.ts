import { candidateInformationMessage, candidateInformationPrefix } from "./planet-parameters.ts";
import { archiveImportNeedsServer } from "./reduction-execution.ts";
import { conciseErrorMessage, scienceRuntimeNeedsReload } from "./api-response.ts";

export function reductionFailure(job: { target?: string | null; message: string; error?: string | null; state?: string;
  sourceName?: string; sourceSize?: number; progress?: number; execution?: { runtime?: string } | null }) {
  if (scienceRuntimeNeedsReload(job.error ?? "")) return { needsUpload: false, needsReload: true, needsArchive: false, needsParameters: false,
    title: "Scientific files unavailable", message: conciseErrorMessage(job.error!), action: "Reload page" };
  if (job.state && archiveImportNeedsServer({ ...job, state: job.state })) {
    return { needsUpload: false, needsReload: false, needsArchive: true, needsParameters: false, title: "Archive import stopped", message: conciseErrorMessage(job.error ?? "The import did not finish. Choose the dataset again.", "Could not import this observation"),
      action: "Open archive" };
  }
  if (/Report lacks refit metadata|This importer requires comma-separated BJD_TDB normalized-flux EXOTIC reports/.test(job.error ?? "")) {
    return { needsUpload: true, needsReload: false, needsArchive: false, needsParameters: false,
      title: "Original report required", message: "Report lacks refit metadata. Use the original EXOTIC report.", action: "Use original report" };
  }
  if (/No usable target measurement was found in any retained frame/.test(job.error ?? "")) {
    return { needsUpload: false, needsReload: false, needsArchive: false, needsParameters: false,
      title: "Target measurement failed", message: conciseErrorMessage(job.error!), action: "Review target" };
  }
  const missingRow = job.error?.includes("NASA recognizes the selected identity but has no transiting-planet parameter row");
  const explicitCandidate = job.error?.includes(candidateInformationPrefix);
  if (missingRow || explicitCandidate) {
    const candidate = explicitCandidate || /^(TOI|KOI|EPIC)[ _-]?\d+(?:\.\d{2})?$/i.test(job.target?.trim() ?? "");
    return { needsUpload: false, needsReload: false, needsArchive: false, needsParameters: true, title: candidate ? "Insufficient candidate information" : "Fit parameters unavailable",
      message: candidate ? candidateInformationMessage : "Fit parameters unavailable. Check the target and provide the missing values.",
      action: "Review fit parameters" };
  }
  return { needsUpload: false, needsReload: false, needsArchive: false, needsParameters: false, title: job.message, message: conciseErrorMessage(job.error ?? "EXOTIC could not finish this observation.", "Could not finish this observation"), action: "Try again" };
}
