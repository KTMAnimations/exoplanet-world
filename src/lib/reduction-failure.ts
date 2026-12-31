import { candidateInformationMessage, candidateInformationPrefix } from "./planet-parameters.ts";
import { archiveImportNeedsServer } from "./reduction-execution.ts";
import { conciseErrorMessage, fitIssue, scienceRuntimeNeedsReload } from "./api-response.ts";

export function reductionFailure(job: { target?: string | null; message: string; error?: string | null; state?: string;
  sourceName?: string; sourceSize?: number; progress?: number; logTail?: string; execution?: { runtime?: string } | null }) {
  //older runs saved generic error text
  if (job.error === "EXOTIC could not complete this reduction. Review the browser EXOTIC log.") {
    const cause = job.logTail?.split(/\r?\n/).filter(line => /^(EXOTIC reduction failed: |NASA catalog lookup failed: )/.test(line)).at(-1);
    if (cause) job = { ...job, error: cause };
  }
  if (scienceRuntimeNeedsReload(job.error ?? "")) return { needsUpload: false, needsReload: true, needsArchive: false, needsParameters: false,
    title: "Scientific files unavailable", message: conciseErrorMessage(job.error!), action: "Reload page" };
  if (job.state && archiveImportNeedsServer({ ...job, state: job.state })) {
    return { needsUpload: false, needsReload: false, needsArchive: true, needsParameters: false, title: "Archive import stopped", message: conciseErrorMessage(job.error ?? "The import did not finish. Retry the import.", "Could not import this observation"),
      action: "Retry import" };
  }
  const issue = fitIssue(job);
  if (issue) return { needsUpload: false, needsReload: false, needsArchive: false, needsParameters: issue.kind !== "gain", title: issue.title, message: issue.message, action: issue.action };
  if (job.error?.includes("Could not align the star-selection frame with the earliest retained frame."))
    return { needsUpload: false, needsReload: false, needsArchive: false, needsParameters: false,
      title: "Reference alignment failed", message: job.error, action: "Review frames" };
  if (/Report lacks refit metadata|This importer requires comma-separated BJD_TDB normalized-flux EXOTIC reports/.test(job.error ?? "")) {
    return { needsUpload: true, needsReload: false, needsArchive: false, needsParameters: false,
      title: "Original report required", message: "Report lacks refit metadata. Use the original EXOTIC report.", action: "Use original report" };
  }
  if (/No usable target measurement was found in any retained frame|^EXOTIC could not measure the selected target in any frame\./.test(job.error ?? "")) {
    return { needsUpload: false, needsReload: false, needsArchive: false, needsParameters: false,
      title: "Unusable target data", message: conciseErrorMessage(job.error!), action: "Review target" };
  }
  if (/EXOTIC lost the target star in \d+ of \d+ frames/.test(job.error ?? "")) {
    return { needsUpload: false, needsReload: false, needsArchive: false, needsParameters: false,
      title: "Target lost", message: conciseErrorMessage(job.error!), action: "Review frames" };
  }
  if (job.error?.includes("predicted mid-transit is outside these frames")) {
    return { needsUpload: false, needsReload: false, needsArchive: false, needsParameters: true, title: "Transit outside these frames",
      message: conciseErrorMessage(job.error), action: "Review fit parameters" };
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
