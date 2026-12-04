import { createHash } from "node:crypto";
import { readFile, rename, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { galleryCard, galleryPlanets } from "@/lib/gallery";
import { verifiedGallery } from "@/lib/gallery-server";
import { SITE_URL } from "@/lib/public-seo";

const key = "ce019fd26ad741069df44587ea652eef";
const interval = 15 * 60_000;

async function notifyGalleryChanges(stateFile: string) {
  let previous: Record<string, string> = {};
  try {
    previous = JSON.parse(await readFile(stateFile, "utf8"));
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
  }

  // Use the same verified public records and canonical slugs as the gallery.
  // A failed verification aborts the run before any deletions are reported.
  const planets = galleryPlanets((await verifiedGallery()).map(galleryCard));
  const current: Record<string, string> = {};
  for (const planet of planets) {
    const cards = planet.cards.slice().sort((a, b) => a.id.localeCompare(b.id));
    current[planet.slug] = createHash("sha256").update(JSON.stringify(cards)).digest("hex");
  }
  const changed = [...new Set([...Object.keys(previous), ...Object.keys(current)])]
    .filter(slug => previous[slug] !== current[slug]);
  if (!changed.length) return;

  const urlList = [SITE_URL + "/gallery", SITE_URL + "/gallery/planets",
    ...changed.map(slug => SITE_URL + "/gallery/planets/" + slug)];
  const response = await fetch("https://api.indexnow.org/indexnow", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ host: new URL(SITE_URL).host, key, urlList }),
    signal: AbortSignal.timeout(20_000),
  });
  if (![200, 202].includes(response.status)) throw new Error(`IndexNow HTTP ${response.status}`);
  const temp = stateFile + "." + process.pid + ".tmp";
  await writeFile(temp, JSON.stringify(current), { mode: 0o600 });
  await rename(temp, stateFile);
  console.info(`IndexNow received ${urlList.length} gallery URLs (HTTP ${response.status})`);
}

export function startGalleryIndexNow() {
  const root = process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT;
  if (!root || process.env.NODE_ENV !== "production" || process.env.NEXT_PUBLIC_APP_URL?.replace(/\/$/, "") !== SITE_URL) return;
  const stateFile = join(/* turbopackIgnore: true */ root, "indexnow-gallery.json");
  async function run() {
    try { await notifyGalleryChanges(stateFile); }
    catch (error) { console.error("Gallery IndexNow will retry", error); }
    finally { setTimeout(run, interval).unref(); }
  }
  setTimeout(run, 30_000).unref();
}
