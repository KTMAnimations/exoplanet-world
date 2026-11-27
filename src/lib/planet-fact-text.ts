import { planetKey, type GalleryCard } from "./gallery.ts";

/** Checked values for one planet from the NASA Exoplanet Archive. A value the archive lacks is absent. */
export type PlanetFacts = {
  name: string; host?: string; method?: string; year?: number; facility?: string;
  periodDays?: number; radiusEarth?: number; radiusJupiter?: number;
  massEarth?: number; massJupiter?: number; minimumMass?: boolean;
  temperatureK?: number; orbitAu?: number; depthPercent?: number; durationHours?: number;
  /** Orbit shape and tilt: eccentricity, inclination to the sky plane and argument of periastron, in degrees. Only measurements; an upper limit on eccentricity is kept apart. */
  eccentricity?: number; eccentricityBelow?: number; inclinationDeg?: number; periastronDeg?: number;
  starTemperatureK?: number; starRadiusSun?: number; starMassSun?: number;
  distanceParsecs?: number; magnitudeV?: number; stars?: number; planets?: number; ra?: number; dec?: number;
  /** Pages NASA lists for this planet. Present only when NASA's catalog returned them. */
  catalogUrl?: string; eyesUrl?: string;
};

/** pscomppars columns read for a planet page. The provenance, limit and reference columns decide whether a mass or radius is a measurement. */
export const PLANET_FACT_COLUMNS = ["pl_name", "hostname", "discoverymethod", "disc_year", "disc_facility", "pl_orbper", "pl_rade", "pl_radj",
  "pl_bmasse", "pl_bmassj", "pl_eqt", "pl_orbsmax", "pl_trandep", "pl_trandur", "st_teff", "st_rad", "st_mass", "sy_dist", "sy_vmag",
  "sy_snum", "sy_pnum", "ra", "dec", "pl_orbeccen", "pl_orbincl", "pl_orblper", "pl_orbeccenlim", "pl_orbincllim", "pl_orblperlim", "pl_bmassprov", "pl_bmasselim", "pl_radelim", "pl_bmasse_reflink", "pl_rade_reflink"] as const;

const EARTH_RADII_PER_JUPITER = 11.209, EARTH_MASSES_PER_JUPITER = 317.83, LIGHT_YEARS_PER_PARSEC = 3.26156;

/** The facts in one pscomppars row. Values outside a physical range are dropped; a row without a usable planet name gives null. */
export function planetFactsFromRow(row: unknown, year = new Date().getUTCFullYear()): PlanetFacts | null {
  if (!row || typeof row !== "object" || Array.isArray(row)) return null;
  const values = row as Record<string, unknown>;
  const text = (key: string) => {
    const value = values[key];
    if (typeof value !== "string") return undefined;
    const clean = value.trim().replace(/\s+/g, " ");
    return clean && clean.length <= 120 && !/[\u0000-\u001f\u007f<>]/.test(value) ? clean : undefined;
  };
  // min is exclusive unless `inclusive` is set; max is always inclusive.
  const number = (key: string, min: number, max: number, inclusive = false) => {
    const value = values[key];
    return typeof value === "number" && Number.isFinite(value) && (inclusive ? value >= min : value > min) && value <= max ? value : undefined;
  };
  const whole = (key: string, min: number, max: number) => {
    const value = number(key, min, max, true);
    return value !== undefined && Number.isInteger(value) ? value : undefined;
  };
  const name = text("pl_name");
  if (!name || name.length > 80) return null;
  // The composite table fills a missing mass or radius from a mass-radius relation and stores upper limits beside measurements.
  const calculated = (key: string) => typeof values[key] === "string" && /calculated/i.test(values[key] as string);
  const measured = (limit: string, reference: string) => (values[limit] === 0 || values[limit] === null || values[limit] === undefined) && !calculated(reference);
  // A limit flag of 1 or −1 marks an upper or lower limit, not a measured value.
  const isValue = (limit: string) => values[limit] === 0 || values[limit] === null || values[limit] === undefined;
  const provenance = text("pl_bmassprov")?.toLowerCase().replace(/[^a-z]/g, "");
  const massKind = provenance === "mass" ? "mass" : provenance === "msini" ? "minimum" : null;
  const hasMass = massKind !== null && measured("pl_bmasselim", "pl_bmasse_reflink");
  const hasRadius = measured("pl_radelim", "pl_rade_reflink");
  const facts: PlanetFacts = {
    name, host: text("hostname"), method: text("discoverymethod"), year: whole("disc_year", 1980, year + 1), facility: text("disc_facility"),
    periodDays: number("pl_orbper", 0, 1e9),
    radiusEarth: hasRadius ? number("pl_rade", 0, 1000) : undefined, radiusJupiter: hasRadius ? number("pl_radj", 0, 100) : undefined,
    massEarth: hasMass ? number("pl_bmasse", 0, 30_000) : undefined, massJupiter: hasMass ? number("pl_bmassj", 0, 100) : undefined,
    minimumMass: hasMass && massKind === "minimum" ? true : undefined,
    temperatureK: number("pl_eqt", 0, 10_000), orbitAu: number("pl_orbsmax", 0, 100_000),
    depthPercent: number("pl_trandep", 0, 100), durationHours: number("pl_trandur", 0, 1000),
    eccentricity: isValue("pl_orbeccenlim") ? number("pl_orbeccen", 0, .99, true) : undefined,
    eccentricityBelow: values.pl_orbeccenlim === 1 ? number("pl_orbeccen", 0, .99) : undefined,
    inclinationDeg: isValue("pl_orbincllim") ? number("pl_orbincl", 0, 180, true) : undefined,
    periastronDeg: isValue("pl_orblperlim") ? number("pl_orblper", -360, 360, true) : undefined,
    starTemperatureK: number("st_teff", 500, 200_000), starRadiusSun: number("st_rad", 0, 2000), starMassSun: number("st_mass", 0, 300),
    distanceParsecs: number("sy_dist", 0, 100_000), magnitudeV: number("sy_vmag", -2, 40, true),
    stars: whole("sy_snum", 1, 10), planets: whole("sy_pnum", 1, 20),
  };
  const ra = number("ra", 0, 360, true), dec = number("dec", -90, 90, true);
  if (ra !== undefined && ra < 360 && dec !== undefined) { facts.ra = ra; facts.dec = dec; }
  if (facts.minimumMass && facts.massEarth === undefined && facts.massJupiter === undefined) delete facts.minimumMass;
  // Undefined keys are removed so the facts pass to the browser as plain JSON.
  for (const key of Object.keys(facts) as (keyof PlanetFacts)[]) if (facts[key] === undefined) delete facts[key];
  return facts;
}

/** "2,580", "1.90", "0.0234": a number at a fixed count of significant figures. */
export function significant(value: number, digits = 3) {
  return new Intl.NumberFormat("en-US", { minimumSignificantDigits: digits, maximumSignificantDigits: digits }).format(value);
}

/** A size in Earth units below 0.3 of Jupiter's and in Jupiter units from there up. */
export function planetScale(earth: number | undefined, jupiter: number | undefined, earthsPerJupiter: number): { value: number; body: "Earth" | "Jupiter" } | null {
  const inJupiters = jupiter ?? (earth === undefined ? undefined : earth / earthsPerJupiter);
  if (inJupiters === undefined) return null;
  return inJupiters < 0.3 ? { value: earth ?? inJupiters * earthsPerJupiter, body: "Earth" } : { value: inJupiters, body: "Jupiter" };
}
/**
 * Unit symbols written into fact text as "R_J", "M_⊕" or "R_☉", with the words they stand for.
 * Pages draw the part after the underscore as a subscript and give readers the words.
 */
export const UNIT_WORDS: Record<string, string> = { R_J: "Jupiter radii", "R_⊕": "Earth radii", "R_☉": "solar radii", M_J: "Jupiter masses", "M_⊕": "Earth masses", "M_☉": "solar masses" };
/** "R_J" for a radius in Jupiter units, "M_⊕" for a mass in Earth units. */
export const unitSymbol = (quantity: "R" | "M", body: "Earth" | "Jupiter" | "Sun") => `${quantity}_${body === "Jupiter" ? "J" : body === "Earth" ? "⊕" : "☉"}`;
/** Fact text cut into plain text and unit symbols, in order. */
export function unitParts(text: string): (string | { letter: string; sub: string; words: string })[] {
  return text.split(/([RM]_[J⊕☉])/).filter(Boolean).map(part => UNIT_WORDS[part] ? { letter: part[0], sub: part.slice(2), words: UNIT_WORDS[part] } : part);
}
const radiusScale = (facts: PlanetFacts) => planetScale(facts.radiusEarth, facts.radiusJupiter, EARTH_RADII_PER_JUPITER);
const massScale = (facts: PlanetFacts) => planetScale(facts.massEarth, facts.massJupiter, EARTH_MASSES_PER_JUPITER);

function duration(hours: number) {
  if (hours >= 1) return `${significant(hours, 2)} hours`;
  const minutes = Math.round(hours * 60);
  return minutes >= 1 ? `${minutes} minute${minutes === 1 ? "" : "s"}` : `${significant(hours * 60, 2)} minutes`;
}

/** Label and value pairs for the facts that exist, in display order. `shownName` is the name the page uses for the planet. */
export function planetFactRows(facts: PlanetFacts, shownName?: string): [string, string][] {
  const rows: [string, string][] = [];
  if (shownName && planetKey(shownName) !== planetKey(facts.name)) rows.push(["Archive name", facts.name]);
  if (facts.periodDays !== undefined) rows.push(["Orbital period", `${significant(facts.periodDays)} days`]);
  const radius = radiusScale(facts), mass = massScale(facts);
  if (radius) rows.push(["Radius", `${significant(radius.value)} ${unitSymbol("R", radius.body)}`]);
  if (mass) rows.push([facts.minimumMass ? "Minimum mass" : "Mass", `${significant(mass.value)} ${unitSymbol("M", mass.body)}`]);
  if (facts.temperatureK !== undefined) rows.push(["Equilibrium temperature", `${significant(facts.temperatureK)} K`]);
  if (facts.orbitAu !== undefined) rows.push(["Distance from star", `${significant(facts.orbitAu)} au`]);
  if (facts.depthPercent !== undefined) rows.push(["Transit depth", `${significant(facts.depthPercent, 2)}%`]);
  if (facts.durationHours !== undefined) rows.push(["Transit duration", duration(facts.durationHours)]);
  const star = [facts.host, facts.starTemperatureK === undefined ? undefined : `${significant(facts.starTemperatureK)} K`,
    facts.starRadiusSun === undefined ? undefined : `${significant(facts.starRadiusSun)} ${unitSymbol("R", "Sun")}`,
    facts.starMassSun === undefined ? undefined : `${significant(facts.starMassSun)} ${unitSymbol("M", "Sun")}`].filter(Boolean);
  if (star.length) rows.push(["Host star", star.join(" · ")]);
  if (facts.magnitudeV !== undefined) rows.push(["Brightness", `V magnitude ${facts.magnitudeV.toFixed(1)}`]);
  if (facts.distanceParsecs !== undefined) rows.push(["Distance", `${significant(facts.distanceParsecs)} parsecs (${significant(facts.distanceParsecs * LIGHT_YEARS_PER_PARSEC)} light-years)`]);
  if (facts.ra !== undefined && facts.dec !== undefined) rows.push(["Sky position", `RA ${facts.ra.toFixed(3)}°, Dec ${facts.dec < 0 ? "−" : "+"}${Math.abs(facts.dec).toFixed(3)}°`]);
  const found = [facts.year === undefined ? undefined : String(facts.year), facts.method ? `by ${facts.method.toLowerCase()}` : undefined,
    facts.facility && (facts.year !== undefined || facts.method) ? `(${facts.facility})` : facts.facility].filter(Boolean);
  if (found.length) rows.push(["Discovered", found.join(" ")]);
  if (facts.planets !== undefined) rows.push(["Planets in system", String(facts.planets)]);
  if (facts.stars !== undefined && facts.stars > 1) rows.push(["Stars in system", String(facts.stars)]);
  return rows;
}

export function archiveOverviewUrl(name: string) {
  return `https://exoplanetarchive.ipac.caltech.edu/overview/${encodeURIComponent(name)}`;
}

/** The planet's id in NASA's exoplanet catalog and Eyes on Exoplanets: its archive name with underscores for spaces. */
export function nasaPlanetId(name: string) {
  return name.trim().replace(/\s+/g, "_");
}

/**
 * The catalog and Eyes links for a planet from NASA's catalog reply. NASA writes some
 * catalog addresses its own way ("55 Cnc e" is 55-cancri-e), so the address is read from
 * the reply. A planet NASA does not list gets no links.
 */
export function nasaPlanetLinks(name: string, reply: unknown): Pick<PlanetFacts, "catalogUrl" | "eyesUrl"> {
  const id = nasaPlanetId(name);
  if (!Array.isArray(reply)) return {};
  const entry = reply.find(item => item && typeof item === "object" && (item as { acf?: { exo_id?: unknown } }).acf?.exo_id === id) as { link?: unknown } | undefined;
  if (!entry) return {};
  const links: Pick<PlanetFacts, "catalogUrl" | "eyesUrl"> = { eyesUrl: `https://eyes.nasa.gov/apps/exo/#/planet/${encodeURIComponent(id)}` };
  if (typeof entry.link === "string" && /^https:\/\/science\.nasa\.gov\/exoplanet-catalog\/[a-z0-9]+(?:-[a-z0-9]+)*\/$/.test(entry.link)) links.catalogUrl = entry.link;
  return links;
}

/** The source link and NASA's other pages for the planet, in display order. */
export function planetFactLinks(facts: PlanetFacts): { label: string; href: string }[] {
  return [{ label: "NASA Exoplanet Archive", href: archiveOverviewUrl(facts.name) },
    ...(facts.catalogUrl ? [{ label: "NASA Exoplanet Catalog", href: facts.catalogUrl }] : []),
    ...(facts.eyesUrl ? [{ label: "View in NASA Eyes on Exoplanets", href: facts.eyesUrl }] : [])];
}

/**
 * "5 verified transit light curves of WASP-12 b, a 1.97 Jupiter-radius planet with a 1.09-day orbit. …"
 * Null when the facts add nothing or no wording fits in 160 characters, so the page keeps its own description.
 */
export function planetDescription(count: number, name: string, facts: PlanetFacts | null | undefined): string | null {
  if (!facts || count < 1) return null;
  const radius = radiusScale(facts), size = radius && `${significant(radius.value)} ${radius.body}-radius planet`;
  const orbit = facts.periodDays === undefined ? null : `${significant(facts.periodDays)}-day orbit`;
  if (!size && !orbit) return null;
  const article = size && /^(?:8|11(?:\.|$)|18(?:\.|$))/.test(size) ? "an" : "a";
  const planet = size ? `${article} ${size}${orbit ? ` with a ${orbit}` : ""}` : `a planet with a ${orbit}`;
  const lead = `${count} verified transit light curve${count === 1 ? "" : "s"} of ${name}, ${planet}`;
  return [`${lead}. Plots, fit SNR, residual scatter and AAVSO records for each observation.`,
    `${lead}. Plots, fit SNR and AAVSO records for each observation.`, `${lead}. Plots and AAVSO records.`, `${lead}.`]
    .find(text => text.length <= 160) ?? null;
}

type PlotCard = Pick<GalleryCard, "graphs">;
/** The absolute address of the newest light curve plot. Cards arrive newest first. */
export function newestPlotUrl(cards: PlotCard[], siteUrl: string): string | null {
  for (const card of cards) {
    const plot = card.graphs?.find(graph => graph.key === "lightcurve")?.url;
    if (!plot) continue;
    try {
      const url = new URL(plot, siteUrl);
      if (url.protocol === "https:") return url.href;
    } catch { /* Try the next light curve. */ }
  }
  return null;
}

type DatasetPlanet = { name: string; firstObserved: string | null; lastObserved: string | null; cards: Pick<GalleryCard, "receiptUrl">[] };
/** schema.org Dataset for a planet's light curves. Each distribution is a light curve's AAVSO record. */
export function planetDataset(planet: DatasetPlanet, url: string, description: string, siteUrl: string) {
  const records = [...new Set(planet.cards.map(card => card.receiptUrl).filter(value => typeof value === "string" && /^https:\/\/apps?\.aavso\.org\//.test(value)))];
  const coverage = !planet.firstObserved ? null : !planet.lastObserved || planet.firstObserved === planet.lastObserved
    ? planet.firstObserved : `${planet.firstObserved}/${planet.lastObserved}`;
  return {
    "@context": "https://schema.org", "@type": "Dataset", name: `${planet.name} transit light curves`, description, url,
    creator: { "@type": "Organization", "@id": `${siteUrl}/#organization`, name: "Exoplanet World", url: siteUrl },
    license: "https://creativecommons.org/licenses/by/4.0/",
    variableMeasured: "relative flux",
    ...(coverage ? { temporalCoverage: coverage } : {}),
    ...(records.length ? { distribution: records.map(contentUrl => ({ "@type": "DataDownload", contentUrl, encodingFormat: "text/html" })) } : {}),
  };
}
