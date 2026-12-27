import { planetCatalogKey } from "./finder-chart.ts";
import { isCandidate, parameterFields, validatePlanetParameters, validParameterValue, type PlanetaryParameters, type ParameterSources } from "./planet-parameters.ts";

export type CandidateCatalog = { planet: string; values: PlanetaryParameters; sources: ParameterSources; warnings: string[] };
type Row = Record<string, unknown>;
const archive = "https://exoplanetarchive.ipac.caltech.edu";
const cache = new Map<string, { expires: number; value: CandidateCatalog }>();
const pending = new Map<string, Promise<CandidateCatalog>>();
const number = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const sameId = (a: unknown, b: unknown) => /^\d+$/.test(String(a)) && String(a).replace(/^0+/, "") === String(b).replace(/^0+/, "");

//confirmed planet with numeric catalog name
function toi406Fit(): CandidateCatalog {
  const planet = "TOI-406.01";
  const values: PlanetaryParameters = { "Planet Name": planet, "Host Star Name": "TOI-406" };
  const sources: ParameterSources = {};
  const add = (table: number, fields: Record<string, number>) => {
    for (const [column, value] of Object.entries(fields)) {
      values[column] = value;
      sources[column] = {
        label: `Lacedelli et al. (2024), Table ${table}`,
        url: "https://arxiv.org/abs/2409.11083",
        retrieved_at: "2026-12-27T00:00:00Z",
        column,
      };
    }
  };
  add(2, {
    "Target Star RA": (3 + 17 / 60 + 2.98 / 3600) * 15,
    "Target Star Dec": -(42 + 14 / 60 + 32.54 / 3600),
    "Star Effective Temperature (K)": 3392,
    "Star Effective Temperature (+) Uncertainty": 44,
    "Star Effective Temperature (-) Uncertainty": 44,
    "Star Surface Gravity (log(g))": 4.69,
    "Star Surface Gravity (+) Uncertainty": 0.04,
    "Star Surface Gravity (-) Uncertainty": 0.04,
    "Star Distance (pc)": 30.91,
    "Star Proper Motion RA (mas/yr)": 41.649,
    "Star Proper Motion DEC (mas/yr)": -412.87,
  });
  //iron abundance from nirps spectra
  add(3, {
    "Star Metallicity ([FE/H])": 0.07,
    "Star Metallicity (+) Uncertainty": 0.07,
    "Star Metallicity (-) Uncertainty": 0.07,
  });
  //use larger asymmetric errors for exotic
  add(5, {
    "Orbital Period (days)": 13.175682,
    "Orbital Period Uncertainty": 0.000017,
    "Published Mid-Transit Time (BJD-UTC)": 2457000 + 1388.570,
    "Mid-Transit Time Uncertainty": 0.001,
    "Ratio of Planet to Stellar Radius (Rp/Rs)": 0.0466,
    "Ratio of Planet to Stellar Radius (Rp/Rs) Uncertainty": 0.0011,
    "Ratio of Distance to Stellar Radius (a/Rs)": 44.6,
    "Ratio of Distance to Stellar Radius (a/Rs) Uncertainty": 3.1,
    "Orbital Inclination (deg)": 89.4,
    "Orbital Inclination (deg) Uncertainty": 0.3,
    "Orbital Eccentricity (0 if null)": 0.056,
    "Argument of Periastron (deg)": 169,
  });
  sources["Published Mid-Transit Time (BJD-UTC)"].note = "BJD_TDB = TBJD + 2457000.";
  return { planet, values: validatePlanetParameters(values, planet), sources, warnings: [] };
}

async function json(url: string, init?: RequestInit) {
  const response = await fetch(url, { ...init, cache: "no-store", signal: AbortSignal.timeout(10_000) });
  if (!response.ok) throw new Error("Catalog service unavailable");
  return response.json();
}

async function lookup(planet: string): Promise<CandidateCatalog> {
  if (!isCandidate(planet)) throw new Error("Enter a complete TOI, KOI or EPIC candidate designation.");
  const [, mission, digits, suffix] = planetCatalogKey(planet).match(/^(toi|koi|epic)(\d+)\.(\d{2})$/)!;
  const id = String(Number(digits));
  if (!Number.isSafeInteger(Number(digits))) throw new Error("Invalid candidate designation.");
  const canonical = `${mission.toUpperCase()}${mission === "epic" ? " " : "-"}${id}.${suffix}`;
  if (canonical === "TOI-406.01") return toi406Fit();
  const table = mission === "toi" ? "toi" : mission === "koi" ? "cumulative" : "k2pandc";
  const column = mission === "toi" ? "toi" : mission === "koi" ? "kepoi_name" : "epic_candname";
  const expected = mission === "toi" ? `${id}.${suffix}` : mission === "koi" ? `K${id.padStart(5, "0")}.${suffix}` : canonical;
  const where = mission === "epic"
    ? `lower(replace(replace(epic_candname,' ',''),'-','')) = '${planetCatalogKey(canonical)}' and default_flag = 1`
    : `${column} = '${expected}'`;
  const url = `${archive}/TAP/sync?${new URLSearchParams({ query: `select * from ${table} where ${where}`, format: "json" })}`;
  const rows = await json(url);
  if (!Array.isArray(rows) || rows.length > 1) throw new Error("The candidate record is ambiguous. No parameters were filled.");
  const result: CandidateCatalog = { planet: canonical, values: { "Planet Name": canonical, "Host Star Name": canonical.split(".")[0] }, sources: {}, warnings: [] };
  if (!rows.length) { result.warnings.push("No matching candidate record was found in NASA’s catalog."); return result; }
  const row: Row = rows[0];
  if (!row || typeof row !== "object" || typeof row[column] !== "string" || planetCatalogKey(row[column]) !== planetCatalogKey(expected)) throw new Error("The catalog returned a different candidate. No parameters were filled.");
  const retrieved_at = new Date().toISOString();
  const source = { label: `NASA ${mission === "koi" ? "Kepler KOI" : mission === "toi" ? "TESS TOI" : "K2 candidates"}`, url, retrieved_at };
  const put = (name: string, value: unknown, columns: string, origin = source, note?: string) => {
    const field = parameterFields.find(item => item.name === name)!;
    if (!field || !validParameterValue(field, value)) return;
    result.values[name] = field.uncertainty ? Math.abs(value as number) : value as number;
    result.sources[name] = { ...origin, column: columns, ...(note ? { note } : {}) };
  };
  const quantity = (name: string, error: string | [string, string], key: string, lower = `${key}err2`, upper = `${key}err1`, limit = `${key}lim`) => {
    if (row[limit] != null && row[limit] !== 0) return;
    put(name, row[key], key);
    if (result.values[name] == null) return;
    if (Array.isArray(error)) {
      put(error[0], number(row[upper]) ? Math.abs(row[upper]) : null, upper);
      put(error[1], number(row[lower]) ? Math.abs(row[lower]) : null, lower);
    } else if (number(row[upper]) && number(row[lower])) {
      put(error, Math.max(Math.abs(row[upper]), Math.abs(row[lower])), `${upper}, ${lower}`, source, "Larger magnitude of the catalog’s upper and lower uncertainties.");
    }
  };
  put("Target Star RA", row.ra, "ra"); put("Target Star Dec", row.dec, "dec");
  const koi = mission === "koi";
  quantity("Orbital Period (days)", "Orbital Period Uncertainty", koi ? "koi_period" : "pl_orbper", koi ? "koi_period_err2" : undefined, koi ? "koi_period_err1" : undefined);
  if (koi) {
    //bkjd is bjd minus 2454833
    put("Published Mid-Transit Time (BJD-UTC)", number(row.koi_time0bk) ? row.koi_time0bk + 2454833 : null, "koi_time0bk", source, "BJD_TDB = BKJD + 2454833.");
    if (number(row.koi_time0bk_err1) && number(row.koi_time0bk_err2)) put("Mid-Transit Time Uncertainty", Math.max(Math.abs(row.koi_time0bk_err1), Math.abs(row.koi_time0bk_err2)), "koi_time0bk_err1, koi_time0bk_err2");
  } else if (mission === "toi" || /BJD[ _-]*TDB/i.test(String(row.pl_tsystemref))) {
    quantity("Published Mid-Transit Time (BJD-UTC)", "Mid-Transit Time Uncertainty", "pl_tranmid");
  } else result.warnings.push("The K2 record does not specify a BJD_TDB epoch. Confirm the transit epoch before running.");
  if (mission !== "toi") {
    for (const [name, key] of [["Ratio of Planet to Stellar Radius (Rp/Rs)", koi ? "koi_ror" : "pl_ratror"], ["Ratio of Distance to Stellar Radius (a/Rs)", koi ? "koi_dor" : "pl_ratdor"], ["Orbital Inclination (deg)", koi ? "koi_incl" : "pl_orbincl"]]) {
      quantity(name, `${name} Uncertainty`, key, koi ? `${key}_err2` : undefined, koi ? `${key}_err1` : undefined);
    }
    const ecc = koi ? "koi_eccen" : "pl_orbeccen", omega = koi ? "koi_longp" : "pl_orblper";
    if (row[`${ecc}lim`] == null || row[`${ecc}lim`] === 0) put("Orbital Eccentricity (0 if null)", row[ecc], ecc);
    if (row[`${omega}lim`] == null || row[`${omega}lim`] === 0) put("Argument of Periastron (deg)", row[omega], omega);
  }
  for (const [name, key] of [["Star Effective Temperature", koi ? "koi_steff" : "st_teff"], ["Star Metallicity", koi ? "koi_smet" : "st_met"], ["Star Surface Gravity", koi ? "koi_slogg" : "st_logg"]]) {
    if (mission === "epic" && key === "st_met" && row.st_metratio !== "[Fe/H]") continue;
    const full = `${name} ${name.endsWith("Temperature") ? "(K)" : name.endsWith("Metallicity") ? "([FE/H])" : "(log(g))"}`;
    quantity(full, [`${name} (+) Uncertainty`, `${name} (-) Uncertainty`], key, koi ? `${key}_err2` : undefined, koi ? `${key}_err1` : undefined);
  }
  for (const [name, key] of [["Star Distance (pc)", mission === "toi" ? "st_dist" : "sy_dist"], ["Star Proper Motion RA (mas/yr)", mission === "toi" ? "st_pmra" : "sy_pmra"], ["Star Proper Motion DEC (mas/yr)", mission === "toi" ? "st_pmdec" : "sy_pmdec"]]) put(name, row[key], key);
  const disposition = row.tfopwg_disp ?? row.koi_disposition ?? row.disposition;
  if (typeof disposition === "string" && /FALSE POSITIVE|^FP$|^FA$/i.test(disposition)) result.warnings.push("NASA classifies this object as a false positive or false alarm. Review its status before reducing or submitting it.");
  const tic = mission === "toi" ? row.tid : row.tic_id;
  const filter = tic != null ? { paramName: "ID", values: [String(tic).replace(/^TIC\s*/i, "")] } : koi && row.kepid != null ? { paramName: "KIC", values: [String(row.kepid)] } : null;
  if (filter) {
    try {
      const request = { service: "Mast.Catalogs.Filtered.Tic", params: { columns: "*", filters: [filter] }, format: "json", pagesize: 2, page: 1 };
      const payload = await json("https://mast.stsci.edu/api/v0/invoke", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams({ request: JSON.stringify(request) }) });
      if (payload.status !== "COMPLETE" || !Array.isArray(payload.data)) throw new Error("TIC unavailable");
      const stars = payload.data.filter((star: Row) => star && sameId(star[filter.paramName], filter.values[0]));
      if (stars.length !== 1 || payload.data.length !== 1 || Number(payload.paging?.total ?? 1) > 1) {
        result.warnings.push("No unique TIC stellar record was found; existing candidate values were kept.");
      } else {
        const star = stars[0];
        const origin = { label: `MAST TIC ${star.ID}`, url: `https://mast.stsci.edu/portal/Mashup/Clients/Mast/Portal.html?searchQuery=TIC%20${star.ID}`, retrieved_at };
        for (const [name, key] of [["Star Effective Temperature", "Teff"], ["Star Metallicity", "MH"], ["Star Surface Gravity", "logg"]]) {
          const full = `${name} ${key === "Teff" ? "(K)" : key === "MH" ? "([FE/H])" : "(log(g))"}`;
          const upper = `${name} (+) Uncertainty`, lower = `${name} (-) Uncertainty`;
          if ([full, upper, lower].every(field => result.values[field] != null)) continue;
          const value = star[key], error = star[`e_${key}`];
          //replace partial triplet together
          if (number(value) && number(error) && error > 0 && validParameterValue(parameterFields.find(field => field.name === full)!, value)) {
            put(full, value, key, origin); put(upper, error, `e_${key}`, origin); put(lower, error, `e_${key}`, origin);
          } else if (result.values[full] == null) put(full, value, key, origin);
        }
        for (const [name, key] of [["Star Distance (pc)", "d"], ["Star Proper Motion RA (mas/yr)", "pmRA"], ["Star Proper Motion DEC (mas/yr)", "pmDEC"]]) if (result.values[name] == null) put(name, star[key], key, origin);
      }
    } catch { result.warnings.push("MAST’s stellar catalog could not be checked. NASA’s available parameters are shown; retry to check MAST again."); }
  }
  return result;
}

export async function candidateCatalogParameters(planet: string): Promise<CandidateCatalog> {
  const key = planetCatalogKey(planet), saved = cache.get(key);
  if (saved && saved.expires > Date.now()) return structuredClone(saved.value);
  let task = pending.get(key);
  if (!task) {
    if (pending.size >= 8) throw new Error("Candidate lookup is busy; retry shortly.");
    task = lookup(planet).then(value => {
      //skip caching transient mast failures
      if (!value.warnings.some(warning => warning.includes("could not be checked"))) {
        if (cache.size >= 256) cache.delete(cache.keys().next().value!);
        cache.set(key, { value, expires: Date.now() + 6 * 60 * 60 * 1000 });
      }
      return value;
    }).finally(() => pending.delete(key));
    pending.set(key, task);
  }
  return structuredClone(await task);
}
