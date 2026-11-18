import filters from "../../services/worker/app/lco-filters.json" with { type: "json" };
import { archivePriority, type ArchiveRun } from "./microobservatory.ts";

const standardBands = new Map(filters.filters.flatMap(profile =>
  [profile.code, ...profile.aliases].map(alias => [alias, profile.standard ?? ""] as const)));
const opticalBands = new Set(["Johnson B", "Johnson V", "Sloan g", "PanSTARRS z-short"]);
const redBands = new Set(["Cousins R", "Cousins I", "Sloan r", "Sloan i", "Astrodon ExoPlanet-BB"]);

function bandPreference(filter: string) {
  // Archive codes are case-sensitive (Johnson V and SkyMapper v differ).
  const band = standardBands.get(filter);
  if (!band) return 3;
  if (redBands.has(band)) return 0;
  return opticalBands.has(band) ? 1 : 2;
}

export function lcoBandLabel(filter: string) {
  const band = standardBands.get(filter);
  return band && band !== filter ? `${band} (${filter})` : filter;
}

function compareConfigurations(a: ArchiveRun, b: ArchiveRun) {
  return archivePriority(a) - archivePriority(b)
    || bandPreference(a.filter) - bandPreference(b.filter)
    || b.frames - a.frames || a.filter.localeCompare(b.filter) || a.id.localeCompare(b.id);
}

export type LcoSession = { key: string; runs: ArchiveRun[]; latest: string };

export function lcoSessions(runs: ArchiveRun[], sort = "coverage"): LcoSession[] {
  const groups = new Map<string, LcoSession>();
  for (const run of runs) {
    const key = JSON.stringify([run.target.trim().toLowerCase().replace(/\s+/g, ""), run.night, run.site, run.query?.telescope_id || run.telescope]);
    const start = run.start || run.night;
    const group = groups.get(key);
    if (group) {
      group.runs.push(run);
      if (start > group.latest) group.latest = start;
    } else groups.set(key, { key, runs: [run], latest: start });
  }
  const sessions = [...groups.values()];
  for (const group of sessions) group.runs.sort(compareConfigurations);
  return sessions.sort((a, b) => {
    const first = a.runs[0], second = b.runs[0];
    const priority = sort === "coverage" ? archivePriority(first) - archivePriority(second) : 0;
    const name = sort === "name" ? (first.host ?? first.target).localeCompare(second.host ?? second.target, undefined, { numeric: true }) : 0;
    return priority || name || b.latest.localeCompare(a.latest) || a.key.localeCompare(b.key);
  });
}
