import { archivePriority } from "./microobservatory.ts";

export type LiverpoolQuery = { target: string; night: string; instrument: "RISE" | "IO:O" };
export type LiverpoolRun = Omit<import("./microobservatory").ArchiveRun, "query"> & {
  query: LiverpoolQuery;
  host_status?: "confirmed" | "candidate";
  files?: unknown;
};
export type LiverpoolListing = {
  runs: LiverpoolRun[];
  truncated: boolean;
  historyPending?: boolean;
  updating?: boolean;
  catalogue_hosts?: number;
  catalogue_date?: string;
  searched_hosts?: number;
  next_search_at?: number | null;
  unavailable_reason?: string | null;
};

export function liverpoolSpanMinutes(run: Pick<LiverpoolRun, "start" | "end">) {
  const minutes = (Date.parse(run.end) - Date.parse(run.start)) / 60_000;
  return Number.isFinite(minutes) ? Math.max(0, minutes) : 0;
}

export function compareLiverpoolCoverage(a: LiverpoolRun, b: LiverpoolRun) {
  return archivePriority(a) - archivePriority(b)
    || liverpoolSpanMinutes(b) - liverpoolSpanMinutes(a) || b.frames - a.frames
    || b.start.localeCompare(a.start) || a.id.localeCompare(b.id);
}

export function liverpoolQuery(value: unknown): LiverpoolQuery {
  const input = value as Partial<LiverpoolQuery> | null;
  const target = typeof input?.target === "string" ? input.target.trim() : "";
  const night = typeof input?.night === "string" ? input.night : "";
  const instrument = input?.instrument;
  if (!/^[A-Za-z0-9][A-Za-z0-9 ._+'()\-]{2,79}$/.test(target))
    throw new Response("Enter a planet or host star.", { status: 422 });
  if (!/^\d{4}-\d{2}-\d{2}$/.test(night) || night < "2004-01-01" || night > "2100-12-31"
    || Number.isNaN(Date.parse(night)) || new Date(night).toISOString().slice(0, 10) !== night)
    throw new Response("Choose a valid observing night.", { status: 422 });
  if (instrument !== "RISE" && instrument !== "IO:O")
    throw new Response("Choose RISE or IO:O.", { status: 422 });
  return { target, night, instrument };
}
