import type { TransitRow } from "./transit-window";
const cache = new Map<string, { expires: number; rows: TransitRow[] }>();
const pending = new Map<string, Promise<TransitRow[]>>();
export async function transitEphemerides(names: string[], fit = false): Promise<TransitRow[]> {
  if (!names.length || names.length > 12 || names.some(name => name.length > 80 || /[\u0000-\u001f\u007f]/.test(name))) throw new Error("Invalid planet list");
  const key = (fit ? "fit:" : "") + [...names].sort().join("\n");
  const cached = cache.get(key);
  if (cached && cached.expires > Date.now()) return cached.rows;
  if (pending.has(key)) return pending.get(key)!;
  const request = (async () => {
    const fields = ["pl_name", "tran_flag", "ttv_flag", "pl_tsystemref", "pl_pubdate", "pl_refname", "default_flag", ...["pl_orbper", "pl_tranmid", "pl_trandur"].flatMap(field => [field, `${field}err1`, `${field}err2`, `${field}lim`])];
    if (fit) fields.push(...["st_teff", "st_logg", "st_rad", "st_mass", "pl_trandep", "pl_ratror", "pl_radj", "pl_ratdor"]
      .flatMap(field => [field, `${field}lim`]));
    const query = `select top 1000 ${fields.join(",")} from ps where pl_name in (${names.map(name => `'${name.replace(/'/g, "''")}'`).join(",")}) order by pl_pubdate desc`;
    const url = new URL("https://exoplanetarchive.ipac.caltech.edu/TAP/sync");
    url.searchParams.set("query", query); url.searchParams.set("format", "json");
    const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(12_000) });
    if (!response.ok) throw new Error("Published transit predictions are unavailable");
    const rows: unknown = await response.json();
    if (!Array.isArray(rows) || rows.length >= 1000 || rows.some(row => !row || typeof row !== "object" || !names.includes(row.pl_name))) throw new Error("Incomplete transit catalogue");
    if (cache.size >= 256) cache.delete(cache.keys().next().value!);
    cache.set(key, { expires: Date.now() + 3600_000, rows });
    return rows;
  })();
  pending.set(key, request);
  try { return await request; } finally { pending.delete(key); }
}
