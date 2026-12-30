import type { TransitRow } from "./transit-window";

async function publishedRows(query: string, names: string[], limit: number): Promise<TransitRow[]> {
  const url = new URL("https://exoplanetarchive.ipac.caltech.edu/TAP/sync");
  url.searchParams.set("query", query); url.searchParams.set("format", "json");
  const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(12_000) });
  if (!response.ok) throw new Error("Published transit predictions are unavailable");
  const rows: unknown = await response.json();
  if (!Array.isArray(rows) || rows.length >= limit || rows.some(row => !row || typeof row !== "object" || !names.includes(row.pl_name))) throw new Error("Incomplete transit catalogue");
  return rows;
}

const listed = (names: string[]) => names.map(name => `'${name.replace(/'/g, "''")}'`).join(",");

//only for missing stellar measurements
export async function compositeAtmospheres(names: string[]) {
  const fields = ["pl_name", "hostname", "tran_flag", ...["st_teff", "st_logg"]
    .flatMap(key => [key, `${key}err1`, `${key}err2`, `${key}lim`])];
  const limit = names.length + 1;
  const query = `select top ${limit} ${fields.join(",")} from pscomppars where pl_name in (${listed(names)})`;
  const rows = await publishedRows(query, names, limit);
  if (new Set(rows.map(row => row.pl_name)).size !== rows.length || rows.some(row => fields.some(field => !(field in row))))
    throw new Error("Invalid composite stellar catalogue");
  return rows;
}

const cache = new Map<string, { expires: number; names: string[]; fit: boolean; rows: TransitRow[] }>();
const pending = new Map<string, { names: string[]; fit: boolean; rows: Promise<TransitRow[]> }>();
export async function transitEphemerides(names: string[], fit = false): Promise<TransitRow[]> {
  if (!names.length || names.length > 12 || names.some(name => name.length > 80 || /[\u0000-\u001f\u007f]/.test(name))) throw new Error("Invalid planet list");
  const planets = JSON.stringify([...names].sort());
  const key = (fit ? "fit:" : "timing:") + planets;
  const cached = cache.get(key);
  if (cached && cached.expires > Date.now()) return cached.rows;
  if (!fit && !pending.has(key)) {
    //fit queries include every timing field
    const full = cache.get("fit:" + planets);
    if (full && full.expires > Date.now()) return full.rows;
    const active = pending.get("fit:" + planets);
    if (active) {
      try { return await active.rows; }
      catch { /*retry with just timing fields*/ }
    }
  }
  if (pending.has(key)) return pending.get(key)!.rows;
  //a verified system may have more planets
  const missing = new Set(names);
  const parts: Promise<TransitRow[]>[] = [];
  const available = [...cache.values()].reverse();
  for (const entry of fit ? [...available, ...pending.values()] : available) {
    if (!entry.fit || "expires" in entry && entry.expires <= Date.now()) continue;
    const matched = entry.names.filter(name => missing.delete(name));
    if (matched.length) parts.push(Promise.resolve(entry.rows).then(rows =>
      rows.filter(row => typeof row.pl_name === "string" && matched.includes(row.pl_name))));
    if (!missing.size) break;
  }
  if (parts.length) {
    if (missing.size) parts.push(transitEphemerides([...missing], fit));
    const rows = (await Promise.all(parts)).flat();
    if (rows.length >= 1000) throw new Error("Incomplete transit catalogue");
    return rows;
  }
  const request = (async () => {
    const fields = ["pl_name", "tran_flag", "ttv_flag", "pl_tsystemref", "pl_pubdate", "pl_refname", "default_flag", ...["pl_orbper", "pl_tranmid", "pl_trandur"].flatMap(field => [field, `${field}err1`, `${field}err2`, `${field}lim`])];
    if (fit) fields.push("hostname", ...["st_teff", "st_logg", "st_rad", "st_mass", "pl_trandep", "pl_ratror", "pl_radj", "pl_ratdor"]
      .flatMap(field => [field, `${field}lim`]));
    const query = `select top 1000 ${fields.join(",")} from ps where pl_name in (${listed(names)}) order by pl_pubdate desc`;
    const rows = await publishedRows(query, names, 1000);
    if (cache.size >= 256) cache.delete(cache.keys().next().value!);
    cache.set(key, { expires: Date.now() + 3600_000, names: [...names], fit, rows });
    return rows;
  })();
  pending.set(key, { names: [...names], fit, rows: request });
  try { return await request; } finally { pending.delete(key); }
}
