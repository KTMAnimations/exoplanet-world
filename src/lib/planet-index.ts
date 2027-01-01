import "server-only";
import { readFile, rename, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { cache } from "react";
import { planetListings } from "@/lib/gallery";
import { galleryCards } from "@/lib/gallery-first";
import { gridEntry, type PlanetCatalogEntry } from "@/lib/planet-card";
import { planetCatalog } from "@/lib/planet-catalog";

type Rows = ReturnType<typeof planetListings>;
export type PlanetIndex = { rows: Rows; catalog: Record<string, PlanetCatalogEntry>; partial?: boolean; refreshing?: boolean };
type Snapshot = { at: number; rows: Rows };
const path = () => join(/*keep turbopack from tracing this path*/ process.env.EXOPLANET_WORLD_DATA_ROOT
  ?? join(process.cwd(), "runtime", "data"), "gallery-planets-v1.json");
let saved: Snapshot | undefined, reading: Promise<void> | undefined, pending: Promise<PlanetIndex> | undefined;

//only persist verified public listings
async function restore() {
  try {
    const found: Snapshot = JSON.parse(await readFile(path(), "utf8"));
    if (Array.isArray(found?.rows) && found.at <= Date.now() && found.at > Date.now() - 300_000) saved ??= found;
  } catch { /*first visit after installation*/ }
}

async function withCatalog(rows: Rows): Promise<PlanetIndex> {
  const catalog = await planetCatalog(rows.map(row => row.name));
  return { rows, catalog: Object.fromEntries(Object.entries(catalog).map(([key, entry]) => [key, gridEntry(entry)])) };
}

export function refreshPlanetIndex() {
  if (pending) return pending;
  pending = galleryCards().then(async ({ cards, complete }) => {
    const rows = planetListings(cards);
    if (!complete) return { ...await withCatalog(rows), partial: true };
    saved = { rows, at: Date.now() };
    const file = path(), temp = `${file}.${process.pid}.tmp`;
    try {
      await writeFile(temp, JSON.stringify(saved), { mode: 0o600 });
      await rename(temp, file);
    } catch { /*memory copy still works*/ }
    return withCatalog(rows);
  }).finally(() => { pending = undefined; });
  return pending;
}

//return recent results while verifying
export const firstPlanetIndex = cache(async (): Promise<PlanetIndex> => {
  await (reading ??= restore());
  const age = saved ? Date.now() - saved.at : Infinity;
  if (saved && age < 30_000) return withCatalog(saved.rows);
  const refresh = refreshPlanetIndex().catch(() => null);
  if (saved && age < 300_000) return { ...await withCatalog(saved.rows), refreshing: true };
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const found = await Promise.race([refresh, new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), 450); })]);
    return found ?? { rows: [], catalog: {}, refreshing: true };
  } finally { clearTimeout(timer); }
});
