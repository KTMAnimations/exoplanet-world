export type LcoQuery = { target: string; start: string; end: string };

export function lcoQuery(value: unknown): LcoQuery {
  const input = value as Partial<LcoQuery> | null;
  const target = typeof input?.target === "string" ? input.target.trim() : "";
  const start = typeof input?.start === "string" ? input.start : "";
  const end = typeof input?.end === "string" ? input.end : "";
  const validDate = (date: string) => !date || /^\d{4}-\d{2}-\d{2}$/.test(date) && date >= "2000-01-01" && date <= "2100-12-31" && !Number.isNaN(Date.parse(date)) && new Date(date).toISOString().slice(0, 10) === date;
  if (!/^[A-Za-z0-9][A-Za-z0-9 ._+'()\-]{2,79}$/.test(target) || !validDate(start) || !validDate(end) || start && end && start > end) {
    throw new Response("Enter a planet or host star and valid search dates.", { status: 422 });
  }
  return { target, start, end };
}
