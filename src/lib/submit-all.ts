import { artifactUrl, type JobRecord } from "./jobs.ts";
import { fitSnr } from "./fit-snr.ts";
import { publicGraphs } from "./gallery.ts";

/** Finished reductions with a report that AAVSO does not hold and is not being asked about. */
export function submittable(jobs: readonly JobRecord[]): JobRecord[] {
  return jobs.filter(job => job.state === "succeeded" && job.artifacts.some(artifact => artifact.kind === "report")
    && (!job.submission || ["failed", "removed"].includes(job.submission.state)))
    .sort((left, right) => (left.observedAt ?? "").localeCompare(right.observedAt ?? "") || left.id.localeCompare(right.id));
}

/** A fit below 3-sigma, or one EXOTIC placed outside the frames, starts unticked. */
export const submitByDefault = (job: JobRecord) => (fitSnr(job.quality) ?? 0) >= 3 && !job.quality?.transitOutsideFrames;

/** A run finished in this browser whose results have not reached the account, which is where AAVSO submission reads them. */
export function resultsUnsaved(job: JobRecord): boolean {
  const local = job as JobRecord & { synced?: boolean; accountResults?: boolean };
  return local.synced === false && !local.accountResults;
}

export type ReviewPlot = { key: "lightcurve" | "corner"; label: string; url: string | null };
export type PlotStatus = "loading" | "ready" | "failed";

/** EXOTIC's final light curve and corner plot for a run: the same files, at the same addresses, as its results page. */
export function reviewPlots(job: JobRecord): ReviewPlot[] {
  const plot = job.artifacts.find(artifact => artifact.kind === "plot");
  const corner = publicGraphs(job.artifacts.map(artifact => ({ ...artifact, url: artifactUrl(job, artifact) }))).find(graph => graph.key === "corner")?.url;
  return [{ key: "lightcurve", label: "Light curve", url: plot ? artifactUrl(job, plot) : null },
    { key: "corner", label: "Corner plot", url: corner ?? null }];
}

export const plotKey = (job: Pick<JobRecord, "id">, plot: Pick<ReviewPlot, "key">) => `${job.id}:${plot.key}`;

/** A run is sent from the list only while both plots are on screen. A plot EXOTIC did not write, or one that failed to load, is unavailable. */
export function plotsShown(job: JobRecord, statuses: Readonly<Record<string, PlotStatus | undefined>>): "ready" | "loading" | "unavailable" {
  const states = reviewPlots(job).map(plot => plot.url ? statuses[plotKey(job, plot)] ?? "loading" : "failed");
  return states.includes("failed") ? "unavailable" : states.includes("loading") ? "loading" : "ready";
}
