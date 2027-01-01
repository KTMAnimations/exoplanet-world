import "server-only";
import { cache } from "react";
import { planetListings } from "@/lib/gallery";
import { galleryCards } from "@/lib/gallery-first";
import { gridEntry, type PlanetCatalogEntry } from "@/lib/planet-card";
import { planetCatalog } from "@/lib/planet-catalog";
import { planetSnapshot, savePlanetSnapshot } from "@/lib/planet-snapshot";

type Rows = ReturnType<typeof planetListings>;
export type PlanetIndex = { rows: Rows; catalog: Record<string, PlanetCatalogEntry>; partial?: boolean; refreshing?: boolean };
let pending: Promise<PlanetIndex> | undefined;

async function withCatalog(rows: Rows): Promise<PlanetIndex> {
  const catalog = await planetCatalog(rows.map(row => row.name));
  return { rows, catalog: Object.fromEntries(Object.entries(catalog).map(([key, entry]) => [key, gridEntry(entry)])) };
}

export function refreshPlanetIndex() {
  if (pending) return pending;
  pending = galleryCards().then(async ({ cards, complete }) => {
    const rows = planetListings(cards);
    if (!complete) return { ...await withCatalog(rows), partial: true };
    await savePlanetSnapshot(rows);
    return withCatalog(rows);
  }).finally(() => { pending = undefined; });
  return pending;
}

//return recent results while verifying
export const firstPlanetIndex = cache(async (): Promise<PlanetIndex> => {
  const saved = await planetSnapshot();
  if (saved && Date.now() - saved.at < 30_000) return withCatalog(saved.rows);
  const refresh = refreshPlanetIndex().catch(() => null);
  if (saved) return { ...await withCatalog(saved.rows), refreshing: true };
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const found = await Promise.race([refresh, new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), 450); })]);
    return found ?? { rows: [], catalog: {}, refreshing: true };
  } finally { clearTimeout(timer); }
});
