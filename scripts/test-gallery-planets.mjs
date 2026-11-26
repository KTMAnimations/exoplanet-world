import test from "node:test";
import assert from "node:assert/strict";
import { galleryPlanets, matchesGallerySearch, planetBySlug, planetKey, planetSummary } from "../src/lib/gallery.ts";
import { planetCatalogKey, planetNameCondition } from "../src/lib/finder-chart.ts";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import * as factText from "../src/lib/planet-fact-text.ts";

const { archiveOverviewUrl, nasaPlanetId, nasaPlanetLinks, newestPlotUrl, planetDataset, planetDescription, planetFactLinks, planetFactRows,
  planetFactsFromRow, planetScale, significant, PLANET_FACT_COLUMNS } = factText;

let next = 0;
const card = (target, observedAt = null, fitSnr = null, observerCode = "AAA", submittedAt = null) =>
  ({ id: `job-${next++}`, target, observedAt, submittedAt, fitSnr, observerCode });

test("planet identity ignores spacing, hyphens and case, and matches the catalog and search keys", () => {
  for (const name of ["WASP-12 b", "WASP-12b", "wasp 12 b", " WASP‑12_b ", "ＷＡＳＰ-12 b"]) assert.equal(planetKey(name), "wasp12b");
  assert.notEqual(planetKey("WASP-12 b"), planetKey("WASP-12 c"));
  assert.notEqual(planetKey("WASP-12 b"), planetKey("WASP-121 b"));
  // The sign of a declination is part of the name.
  assert.notEqual(planetKey("BD-20 594 b"), planetKey("BD+20 594 b"));
  assert.notEqual(planetKey("BD-20 594 b"), planetKey("BD 20 594 b"));
  assert.notEqual(planetKey("PSR J1719-1438 b"), planetKey("PSR J1719+1438 b"));
  for (const name of ["WASP-12 b", "HAT-P-32b", "BD-08 2823 b", "PSR J1719-1438 b", "TOI-1234.01", "55 Cnc e"]) assert.equal(planetKey(name), planetCatalogKey(name));
  assert.equal(matchesGallerySearch({ target: "WASP-12b", observerCode: "AAA", secondaryObserverCode: null }, "unrelated", ["WASP-12 b"]), true);
  assert.equal(matchesGallerySearch({ target: "WASP-121 b", observerCode: "AAA", secondaryObserverCode: null }, "unrelated", ["WASP-12 b"]), false);
});

test("light curves group by planet with counts, dates, best SNR and observers", () => {
  const planets = galleryPlanets([
    card("WASP-12 b", "2017-02-25T03:00:00Z", 8.1, "AAA"), card("WASP-12b", "2026-07-22", 12.44, "BBB"), card("wasp-12 b", null, null, "AAA", "2020-01-01T00:00:00Z"),
    card("WASP-12 b", "2021-05-05", 3, "CCC"), card("HAT-P-32 b", "2024-01-02", 20, "AAA"), card("TrES-3 b", "2023-03-03", null, "AAA"), card("  ", "2023-03-03"),
  ]);
  assert.deepEqual(planets.map(planet => [planet.name, planet.slug, planet.cards.length]), [["WASP-12 b", "wasp-12-b", 4], ["HAT-P-32 b", "hat-p-32-b", 1], ["TrES-3 b", "tres-3-b", 1]]);
  const [wasp, , tres] = planets;
  assert.deepEqual([wasp.observers, wasp.firstObserved, wasp.lastObserved, wasp.bestSnr], [3, "2017-02-25", "2026-07-22", 12.44]);
  // Newest first; a light curve with no observation date takes its submission date.
  assert.deepEqual(wasp.cards.map(item => item.observedAt ?? item.submittedAt), ["2026-07-22", "2021-05-05", "2020-01-01T00:00:00Z", "2017-02-25T03:00:00Z"]);
  assert.equal(tres.bestSnr, null);
  assert.equal(planetSummary(wasp), "4 light curves from 3 observers, observed 2017-02-25 to 2026-07-22");
  assert.equal(planetSummary(wasp, wasp.name), "4 verified transit light curves of WASP-12 b from 3 observers, observed 2017-02-25 to 2026-07-22");
  assert.equal(planetSummary(tres), "1 light curve from 1 observer, observed 2023-03-03");
  assert.equal(planetSummary(galleryPlanets([card("XO-1 b"), card("XO-1 b", null, null, "BBB")])[0]), "2 light curves from 2 observers");
});

test("the most used spelling names a planet and the newest light curve settles a tie", () => {
  assert.equal(galleryPlanets([card("WASP-12b", "2026-01-01"), card("WASP-12 b", "2020-01-01"), card("WASP-12 b", "2019-01-01")])[0].name, "WASP-12 b");
  const tie = galleryPlanets([card("WASP-12 b", "2020-01-01"), card("WASP-12b", "2026-01-01")])[0];
  assert.deepEqual([tie.name, tie.slug], ["WASP-12b", "wasp-12b"]);
});

test("planets order by number of light curves, then name in numeric order", () => {
  const names = galleryPlanets([card("WASP-10 b"), card("WASP-2 b"), card("Qatar-1 b"), card("Qatar-1 b"), card("HAT-P-3 b")]).map(planet => planet.name);
  assert.deepEqual(names, ["Qatar-1 b", "HAT-P-3 b", "WASP-2 b", "WASP-10 b"]);
});

test("slugs are readable, unique and find their planet under other spellings", () => {
  const planets = galleryPlanets([
    card("WASP-12 b"), card("BD+20 594 b"), card("BD-20 594 b"), card("PSR J1719-1438 b"), card("TOI-1234.01"), card("TOI-123401"),
    card("Kepler-16 (AB) b"), card("Kepler-16 AB b"), card("ε Eri b"), card("μ Ara b"), card("β"), card("K2-18 b"), card("55 Cnc e"),
  ]);
  const slug = name => planets.find(planet => planet.name === name).slug;
  assert.equal(new Set(planets.map(planet => planet.slug)).size, planets.length);
  for (const planet of planets) assert.match(planet.slug, /^[a-z0-9]+(?:-[a-z0-9]+)*$/);
  assert.deepEqual(["WASP-12 b", "BD+20 594 b", "BD-20 594 b", "PSR J1719-1438 b", "K2-18 b", "55 Cnc e"].map(slug),
    ["wasp-12-b", "bd-plus-20-594-b", "bd-20-594-b", "psr-j1719-1438-b", "k2-18-b", "55-cnc-e"]);
  // The planet a shared slug reads back to keeps it; the other gets a suffix from its identity.
  assert.equal(slug("Kepler-16 AB b"), "kepler-16-ab-b");
  assert.match(slug("Kepler-16 (AB) b"), /^kepler-16-ab-b-[a-z0-9]{7}$/);
  assert.match(slug("TOI-1234.01"), /^toi-1234-01(?:-[a-z0-9]{7})?$/);
  assert.match(slug("ε Eri b"), /^eri-b/);
  assert.match(slug("β"), /^planet-[a-z0-9]{7}$/);
  for (const planet of planets) assert.equal(planetBySlug(planets, planet.slug), planet);
  for (const other of ["wasp-12b", "WASP-12-b", "wasp12b", "wasp-12--b"]) assert.equal(planetBySlug(planets, other)?.name, "WASP-12 b");
  assert.equal(planetBySlug(planets, "bd+20-594-b")?.name, "BD+20 594 b");
  for (const unknown of ["", "-", "wasp-12", "wasp-12-c", "wasp-121-b", "planet", "../wasp-12-b", "wasp-12-b/extra"]) assert.equal(planetBySlug(planets, unknown), undefined);
});

test("a slug does not change when another planet joins the gallery", () => {
  const before = galleryPlanets([card("Kepler-16 AB b"), card("WASP-12 b")]);
  const after = galleryPlanets([card("Kepler-16 AB b"), card("WASP-12 b"), card("Kepler-16 (AB) b"), card("WASP-12 c")]);
  for (const planet of before) assert.equal(after.find(item => item.key === planet.key).slug, planet.slug);
});

// Values the archive returned for these planets on 2026-11-26.
const wasp12 = { pl_name: "WASP-12 b", hostname: "WASP-12", discoverymethod: "Transit", disc_year: 2008, disc_facility: "SuperWASP", pl_orbper: 1.091418901,
  pl_rade: 22.02564708, pl_radj: 1.965, pl_bmasse: 467.2101, pl_bmassj: 1.47, pl_eqt: 2601, pl_orbsmax: 0.0234, pl_trandep: 1.53777921, pl_trandur: 3.001,
  st_teff: 6265, st_rad: 1.69, st_mass: 1.325, sy_dist: 427.246, sy_vmag: 11.569, sy_snum: 3, sy_pnum: 1, ra: 97.636645, dec: 29.6722662,
  pl_bmassprov: "Mass", pl_bmasselim: 0, pl_radelim: 0,
  pl_bmasse_reflink: "<a refstr=LEONARDI_ET_AL__2024 href=https://ui.adsabs.harvard.edu/abs/2024A&A...686A..84L/abstract target=ref>Leonardi et al. 2024</a>",
  pl_rade_reflink: "<a refstr=LEONARDI_ET_AL__2024 href=https://ui.adsabs.harvard.edu/abs/2024A&A...686A..84L/abstract target=ref>Leonardi et al. 2024</a>" };
const lhs1478 = { pl_name: "LHS 1478 b", hostname: "LHS 1478", discoverymethod: "Transit", disc_year: 2021, disc_facility: "Transiting Exoplanet Survey Satellite (TESS)",
  pl_orbper: 1.94953941, pl_rade: 1.174, pl_radj: 0.10473745, pl_bmasse: 2.27, pl_bmassj: 0.00714222, pl_eqt: 597.3, pl_orbsmax: 0.01872, pl_trandep: 0.1927,
  pl_trandur: 0.7133, st_teff: 3415, st_rad: 0.2462, st_mass: 0.2301, sy_dist: 18.2276, sy_vmag: 13.304, sy_snum: 1, sy_pnum: 1, ra: 44.3388743, dec: 76.5514045,
  pl_bmassprov: "Mass", pl_bmasselim: 0, pl_radelim: 0, pl_bmasse_reflink: "<a refstr=X href=https://example.org target=ref>X</a>", pl_rade_reflink: "<a refstr=X href=https://example.org target=ref>X</a>" };

test("archive rows become facts with their units, rounded to three significant figures", () => {
  assert.deepEqual(planetFactRows(planetFactsFromRow(wasp12)), [
    ["Orbital period", "1.09 days"], ["Radius", "1.97 × Jupiter"], ["Mass", "1.47 × Jupiter"], ["Equilibrium temperature", "2,600 K"],
    ["Distance from star", "0.0234 au"], ["Transit depth", "1.5%"], ["Transit duration", "3.0 hours"],
    ["Host star", "WASP-12 · 6,270 K · radius 1.69 × Sun · mass 1.33 × Sun"], ["Brightness", "V magnitude 11.6"],
    ["Distance", "427 parsecs (1,390 light-years)"], ["Sky position", "RA 97.637°, Dec +29.672°"],
    ["Discovered", "2008 by transit (SuperWASP)"], ["Planets in system", "1"], ["Stars in system", "3"],
  ]);
  // A small planet is given in Earth units and a transit under an hour in minutes. The archive's name shows when the page uses another.
  assert.deepEqual(planetFactRows(planetFactsFromRow(lhs1478), "TOI1640").slice(0, 8), [
    ["Archive name", "LHS 1478 b"], ["Orbital period", "1.95 days"], ["Radius", "1.17 × Earth"], ["Mass", "2.27 × Earth"],
    ["Equilibrium temperature", "597 K"], ["Distance from star", "0.0187 au"], ["Transit depth", "0.19%"], ["Transit duration", "43 minutes"],
  ]);
  assert.equal(planetFactRows(planetFactsFromRow(lhs1478), "LHS1478b")[0][0], "Orbital period");
  assert.deepEqual([significant(2580), significant(1.9), significant(12345.6), significant(0.000123456), significant(3, 2)], ["2,580", "1.90", "12,300", "0.000123", "3.0"]);
});

test("Earth units are used below 0.3 of Jupiter and Jupiter units from there up", () => {
  assert.deepEqual(planetScale(3.3, 0.2944, 11.209), { value: 3.3, body: "Earth" });
  assert.deepEqual(planetScale(3.3627, 0.3, 11.209), { value: 0.3, body: "Jupiter" });
  assert.deepEqual(planetScale(undefined, 0.1, 317.83).body, "Earth");
  assert.ok(Math.abs(planetScale(undefined, 0.1, 317.83).value - 31.783) < 1e-9);
  assert.deepEqual(planetScale(635.66, undefined, 317.83), { value: 2, body: "Jupiter" });
  assert.equal(planetScale(undefined, undefined, 11.209), null);
});

test("values that are missing, out of range, upper limits or calculated are left out", () => {
  const facts = planetFactsFromRow({ ...wasp12, hostname: "  ", discoverymethod: null, disc_year: 1492, disc_facility: 7, pl_orbper: -1, pl_eqt: "2601", pl_orbsmax: Infinity,
    pl_trandep: 140, pl_trandur: NaN, st_teff: 0, st_rad: null, st_mass: -2, sy_dist: 0, sy_vmag: 99, sy_snum: 1.5, sy_pnum: 0, ra: 360, dec: 12,
    pl_bmasselim: 1, pl_rade_reflink: "<a refstr=CALCULATED_VALUE href=/docs/pscp_calc.html target=_blank>Calculated Value</a>" });
  assert.deepEqual(facts, { name: "WASP-12 b" });
  assert.deepEqual(planetFactRows(facts), []);
  assert.doesNotMatch(JSON.stringify(planetFactRows(planetFactsFromRow({ pl_name: "X-1 b", pl_orbper: 2 }))), /unknown|undefined|null|NaN/i);
  // A minimum mass is labelled as one; a mass from a mass-radius relation is not a measurement.
  assert.deepEqual(planetFactRows(planetFactsFromRow({ pl_name: "GJ 1 b", pl_bmasse: 5, pl_bmassj: 0.0157, pl_bmassprov: "Msini", pl_bmasselim: 0 })), [["Minimum mass", "5.00 × Earth"]]);
  assert.deepEqual(planetFactRows(planetFactsFromRow({ pl_name: "GJ 1 b", pl_bmasse: 5, pl_bmassj: 0.0157, pl_bmassprov: "M-R relationship", pl_bmasselim: 0 })), []);
  assert.deepEqual(planetFactRows(planetFactsFromRow({ pl_name: "GJ 1 b", pl_bmasse: 5, pl_bmassj: 0.0157 })), []);
  assert.equal(planetFactsFromRow({ pl_name: "X-1 b", disc_year: 2031 }, 2026).year, undefined);
  assert.equal(planetFactsFromRow({ pl_name: "X-1 b", dec: -90, ra: 0 }).dec, -90);
  for (const row of [null, [], "WASP-12 b", {}, { pl_name: "" }, { pl_name: 12 }, { pl_name: "<b>x</b>" }, { pl_name: "x".repeat(81) }]) assert.equal(planetFactsFromRow(row), null);
  // Facts cross to the browser as JSON, so no key holds undefined.
  assert.deepEqual(JSON.parse(JSON.stringify(planetFactsFromRow(wasp12))), planetFactsFromRow(wasp12));
});

test("source links use the archive name and the addresses NASA's catalog returns", () => {
  assert.equal(archiveOverviewUrl("WASP-12 b"), "https://exoplanetarchive.ipac.caltech.edu/overview/WASP-12%20b");
  assert.equal(archiveOverviewUrl("Kepler-16 (AB) b"), "https://exoplanetarchive.ipac.caltech.edu/overview/Kepler-16%20(AB)%20b");
  assert.equal(nasaPlanetId("55 Cnc e"), "55_Cnc_e");
  const reply = [{ link: "https://science.nasa.gov/exoplanet-catalog/55-cancri-e/", acf: { exo_id: "55_Cnc_e" } }];
  assert.deepEqual(nasaPlanetLinks("55 Cnc e", reply), { eyesUrl: "https://eyes.nasa.gov/apps/exo/#/planet/55_Cnc_e", catalogUrl: "https://science.nasa.gov/exoplanet-catalog/55-cancri-e/" });
  // Another planet's entry, an empty reply or an error body gives no links; an address elsewhere is not used.
  for (const other of [[], null, { code: "rest_error" }, [{ link: reply[0].link, acf: { exo_id: "55_Cnc_f" } }], [{ link: reply[0].link }]]) assert.deepEqual(nasaPlanetLinks("55 Cnc e", other), {});
  assert.deepEqual(nasaPlanetLinks("55 Cnc e", [{ link: "https://example.org/exoplanet-catalog/55-cancri-e/", acf: { exo_id: "55_Cnc_e" } }]), { eyesUrl: "https://eyes.nasa.gov/apps/exo/#/planet/55_Cnc_e" });
  assert.deepEqual(planetFactLinks({ name: "WASP-12 b" }).map(link => link.label), ["NASA Exoplanet Archive"]);
  assert.deepEqual(planetFactLinks({ name: "55 Cnc e", ...nasaPlanetLinks("55 Cnc e", reply) }).map(link => link.label),
    ["NASA Exoplanet Archive", "NASA Exoplanet Catalog", "View in NASA Eyes on Exoplanets"]);
});

test("the page description names the planet's size and orbit within 160 characters", () => {
  const facts = planetFactsFromRow(wasp12);
  // The longest ending that fits is used.
  assert.equal(planetDescription(5, "WASP-12 b", facts),
    "5 verified transit light curves of WASP-12 b, a 1.97 Jupiter-radius planet with a 1.09-day orbit. Plots, fit SNR and AAVSO records for each observation.");
  assert.equal(planetDescription(1, "TOI1640", planetFactsFromRow(lhs1478)),
    "1 verified transit light curve of TOI1640, a 1.17 Earth-radius planet with a 1.95-day orbit. Plots, fit SNR and AAVSO records for each observation.");
  assert.equal(planetDescription(2, "X-1 b", { name: "X-1 b", periodDays: 3.5 }), "2 verified transit light curves of X-1 b, a planet with a 3.50-day orbit. Plots, fit SNR, residual scatter and AAVSO records for each observation.");
  assert.match(planetDescription(2, "X-1 b", { name: "X-1 b", radiusJupiter: 1 }), /^2 verified transit light curves of X-1 b, a 1\.00 Jupiter-radius planet\. /);
  for (const name of ["WASP-12 b", "2MASS J12345678+1234567 b", "x".repeat(60)]) assert.ok(planetDescription(123, name, facts).length <= 160);
  assert.equal(planetDescription(123, "x".repeat(60), facts).endsWith("-day orbit."), true);
  assert.equal(planetDescription(1, "x".repeat(120), facts), null);
  for (const none of [null, undefined, { name: "X-1 b" }, { name: "X-1 b", temperatureK: 900 }]) assert.equal(planetDescription(3, "X-1 b", none), null);
});

test("the share image is the newest light curve plot as an absolute address", () => {
  const plot = url => ({ graphs: [{ key: "field", label: "Field of view", url: "/api/gallery/a/artifacts/output/FOV.png", source: "exotic" }, { key: "lightcurve", label: "Light curve", url, source: "exotic" }] });
  assert.equal(newestPlotUrl([plot(null), plot("/api/gallery/job-2/artifacts/output/Final%20LightCurve.png"), plot("/older.png")], "https://exoplanet.world"),
    "https://exoplanet.world/api/gallery/job-2/artifacts/output/Final%20LightCurve.png");
  assert.equal(newestPlotUrl([plot("https://apps.aavso.org/exosite/g/123/")], "https://exoplanet.world"), "https://apps.aavso.org/exosite/g/123/");
  assert.equal(newestPlotUrl([plot(null), { graphs: [] }, plot("http://insecure.example/plot.png")], "https://exoplanet.world"), null);
});

test("the dataset lists each light curve's AAVSO record and the dates observed", () => {
  const planet = { name: "WASP-12 b", firstObserved: "2017-02-25", lastObserved: "2026-07-22",
    cards: [{ receiptUrl: "https://apps.aavso.org/exosite/g/2/" }, { receiptUrl: "https://apps.aavso.org/exosite/g/1/" }, { receiptUrl: "https://apps.aavso.org/exosite/g/1/" }, { receiptUrl: "javascript:alert(1)" }] };
  assert.deepEqual(planetDataset(planet, "https://exoplanet.world/gallery/planets/wasp-12-b", "Description.", "https://exoplanet.world"), {
    "@context": "https://schema.org", "@type": "Dataset", name: "WASP-12 b transit light curves", description: "Description.", url: "https://exoplanet.world/gallery/planets/wasp-12-b",
    creator: { "@type": "Organization", "@id": "https://exoplanet.world/#organization", name: "Exoplanet World", url: "https://exoplanet.world" },
    variableMeasured: "relative flux", temporalCoverage: "2017-02-25/2026-07-22",
    distribution: [{ "@type": "DataDownload", contentUrl: "https://apps.aavso.org/exosite/g/2/", encodingFormat: "text/html" }, { "@type": "DataDownload", contentUrl: "https://apps.aavso.org/exosite/g/1/", encodingFormat: "text/html" }],
  });
  const single = planetDataset({ ...planet, lastObserved: "2017-02-25", cards: [] }, "u", "d", "https://exoplanet.world");
  assert.equal(single.temporalCoverage, "2017-02-25");
  assert.equal("distribution" in single, false);
  const undated = planetDataset({ ...planet, firstObserved: null, lastObserved: null }, "u", "d", "https://exoplanet.world");
  assert.equal("temporalCoverage" in undated, false);
  assert.equal("license" in undated, false);
});

function loadFacts(reply, identities = async () => { throw new Error("unknown"); }) {
  const requests = [], exports = {};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/lib/planet-facts.ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, { exports, URL, URLSearchParams, AbortSignal, TextDecoder, setTimeout, clearTimeout,
    require: name => ({ "server-only": {}, "./finder-chart.ts": { planetCatalogKey, planetNameCondition }, "./planet-identity": { planetIdentities: identities }, "./planet-fact-text.ts": factText })[name],
    fetch: async url => {
      const address = new URL(url), query = address.searchParams.get("query") ?? address.searchParams.get("exo_id");
      requests.push(query);
      const body = await reply(query, address);
      return body instanceof Response ? body : new Response(JSON.stringify(body));
    } });
  return { planetFacts: exports.planetFacts, requests };
}
const nasaReply = [{ link: "https://science.nasa.gov/exoplanet-catalog/wasp-12-b/", acf: { exo_id: "WASP-12_b" } }];

test("planet facts come from one composite row, are cached and share a request in flight", async () => {
  const { planetFacts, requests } = loadFacts(query => query.includes("pscomppars") ? [wasp12] : nasaReply);
  const [first, second] = await Promise.all([planetFacts("WASP-12b"), planetFacts("wasp 12 b")]);
  assert.equal(first.name, "WASP-12 b");
  assert.equal(first.catalogUrl, "https://science.nasa.gov/exoplanet-catalog/wasp-12-b/");
  assert.equal(first.eyesUrl, "https://eyes.nasa.gov/apps/exo/#/planet/WASP-12_b");
  assert.equal(second, first);
  assert.equal(await planetFacts("WASP-12 b"), first);
  assert.deepEqual(requests, [`select ${PLANET_FACT_COLUMNS.join(",")} from pscomppars where lower(replace(replace(replace(pl_name,'-',''),' ',''),'_','')) = 'wasp12b'`, "WASP-12_b"]);
});

test("a TOI or host name resolves through NASA's aliases to the archive's planet", async () => {
  const { planetFacts, requests } = loadFacts(query => !query.includes("pscomppars") ? [] : query.includes("pl_name = 'LHS 1478 b'") ? [lhs1478] : [],
    async name => (assert.equal(name, "TOI1640"), [{ name: "LHS 1478 b", aliases: ["LHS 1478 b", "TOI-1640 b"], hosts: ["LHS 1478", "TOI-1640"] }]));
  const facts = await planetFacts("TOI1640");
  assert.equal(facts.name, "LHS 1478 b");
  assert.equal("catalogUrl" in facts || "eyesUrl" in facts, false);
  assert.equal(requests.length, 3);
  // A host with several planets names no single planet.
  const several = loadFacts(() => [], async () => [{ name: "TRAPPIST-1 b", aliases: [], hosts: [] }, { name: "TRAPPIST-1 c", aliases: [], hosts: [] }]);
  assert.equal(await several.planetFacts("TRAPPIST-1"), null);
  // Quotes in a resolved name are doubled in the query.
  const quoted = loadFacts(() => [], async () => [{ name: "O'Neil 1 b", aliases: [], hosts: [] }]);
  assert.equal(await quoted.planetFacts("ON1"), null);
  assert.match(quoted.requests[1], /where pl_name = 'O''Neil 1 b'$/);
});

test("an unknown name, a failed archive or an oversized reply gives no facts and never throws", async () => {
  const unknown = loadFacts(() => []);
  assert.equal(await unknown.planetFacts("Not A Planet b"), null);
  assert.equal(await unknown.planetFacts("Not A Planet b"), null);
  assert.equal(unknown.requests.length, 1);
  for (const reply of [() => { throw new Error("offline"); }, () => new Response("busy", { status: 503 }), () => new Response("<html>"), () => ({ error: true }),
    () => [wasp12, wasp12], () => [{ ...wasp12, pl_name: "WASP-121 b" }], () => new Response(`[${" ".repeat(70_000)}]`)]) {
    assert.equal(await loadFacts(reply).planetFacts("WASP-12 b"), null);
  }
  const { planetFacts, requests } = loadFacts(() => [wasp12]);
  for (const name of ["", "   ", "x".repeat(81), "WASP-12/b", "WASP-12\nb", null, undefined, 12]) assert.equal(await planetFacts(name), null);
  assert.equal(requests.length, 0);
  // The facts still show when NASA's catalog fails.
  const partial = await loadFacts(query => { if (!query.includes("pscomppars")) throw new Error("offline"); return [wasp12]; }).planetFacts("WASP-12 b");
  assert.equal(partial.name, "WASP-12 b");
  assert.equal("catalogUrl" in partial, false);
});
