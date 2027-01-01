import { candidateCatalogParameters } from "@/lib/candidate-catalog";
import { planetIdentities, snapshotTarget, UnresolvedPlanet } from "@/lib/planet-identity";
import { candidateParametersRequired, isCandidate, validatePlanetParameters } from "@/lib/planet-parameters";
import { compositeAtmospheres, transitEphemerides } from "@/lib/transit-ephemerides";
import { archiveTransitCoverage, exoticEphemeris, type TransitRow } from "@/lib/transit-window";

type Run = { target: string; host?: string | null; start?: string; end?: string };
const review = (error: string, temporary = false) => Response.json({ review: true, error, temporary },
  { status: 409, headers: { "Cache-Control": "private, no-store" } });
const unavailable = () => review("Catalog lookup unavailable. Auto mode will retry.", true);
let pendingFits = 0;

function fitRequirements(rows: TransitRow[], name: string) {
  const measurements = rows.filter(row => row.pl_name === name && row.tran_flag === 1);
  const has = (key: string) => measurements.some(row => typeof row[key] === "number" && Number.isFinite(row[key])
    && !row[`${key}lim`] && (row[key] > 0 || key === "st_logg"));
  //exotic can derive both ratios
  if (!(has("pl_trandep") || has("pl_ratror") || has("pl_radj") && has("st_rad"))
      || !(has("pl_ratdor") || has("st_mass") && has("st_rad"))) return;
  const missing = ["st_teff", "st_logg"].filter(key => !has(key));
  const host = measurements[0]?.hostname;
  if (missing.length && (typeof host !== "string" || !host.trim() || measurements.some(row =>
    row.hostname !== host || missing.some(key => row[key] != null || row[`${key}lim`])))) return;
  return { name, host, missing };
}

function measured(row: TransitRow, key: string) {
  const value = row[key], upper = row[`${key}err1`], lower = row[`${key}err2`];
  return row[`${key}lim`] === 0 && typeof value === "number" && Number.isFinite(value)
    && (key === "st_teff" ? value > 0 : value >= -1 && value <= 6)
    && typeof upper === "number" && Number.isFinite(upper) && upper > 0
    && typeof lower === "number" && Number.isFinite(lower) && lower < 0;
}

async function confirmedNames(query: string) {
  let early: { names: string[]; rows: Promise<TransitRow[] | null> } | undefined;
  const identities = await planetIdentities(query, names => {
    if (!names.length || names.length > 12 || pendingFits >= 4) return;
    pendingFits++;
    const rows = transitEphemerides(names, true).catch(() => null).finally(() => { pendingFits--; });
    early = { names, rows };
  });
  const planets = identities.map(planet => planet.name);
  //use only the verified planet set
  if (early && JSON.stringify([...early.names].sort()) === JSON.stringify([...planets].sort()))
    return { planets, rows: await early.rows };
  return { planets };
}

let warming = 0;
//overlap public lookups with frame delivery
export async function warmAutoTarget(name: unknown) {
  if (typeof name !== "string" || !name || name.length > 80 || warming >= 2 || pendingFits >= 3) return;
  const target = snapshotTarget(name);
  if (!target || isCandidate(target)) return;
  warming++;
  try {
    const { planets, rows } = await confirmedNames(target);
    if (rows === undefined && planets.length) await transitEphemerides(planets, true);
  } catch { /*import repeats unavailable checks*/ }
  finally { warming--; }
}

//check listing before reserving source storage
export async function autoImportCheck(run: Run, onPublished?: (planet: string) => void) {
  const target = run.target.replace(/(?:[_ ]field[_ ]cent(?:er|re)|[_ ]fld\d+)$/i, "").trim();
  let incomplete: Response | undefined;
  if (isCandidate(target)) {
    try {
      const catalog = await candidateCatalogParameters(target);
      const warning = catalog.warnings.find(text => text.includes("false positive"));
      if (warning) return review(warning);
      try { validatePlanetParameters(catalog.values, target); return; }
      catch {
        incomplete = catalog.warnings.some(text => text.includes("could not be checked")) ? unavailable() : review(candidateParametersRequired);
      }
    } catch { incomplete = unavailable(); }
  }

  //confirmed aliases can resolve incomplete candidates
  try {
    const { planets, rows: early } = await confirmedNames(target).catch(async error => {
      if (!incomplete && run.host && run.host !== target && !/[\d\s][b-z]$/.test(target)) return confirmedNames(run.host);
      throw error;
    });
    if (!planets.length) return incomplete ?? review("Planet not identified. Review the target name.");
    if (early === null) return unavailable();
    const rows = early ?? await transitEphemerides(planets, true);
    const timed = planets.flatMap(name => {
      const timing = exoticEphemeris(rows, name);
      return timing ? [{ name, coverage: run.start && run.end ? archiveTransitCoverage(run.start, run.end, timing) : null }] : [];
    });
    //prefer matches without rejecting uncertain forecasts
    const matching = timed.filter(({ coverage }) => coverage && !["none", "duration-unknown"].includes(coverage.kind));
    const fits = (matching.length ? matching : timed).map(({ name }) => fitRequirements(rows, name)).filter(fit => fit !== undefined);
    const complete = fits.find(fit => !fit.missing.length);
    if (complete) { onPublished?.(complete.name); return; }
    if (fits.length) {
      const stars = await compositeAtmospheres(fits.map(fit => fit.name));
      const filled = fits.find(fit => stars.some(row => row.tran_flag === 1 && row.pl_name === fit.name
        && row.hostname === fit.host && fit.missing.every(key => measured(row, key))));
      if (filled) { onPublished?.(filled.name); return; }
    }
    return incomplete ?? review("Published transit timing or fit parameters are missing.");
  } catch (error) {
    return error instanceof UnresolvedPlanet ? incomplete ?? review("Planet not identified. Review the target name.") : unavailable();
  }
}
