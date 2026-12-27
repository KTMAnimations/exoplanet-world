import { candidateCatalogParameters } from "@/lib/candidate-catalog";
import { planetIdentities, UnresolvedPlanet } from "@/lib/planet-identity";
import { candidateParametersRequired, isCandidate, validatePlanetParameters } from "@/lib/planet-parameters";
import { transitEphemerides } from "@/lib/transit-ephemerides";
import { archiveTransitCoverage, exoticEphemeris, type TransitRow } from "@/lib/transit-window";

type Run = { target: string; host?: string | null; start?: string; end?: string };
const review = (error: string, temporary = false) => Response.json({ review: true, error, temporary },
  { status: 409, headers: { "Cache-Control": "private, no-store" } });
const unavailable = () => review("Catalog lookup unavailable. Auto mode will retry.", true);

function confirmedFit(rows: TransitRow[], name: string) {
  const measurements = rows.filter(row => row.pl_name === name && row.tran_flag === 1);
  const has = (key: string) => measurements.some(row => typeof row[key] === "number" && Number.isFinite(row[key])
    && !row[`${key}lim`] && (row[key] > 0 || key === "st_logg"));
  //exotic can derive both ratios
  return has("st_teff") && has("st_logg")
    && (has("pl_trandep") || has("pl_ratror") || has("pl_radj") && has("st_rad"))
    && (has("pl_ratdor") || has("st_mass") && has("st_rad"));
}

//check listing before reserving source storage
export async function autoImportCheck(run: Run) {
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
  const names = async (query: string) => (await planetIdentities(query)).map(planet => planet.name);
  try {
    const planets = await names(target).catch(async error => {
      if (!incomplete && run.host && run.host !== target && !/[\d\s][b-z]$/.test(target)) return names(run.host);
      throw error;
    });
    if (!planets.length) return incomplete ?? review("Planet not identified. Review the target name.");
    const rows = await transitEphemerides(planets, true);
    const timed = planets.flatMap(name => {
      const timing = exoticEphemeris(rows, name);
      return timing ? [{ name, coverage: run.start && run.end ? archiveTransitCoverage(run.start, run.end, timing) : null }] : [];
    });
    //prefer matches without rejecting uncertain forecasts
    const matching = timed.filter(({ coverage }) => coverage && !["none", "duration-unknown"].includes(coverage.kind));
    if ((matching.length ? matching : timed).some(({ name }) => confirmedFit(rows, name))) return;
    return incomplete ?? review("Published transit timing or fit parameters are missing.");
  } catch (error) {
    return error instanceof UnresolvedPlanet ? incomplete ?? review("Planet not identified. Review the target name.") : unavailable();
  }
}
