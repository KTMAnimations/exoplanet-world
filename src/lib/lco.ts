export type LcoQuery = { target: string; start: string; end: string; request_id?: string;
  camera?: string; filter?: string; site?: string; telescope_id?: string; page?: string; grouping?: "night" };

export type LcoRecentTarget = {
  target: string; night: string; observed_at: string; telescope: string;
  camera: string; filter: string; exposure: number; query: LcoQuery;
  status?: "confirmed" | "candidate"; checked_at?: string;
};
export type LcoRecentListing = { runs?: import("./microobservatory").ArchiveRun[]; ready_hosts?: number; pending_sequences?: number; excluded_sequences?: number; targets: LcoRecentTarget[]; fetched_at: string | null;
  source_url: string; partial: boolean; stale: boolean; refreshing?: boolean;
  checked_hosts?: number; total_hosts?: number; catalog_updated_at?: string;
  request_budget_remaining?: number; notice?: string | null;
  matching_sessions?: number; more_queueable?: boolean; matching_datasets?: number; matching_hosts?: number; matching_targets?: number };

export function lcoQuery(value: unknown): LcoQuery {
  const input = value as Partial<LcoQuery> | null;
  const target = typeof input?.target === "string" ? input.target.trim() : "";
  const start = typeof input?.start === "string" ? input.start : "";
  const end = typeof input?.end === "string" ? input.end : "";
  const requestId = input?.request_id;
  const validDate = (date: string) => !date || /^\d{4}-\d{2}-\d{2}$/.test(date) && date >= "2000-01-01" && date <= "2100-12-31" && !Number.isNaN(Date.parse(date)) && new Date(date).toISOString().slice(0, 10) === date;
  if (!/^[A-Za-z0-9][A-Za-z0-9 ._+'()\-]{2,79}$/.test(target) || !validDate(start) || !validDate(end) || start && end && start > end) {
    throw new Response("Enter a planet or host star and valid search dates.", { status: 422 });
  }
  if (requestId !== undefined && (typeof requestId !== "string" || !/^[1-9][0-9]{0,14}$/.test(requestId))) {
    throw new Response("Choose a valid LCO observing request.", { status: 422 });
  }
  const scope: Record<string, string> = {};
  for (const key of ["camera", "filter", "site", "telescope_id"] as const) {
    const value = input?.[key];
    if (value !== undefined) {
      if (typeof value !== "string" || !(key === "filter" ? /^[A-Za-z0-9_+.*-]{1,40}$/ : /^[A-Za-z0-9_+.-]{1,40}$/).test(value)) {
        throw new Response("Choose a valid LCO instrument and filter.", { status: 422 });
      }
      scope[key] = value;
    }
  }
  if (input?.page !== undefined && (typeof input.page !== "string" || !/^(0|[1-9][0-9]{0,2})$/.test(input.page))) {
    throw new Response("Choose a valid archive page.", { status: 422 });
  }
  if (input?.grouping !== undefined && input.grouping !== "night") throw new Response("Choose a valid observing-dataset grouping.", { status: 422 });
  return { target, start, end, ...(input?.grouping ? { grouping: input.grouping } : {}), ...(requestId ? { request_id: requestId } : {}), ...scope, ...(input?.page !== undefined ? { page: input.page } : {}) };
}
