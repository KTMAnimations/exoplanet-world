import "server-only";
import { mkdir, readFile, rename, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { planetKey } from "./gallery.ts";
import { catalogJson, planetFacts } from "./planet-facts.ts";
import { nasaPlanetId } from "./planet-fact-text.ts";
import { CATALOG_VERSION, catalogEntryFresh, nasaImage, nasaPlanetEntry, storedCatalog, type PlanetCatalogEntry, type StoredPlanet } from "./planet-card.ts";

const NASA = "https://science.nasa.gov/wp-json/wp/v2";
const WAIT = 4000, LOOKUP_LIMIT = 15_000, ACTIVE_LIMIT = 2, QUEUE_LIMIT = 400;
const file = () => join(/*keep turbopack from tracing this path*/ (process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? join(process.cwd(), "runtime", "data"), "planet-catalog.json");

let entries: Map<string, StoredPlanet> | undefined, loading: Promise<Map<string, StoredPlanet>> | undefined;
let active = 0, saving: Promise<void> | undefined, unsaved = false;
const queue: (() => void)[] = [];
const pending = new Map<string, Promise<PlanetCatalogEntry | null>>();

//saved catalog read once from disk
function saved() {
  if (entries) return Promise.resolve(entries);
  loading ??= readFile(file(), "utf8").then(text => storedCatalog(JSON.parse(text))).catch(() => new Map<string, StoredPlanet>())
    .then(found => { entries = found; return found; });
  return loading;
}

//one write at a time, drop failures
function save() {
  unsaved = true;
  saving ??= (async () => {
    while (unsaved) {
      unsaved = false;
      try {
        const path = file(), temporary = `${path}.${process.pid}.tmp`;
        await mkdir(join(path, ".."), { recursive: true });
        await writeFile(temporary, JSON.stringify({ version: CATALOG_VERSION, entries: Object.fromEntries(entries ?? []) }));
        await rename(temporary, path);
      } catch { /*next refresh writes again*/ }
    }
  })().finally(() => { saving = undefined; });
}

//archive facts then nasa text and picture
async function lookup(name: string): Promise<{ entry: PlanetCatalogEntry; complete: boolean }> {
  const facts = await planetFacts(name);
  if (!facts) return { entry: { facts: null }, complete: false };
  const entry: PlanetCatalogEntry = { facts };
  try {
    const url = new URL(`${NASA}/exoplanet`);
    url.search = new URLSearchParams({ exo_id: nasaPlanetId(facts.name),
      _fields: "featured_media,acf.exo_id,acf.planet_type,acf.subtitle,acf.short_description,acf.derived_description" }).toString();
    const { media, ...text } = nasaPlanetEntry(facts.name, await catalogJson(url, WAIT));
    Object.assign(entry, text);
    if (media) {
      const record = new URL(`${NASA}/media/${media}`);
      record.search = new URLSearchParams({ _fields: "source_url,mime_type,caption,credits,nasa_hds_core_meta_image_credit,media_details" }).toString();
      const image = nasaImage(await catalogJson(record, WAIT));
      if (image) entry.image = image;
    }
    return { entry, complete: true };
  } catch {
    return { entry, complete: false };
  }
}

//two lookups at once, shared per planet
function refresh(key: string, name: string): Promise<PlanetCatalogEntry | null> {
  let request = pending.get(key);
  if (request) return request;
  if (queue.length >= QUEUE_LIMIT) return Promise.resolve(null);
  request = (async () => {
    if (active >= ACTIVE_LIMIT) await new Promise<void>(resolve => queue.push(resolve));
    else active++;
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      const found = await Promise.race([lookup(name), new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), LOOKUP_LIMIT); })]);
      if (!found) return null;
      const before = entries?.get(key);
      //failed lookup keeps earlier saved facts
      const entry = found.complete || !before ? found.entry : { ...before.entry, ...found.entry, facts: found.entry.facts ?? before.entry.facts };
      entries?.set(key, { saved: Date.now(), complete: found.complete, entry });
      save();
      return entry;
    } catch {
      return null;
    } finally {
      clearTimeout(timer);
      const next = queue.shift();
      if (next) next(); else active--;
      pending.delete(key);
    }
  })();
  pending.set(key, request);
  return request;
}

const usable = (name: unknown): name is string => typeof name === "string" && Boolean(name.trim()) && name.length <= 80 && !/[\u0000-\u001f\u007f/\\]/.test(name);

//saved entries now, stale ones refresh later
export async function planetCatalog(names: string[]): Promise<Record<string, PlanetCatalogEntry>> {
  const found: Record<string, PlanetCatalogEntry> = {};
  try {
    const catalog = await saved(), now = Date.now();
    for (const name of names) {
      if (!usable(name)) continue;
      const key = planetKey(name), stored = catalog.get(key);
      if (stored) found[key] = stored.entry;
      if (!catalogEntryFresh(stored, now)) void refresh(key, name.normalize("NFKC").trim());
    }
  } catch { /*cards show without catalog data*/ }
  return found;
}

//saved entry now, first lookup waits briefly
export async function planetCatalogEntry(name: string, wait = 2500): Promise<PlanetCatalogEntry | null> {
  try {
    if (!usable(name)) return null;
    const key = planetKey(name), stored = (await saved()).get(key);
    if (catalogEntryFresh(stored, Date.now())) return stored!.entry;
    const request = refresh(key, name.normalize("NFKC").trim());
    if (stored) return stored.entry;
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      return await Promise.race([request, new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), wait); })]);
    } finally { clearTimeout(timer); }
  } catch {
    return null;
  }
}
