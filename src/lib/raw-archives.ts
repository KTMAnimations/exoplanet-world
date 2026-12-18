import { archivePriority, compareArchiveObservations, type ArchiveRun } from "./microobservatory.ts";
import { ARCHIVE_NAME, ARCHIVE_SOURCE_PREFIX } from "./archive-providers.ts";

/** Public archives that serve raw frames with their own bias, dark and flat frames. */
export type RawArchiveProvider = "eso" | "noirlab";

export type RawArchiveQuery = { target: string; night: string; instrument: string; telescope?: string };

export type RawArchiveRun = Omit<ArchiveRun, "query" | "provider"> & {
  provider: RawArchiveProvider;
  query: RawArchiveQuery;
  host_status?: "confirmed" | "candidate";
  programme?: string;
  span_minutes?: number;
  airmass_min?: number | null;
  airmass_max?: number | null;
  seeing?: number | null;
  files?: unknown;
};

export type RawArchiveListing = {
  runs: RawArchiveRun[];
  truncated: boolean;
  historyPending?: boolean;
  updating?: boolean;
  catalogue_hosts?: number;
  catalogue_date?: string;
  searched_hosts?: number;
  screened_sequences?: number;
  indexed_frames?: number;
  next_search_at?: number | null;
  unavailable_reason?: string | null;
};

type ProviderProfile = {
  name: string;
  label: string;
  prefix: string;
  source: string;
  instruments: Record<string, string>;
  telescopes?: Record<string, string[]>;
};

export const RAW_ARCHIVES: Record<RawArchiveProvider, ProviderProfile> = {
  eso: {
    name: ARCHIVE_NAME.eso,
    label: "ESO",
    prefix: ARCHIVE_SOURCE_PREFIX.eso,
    source: "https://archive.eso.org/eso/eso_archive_main.html",
    instruments: { SPECULOOS1: "Io", SPECULOOS2: "Europa", SPECULOOS3: "Ganymede", SPECULOOS4: "Callisto" },
  },
  noirlab: {
    name: ARCHIVE_NAME.noirlab,
    label: "NOIRLab",
    prefix: ARCHIVE_SOURCE_PREFIX.noirlab,
    source: "https://astroarchive.noirlab.edu/portal/search/",
    instruments: { ccd_imager: "CTIO 0.9 m", y4kcam: "CTIO 1.0 m Y4KCam", soi: "SOAR SOI" },
    telescopes: { ct09m: ["ccd_imager"], ct1m: ["y4kcam"], soar: ["soi"] },
  },
};

export function rawArchiveProvider(value: unknown): RawArchiveProvider {
  if (value === "eso" || value === "noirlab") return value;
  throw new Response("Choose ESO or NOIRLab.", { status: 422 });
}

export function rawArchiveQuery(provider: RawArchiveProvider, value: unknown): RawArchiveQuery {
  const input = value as Partial<RawArchiveQuery> | null;
  const profile = RAW_ARCHIVES[provider];
  const target = typeof input?.target === "string" ? input.target.trim() : "";
  const night = typeof input?.night === "string" ? input.night : "";
  const instrument = typeof input?.instrument === "string" ? input.instrument : "";
  const keys = Object.keys(input ?? {}).sort().join();
  if (keys !== (profile.telescopes ? "instrument,night,target,telescope" : "instrument,night,target"))
    throw new Response(`Choose a ${profile.label} sequence from the results.`, { status: 422 });
  if (!/^[A-Za-z0-9][A-Za-z0-9 ._+'()\-]{1,79}$/.test(target))
    throw new Response("Enter a planet or host star.", { status: 422 });
  if (!/^\d{4}-\d{2}-\d{2}$/.test(night) || night < "1990-01-01" || night > "2100-12-31"
    || Number.isNaN(Date.parse(night)) || new Date(night).toISOString().slice(0, 10) !== night)
    throw new Response("Choose a valid observing night.", { status: 422 });
  if (!Object.hasOwn(profile.instruments, instrument))
    throw new Response(`Choose a ${profile.label} instrument.`, { status: 422 });
  if (!profile.telescopes) return { target, night, instrument };
  const telescope = typeof input?.telescope === "string" ? input.telescope : "";
  if (!profile.telescopes[telescope]?.includes(instrument))
    throw new Response(`Choose a ${profile.label} telescope.`, { status: 422 });
  return { target, night, instrument, telescope };
}

/** Observing conditions that make a clean light curve less likely, as a count of problems.
 *  It orders nights that the transit prediction ranks equally; it never hides one. */
export function rawArchiveQuality(run: Pick<RawArchiveRun, "frames" | "airmass_max" | "seeing">) {
  let problems = 0;
  if (run.frames < 50) problems++;
  if (typeof run.airmass_max === "number" && run.airmass_max > 2) problems++;
  if (typeof run.airmass_max === "number" && run.airmass_max > 2.5) problems++;
  if (typeof run.seeing === "number" && run.seeing > 2.5) problems++;
  return problems;
}

export function compareRawArchiveRuns(a: RawArchiveRun, b: RawArchiveRun, sort = "coverage") {
  if (sort === "coverage") {
    const order = archivePriority(a) - archivePriority(b) || rawArchiveQuality(a) - rawArchiveQuality(b);
    if (order) return order;
  }
  return compareArchiveObservations(a, b, sort) || a.id.localeCompare(b.id);
}

export function rawArchiveSpanMinutes(run: Pick<RawArchiveRun, "start" | "end">) {
  const minutes = (Date.parse(run.end) - Date.parse(run.start)) / 60_000;
  return Number.isFinite(minutes) ? Math.max(0, minutes) : 0;
}

/** Source name of an imported observation, e.g. ESO-WASP-46-2021-07-15.zip. */
export function rawArchiveSourceName(provider: RawArchiveProvider, run: Pick<RawArchiveRun, "target" | "night">) {
  return `${RAW_ARCHIVES[provider].prefix}${run.target}-${run.night}.zip`;
}
