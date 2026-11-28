import { nasaPlanetId, planetFactRows, planetScale, significant, unitSymbol, type PlanetFacts } from "./planet-fact-text.ts";

/** One rendition of a NASA image, hot-linked from NASA with its pixel size. */
export type PlanetImageSize = { url: string; width: number; height: number };
/** NASA's artwork for a planet. `generic` marks a rendering NASA uses for every planet of the type. */
export type PlanetImage = { hero: PlanetImageSize; grid: PlanetImageSize; credit: string; generic: boolean };
/** What a planet card shows beyond the gallery's own counts. Plain JSON, so it passes from server pages to the browser. */
export type PlanetCatalogEntry = { facts: PlanetFacts | null; type?: string; subtitle?: string; description?: string; image?: PlanetImage };
/** A saved catalog entry. `complete` is false when a source failed, so the entry is asked for again sooner. */
export type StoredPlanet = { saved: number; complete: boolean; entry: PlanetCatalogEntry };

export const CATALOG_KEEP = 7 * 86_400_000, CATALOG_RETRY = 900_000;
/** The saved file's format. Version 2 added the orbit's eccentricity, inclination and argument of periastron to the facts. */
export const CATALOG_VERSION = 3;
const EARTH_RADII_PER_JUPITER = 11.209, LIGHT_YEARS_PER_PARSEC = 3.26156;
const PLANET_TYPES = ["Gas Giant", "Neptune-like", "Super Earth", "Terrestrial"];
const ENTITIES: Record<string, string> = { amp: "&", quot: "\"", apos: "'", lt: "<", gt: ">", nbsp: " ", ndash: "–", mdash: "—", rsquo: "’", lsquo: "‘", rdquo: "”", ldquo: "“", hellip: "…" };

/** Plain text from a catalog field: tags removed, entities decoded, spaces collapsed. Undefined when empty, too long or holding markup after decoding. */
export function catalogText(value: unknown, max: number): string | undefined {
  if (typeof value !== "string" || value.length > max * 4) return undefined;
  const text = value.replace(/<[^>]*>/g, " ")
    .replace(/&#(\d{1,6});/g, (_, code) => { const point = Number(code); return point > 31 && point < 0x110000 ? String.fromCodePoint(point) : " "; })
    .replace(/&([a-z]+);/gi, (match, name) => ENTITIES[name.toLowerCase()] ?? match)
    .replace(/\s+/g, " ").trim();
  return text && text.length <= max && !/[\u0000-\u001f\u007f<>]/.test(text) ? text : undefined;
}

/** A saved entry is used for seven days. One saved while a source was failing is asked for again after 15 minutes. */
export function catalogEntryFresh(stored: Pick<StoredPlanet, "saved" | "complete"> | undefined, now: number) {
  if (!stored || !Number.isFinite(stored.saved) || stored.saved > now + 60_000) return false;
  return now - stored.saved < (stored.complete ? CATALOG_KEEP : CATALOG_RETRY);
}

/**
 * The entries in a saved catalog file. Anything that is not a saved entry is dropped; a damaged file gives an empty catalog.
 * Entries from an older format are kept so cards still show, and are dated at zero so each is looked up again.
 */
export function storedCatalog(raw: unknown): Map<string, StoredPlanet> {
  const found = new Map<string, StoredPlanet>();
  if (!raw || typeof raw !== "object" || ![1, 2, CATALOG_VERSION].includes((raw as { version?: unknown }).version as number)) return found;
  const current = (raw as { version?: unknown }).version === CATALOG_VERSION;
  const entries = (raw as { entries?: unknown }).entries;
  if (!entries || typeof entries !== "object" || Array.isArray(entries)) return found;
  for (const [key, value] of Object.entries(entries)) {
    const item = value as Partial<StoredPlanet> | null;
    if (!item || typeof item !== "object" || typeof item.saved !== "number" || typeof item.complete !== "boolean") continue;
    const entry = item.entry;
    if (!entry || typeof entry !== "object" || (entry.facts !== null && (typeof entry.facts !== "object" || typeof entry.facts.name !== "string"))) continue;
    if (found.size < 2000) found.set(key, { saved: current ? item.saved : 0, complete: item.complete, entry });
  }
  return found;
}

/** NASA's catalog text for a planet, with the id of its picture. Empty when the reply does not hold the planet. */
export function nasaPlanetEntry(name: string, reply: unknown): { type?: string; subtitle?: string; description?: string; media?: number } {
  const id = nasaPlanetId(name);
  if (!Array.isArray(reply)) return {};
  const found = reply.find(item => item && typeof item === "object" && (item as { acf?: { exo_id?: unknown } }).acf?.exo_id === id) as
    { featured_media?: unknown; acf: Record<string, unknown> } | undefined;
  if (!found) return {};
  const type = PLANET_TYPES.find(known => known.toLowerCase() === catalogText(found.acf.planet_type, 40)?.toLowerCase());
  const entry = { type, subtitle: catalogText(found.acf.subtitle, 140),
    description: catalogText(found.acf.short_description, 700) ?? catalogText(found.acf.derived_description, 700),
    media: typeof found.featured_media === "number" && Number.isInteger(found.featured_media) && found.featured_media > 0 ? found.featured_media : undefined };
  for (const key of Object.keys(entry) as (keyof typeof entry)[]) if (entry[key] === undefined) delete entry[key];
  return entry;
}

const RESTRICTED = /©|\(c\)|copyright|rights reserved|permission|licen[cs]|non-?commercial|\bnc\b|getty|shutterstock|alamy|istock|adobe stock|science photo library|reuters|\bafp\b|associated press/i;

const CATALOG_ART = /^https:\/\/assets\.science\.nasa\.gov\/dynamicimage\/assets\/science\/astro\/exo-explore\//;

/**
 * The credit line for a NASA media record's image, or null. A record's own credit is
 * used; a record without one gives null unless the picture is from NASA's Exoplanet
 * Catalog. A credit that names a rights holder or a licence condition gives null. A caption's credit is
 * everything after "Credit:", and one too long to show whole is not cut short.
 */
export function nasaImageCredit(media: unknown): string | null {
  if (!media || typeof media !== "object") return null;
  const record = media as Record<string, unknown>;
  const meta = ((record.media_details as Record<string, unknown> | undefined)?.image_meta ?? {}) as Record<string, unknown>;
  const caption = catalogText((record.caption as { rendered?: unknown } | undefined)?.rendered, 2000);
  if (catalogText(meta.copyright, 200)) return null;
  const stated = [record.nasa_hds_core_meta_image_credit, record.credits, meta.credit, caption?.match(/(?:image\s+)?credits?:\s*(.+)$/i)?.[1]]
    .map(value => catalogText(value, 120)?.replace(/^(?:image\s+)?credits?:\s*/i, "").replace(/[\s.]+$/, "")).find(value => value && value.length >= 2);
  if (caption && RESTRICTED.test(caption)) return null;
  if (stated) return RESTRICTED.test(stated) ? null : stated;
  // NASA's Exoplanet Catalog pictures carry no credit in their records. The catalog is produced at JPL.
  return typeof record.source_url === "string" && CATALOG_ART.test(record.source_url) ? "NASA/JPL-Caltech" : null;
}

function rendition(value: unknown): PlanetImageSize | null {
  if (!value || typeof value !== "object") return null;
  const { source_url: url, width, height } = value as Record<string, unknown>;
  if (typeof url !== "string" || url.length > 400 || typeof width !== "number" || typeof height !== "number") return null;
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 200 || height < 100 || width > 8000 || height > 8000) return null;
  try {
    const address = new URL(url);
    return address.protocol === "https:" && /^(?:assets\.)?science\.nasa\.gov$/.test(address.hostname) && !/["'<>\s]/.test(url) ? { url: address.href, width, height } : null;
  } catch { return null; }
}

/** The picture in a NASA media record at the sizes the cards use, or null when it has no usable credit, is not an image or is not served by NASA. */
export function nasaImage(media: unknown): PlanetImage | null {
  const credit = nasaImageCredit(media);
  if (!credit) return null;
  const record = media as Record<string, unknown>;
  if (typeof record.mime_type !== "string" || !/^image\/(?:jpeg|png|webp)$/.test(record.mime_type)) return null;
  const details = (record.media_details ?? {}) as Record<string, unknown>, sizes = (details.sizes ?? {}) as Record<string, unknown>;
  const full = rendition({ source_url: record.source_url, width: details.width, height: details.height });
  const hero = rendition(sizes.large) ?? full, grid = rendition(sizes["card-sm"]) ?? rendition(sizes.medium_large) ?? rendition(sizes.medium) ?? hero;
  if (!hero || !grid) return null;
  return { hero, grid, credit, generic: /\/assets\/content\/planets\//.test(hero.url) };
}

/** "Artist's rendering of WASP-12 b. Credit: NASA." A rendering shared by a planet type says so. */
export function planetImageAlt(name: string, image: Pick<PlanetImage, "credit" | "generic">, type?: string) {
  const subject = image.generic ? `${type ? `a ${type.toLowerCase()} planet` : "a planet"}, used by NASA for ${name}` : name;
  return `Artist's rendering of ${subject}. Credit: ${image.credit}.`;
}

export type PlanetStat = { key: "radius" | "year" | "temperature" | "distance"; label: string; value: string; unit: string; detail?: string };

/** The few facts a card shows large, in order: size, length of year, temperature, distance. Missing facts are skipped. */
export function planetStats(facts: PlanetFacts | null | undefined, limit = 4): PlanetStat[] {
  if (!facts) return [];
  const stats: PlanetStat[] = [];
  const radius = planetScale(facts.radiusEarth, facts.radiusJupiter, EARTH_RADII_PER_JUPITER);
  if (radius) stats.push({ key: "radius", label: "Radius", value: significant(radius.value), unit: unitSymbol("R", radius.body) });
  const days = facts.periodDays;
  if (days !== undefined) stats.push(days < 1 ? { key: "year", label: "Year length", value: significant(days * 24), unit: "hours" }
    : days < 730 ? { key: "year", label: "Year length", value: significant(days), unit: "days" }
    : { key: "year", label: "Year length", value: significant(days / 365.25), unit: "Earth years" });
  if (facts.temperatureK !== undefined) stats.push({ key: "temperature", label: "Equilibrium temperature", value: significant(facts.temperatureK), unit: "K",
    detail: `${Math.round(facts.temperatureK - 273.15).toLocaleString("en-US").replace("-", "−")} °C` });
  if (facts.distanceParsecs !== undefined) stats.push({ key: "distance", label: "Distance from Earth", value: significant(facts.distanceParsecs * LIGHT_YEARS_PER_PARSEC), unit: "light-years" });
  return stats.slice(0, limit);
}

/** The archive rows that the large stats do not already show. */
export function remainingFactRows(facts: PlanetFacts, shownName?: string) {
  const shown = new Set(planetStats(facts).flatMap(stat => stat.key === "radius" ? ["Radius"] : stat.key === "year" ? ["Orbital period"] : stat.key === "temperature" ? ["Equilibrium temperature"] : []));
  return planetFactRows(facts, shownName).filter(([label]) => !shown.has(label));
}

type Rgb = [number, number, number];
const rgb = (hex: string): Rgb => [1, 3, 5].map(at => parseInt(hex.slice(at, at + 2), 16)) as Rgb;
const hex = (color: Rgb) => `#${color.map(part => Math.round(Math.min(255, Math.max(0, part))).toString(16).padStart(2, "0")).join("")}`;
/** A colour part of the way from one hex colour to another. */
export function mixColor(from: string, to: string, amount: number) {
  const a = rgb(from), b = rgb(to), t = Math.min(1, Math.max(0, amount));
  return hex([0, 1, 2].map(part => a[part] + (b[part] - a[part]) * t) as Rgb);
}
function ramp(stops: [number, string][], value: number) {
  if (value <= stops[0][0]) return stops[0][1];
  for (let index = 1; index < stops.length; index++) {
    const [at, color] = stops[index], [before, previous] = stops[index - 1];
    if (value <= at) return mixColor(previous, color, (value - before) / (at - before));
  }
  return stops[stops.length - 1][1];
}
const PLANET_RAMP: [number, string][] = [[150, "#8ea6c4"], [450, "#9aa9b8"], [800, "#c9a26a"], [1200, "#dc8a3c"], [1700, "#d9532c"], [2300, "#ee7a52"], [3200, "#ffe0cf"]];
const STAR_RAMP: [number, string][] = [[2600, "#ff8a4d"], [3500, "#ffac6b"], [4500, "#ffcf9a"], [5800, "#fff1dc"], [6600, "#f7f5ff"], [8000, "#d5e0ff"], [11000, "#b4c8ff"]];
export const UNKNOWN_PLANET_COLOR = "#8b96a8";

/** A planet's colour from its equilibrium temperature: cool blue-grey, warm amber, hot red, then red-white. Grey when the temperature is unknown. */
export function temperatureColor(kelvin: number | undefined) {
  return kelvin === undefined || !Number.isFinite(kelvin) ? UNKNOWN_PLANET_COLOR : ramp(PLANET_RAMP, kelvin);
}
/** The colour of a star's light from its effective temperature: orange for cool stars, white near the Sun's, blue-white for hot ones. */
export function starColor(kelvin: number | undefined) {
  return kelvin === undefined || !Number.isFinite(kelvin) ? "#fff1dc" : ramp(STAR_RAMP, kelvin);
}

/** How the generated planet is drawn: its colour, its star's light, cloud bands for giants and a number that varies the texture by planet. */
export function planetLook(name: string, entry: Pick<PlanetCatalogEntry, "facts" | "type"> | null | undefined) {
  const facts = entry?.facts, radius = facts?.radiusEarth ?? (facts?.radiusJupiter === undefined ? undefined : facts.radiusJupiter * EARTH_RADII_PER_JUPITER);
  const banded = entry?.type ? entry.type === "Gas Giant" || entry.type === "Neptune-like" : radius !== undefined && radius >= 3.5;
  let seed = 7;
  for (const letter of name) seed = (seed * 31 + letter.codePointAt(0)!) % 9973;
  return { color: temperatureColor(facts?.temperatureK), star: starColor(facts?.starTemperatureK), banded, seed: seed + 1,
    glow: facts?.temperatureK === undefined ? 0 : Math.min(1, Math.max(0, (facts.temperatureK - 1200) / 1500)) };
}

/** Background stars for the generated picture, from the planet's number, so a planet always gets the same sky. */
export function planetSky(seed: number, count = 44) {
  const sky: { x: number; y: number; r: number; o: number }[] = [];
  let state = Math.max(1, Math.floor(seed));
  const random = () => (state = (state * 16807) % 2147483647) / 2147483647;
  for (let index = 0; index < count; index++) sky.push({ x: random() * 400, y: random() * 300, r: .35 + random() * .9, o: .25 + random() * .6 });
  return sky;
}

/** The planet's disc beside Earth's or Jupiter's, whichever is nearer in size. The larger disc is 1 and the other is its true fraction. */
export function sizeComparison(facts: PlanetFacts | null | undefined): { body: "Earth" | "Jupiter"; planet: number; reference: number } | null {
  const radius = facts?.radiusEarth ?? (facts?.radiusJupiter === undefined ? undefined : facts.radiusJupiter * EARTH_RADII_PER_JUPITER);
  if (radius === undefined) return null;
  const body = radius >= Math.sqrt(EARTH_RADII_PER_JUPITER) ? "Jupiter" : "Earth", reference = body === "Jupiter" ? EARTH_RADII_PER_JUPITER : 1;
  const largest = Math.max(radius, reference);
  return { body, planet: radius / largest, reference: reference / largest };
}

/** "5 verified light curves from 3 observers, 2017-02-25 to 2026-07-22": what the gallery holds for a planet, in one line. */
export function contributionLine(lightCurves: number, observers: number, first?: string | null, last?: string | null) {
  const dates = !first ? "" : !last || first === last ? `, ${first}` : `, ${first} to ${last}`;
  return `${counted(lightCurves, "verified light curve")} from ${counted(observers, "observer")}${dates}`;
}

/** "5 light curves", "1 observer". */
export function counted(count: number, noun: string) {
  return `${count.toLocaleString("en-US")} ${noun}${count === 1 ? "" : "s"}`;
}
