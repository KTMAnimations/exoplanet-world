import test from "node:test";
import assert from "node:assert/strict";
import { galleryPlanets, matchesGallerySearch, planetBySlug, planetKey, planetListings, planetSummary } from "../src/lib/gallery.ts";
import { planetCatalogKey, planetNameCondition } from "../src/lib/finder-chart.ts";
import { readFileSync } from "node:fs";
import { createHash, randomUUID } from "node:crypto";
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
  //declination sign is part of name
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
  //newest first and submission date as fallback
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
  //slug keeps planet and other gets suffix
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

//archive values from 2026-11-26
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
    ["Orbital period", "1.09 days"], ["Radius", "1.97 R_J"], ["Mass", "1.47 M_J"], ["Equilibrium temperature", "2,600 K"],
    ["Distance from star", "0.0234 au"], ["Transit depth", "1.5%"], ["Transit duration", "3.0 hours"],
    ["Host star", "WASP-12 · 6,270 K · 1.69 R_☉ · 1.33 M_☉"], ["Brightness", "V magnitude 11.6"],
    ["Distance", "427 parsecs (1,390 light-years)"], ["Sky position", "RA 97.637°, Dec +29.672°"],
    ["Discovered", "2008 by transit (SuperWASP)"], ["Planets in system", "1"], ["Stars in system", "3"],
  ]);
  //small planets use earth units and minutes
  assert.deepEqual(planetFactRows(planetFactsFromRow(lhs1478), "TOI1640").slice(0, 8), [
    ["Archive name", "LHS 1478 b"], ["Orbital period", "1.95 days"], ["Radius", "1.17 R_⊕"], ["Mass", "2.27 M_⊕"],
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
  //minimum mass labelled and estimates not measured
  assert.deepEqual(planetFactRows(planetFactsFromRow({ pl_name: "GJ 1 b", pl_bmasse: 5, pl_bmassj: 0.0157, pl_bmassprov: "Msini", pl_bmasselim: 0 })), [["Minimum mass", "5.00 M_⊕"]]);
  assert.deepEqual(planetFactRows(planetFactsFromRow({ pl_name: "GJ 1 b", pl_bmasse: 5, pl_bmassj: 0.0157, pl_bmassprov: "M-R relationship", pl_bmasselim: 0 })), []);
  assert.deepEqual(planetFactRows(planetFactsFromRow({ pl_name: "GJ 1 b", pl_bmasse: 5, pl_bmassj: 0.0157 })), []);
  assert.equal(planetFactsFromRow({ pl_name: "X-1 b", disc_year: 2031 }, 2026).year, undefined);
  assert.equal(planetFactsFromRow({ pl_name: "X-1 b", dec: -90, ra: 0 }).dec, -90);
  for (const row of [null, [], "WASP-12 b", {}, { pl_name: "" }, { pl_name: 12 }, { pl_name: "<b>x</b>" }, { pl_name: "x".repeat(81) }]) assert.equal(planetFactsFromRow(row), null);
  //facts cross to browser as json
  assert.deepEqual(JSON.parse(JSON.stringify(planetFactsFromRow(wasp12))), planetFactsFromRow(wasp12));
});

test("source links use the archive name and the addresses NASA's catalog returns", () => {
  assert.equal(archiveOverviewUrl("WASP-12 b"), "https://exoplanetarchive.ipac.caltech.edu/overview/WASP-12%20b");
  assert.equal(archiveOverviewUrl("Kepler-16 (AB) b"), "https://exoplanetarchive.ipac.caltech.edu/overview/Kepler-16%20(AB)%20b");
  assert.equal(nasaPlanetId("55 Cnc e"), "55_Cnc_e");
  const reply = [{ link: "https://science.nasa.gov/exoplanet-catalog/55-cancri-e/", acf: { exo_id: "55_Cnc_e" } }];
  assert.deepEqual(nasaPlanetLinks("55 Cnc e", reply), { eyesUrl: "https://eyes.nasa.gov/apps/exo/#/planet/55_Cnc_e", catalogUrl: "https://science.nasa.gov/exoplanet-catalog/55-cancri-e/" });
  //other planet or error gives no links
  for (const other of [[], null, { code: "rest_error" }, [{ link: reply[0].link, acf: { exo_id: "55_Cnc_f" } }], [{ link: reply[0].link }]]) assert.deepEqual(nasaPlanetLinks("55 Cnc e", other), {});
  assert.deepEqual(nasaPlanetLinks("55 Cnc e", [{ link: "https://example.org/exoplanet-catalog/55-cancri-e/", acf: { exo_id: "55_Cnc_e" } }]), { eyesUrl: "https://eyes.nasa.gov/apps/exo/#/planet/55_Cnc_e" });
  assert.deepEqual(planetFactLinks({ name: "WASP-12 b" }).map(link => link.label), ["NASA Exoplanet Archive"]);
  assert.deepEqual(planetFactLinks({ name: "55 Cnc e", ...nasaPlanetLinks("55 Cnc e", reply) }).map(link => link.label),
    ["NASA Exoplanet Archive", "NASA Exoplanet Catalog", "View in NASA Eyes on Exoplanets"]);
});

test("the page description names the planet's size and orbit within 160 characters", () => {
  const facts = planetFactsFromRow(wasp12);
  //longest ending that fits wins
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
    license: "https://creativecommons.org/licenses/by/4.0/",
    variableMeasured: "relative flux", temporalCoverage: "2017-02-25/2026-07-22",
    distribution: [{ "@type": "DataDownload", contentUrl: "https://apps.aavso.org/exosite/g/2/", encodingFormat: "text/html" }, { "@type": "DataDownload", contentUrl: "https://apps.aavso.org/exosite/g/1/", encodingFormat: "text/html" }],
  });
  const single = planetDataset({ ...planet, lastObserved: "2017-02-25", cards: [] }, "u", "d", "https://exoplanet.world");
  assert.equal(single.temporalCoverage, "2017-02-25");
  assert.equal("distribution" in single, false);
  const undated = planetDataset({ ...planet, firstObserved: null, lastObserved: null }, "u", "d", "https://exoplanet.world");
  assert.equal("temporalCoverage" in undated, false);
  assert.equal(undated.license, "https://creativecommons.org/licenses/by/4.0/");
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
  //host with several planets names none
  const several = loadFacts(() => [], async () => [{ name: "TRAPPIST-1 b", aliases: [], hosts: [] }, { name: "TRAPPIST-1 c", aliases: [], hosts: [] }]);
  assert.equal(await several.planetFacts("TRAPPIST-1"), null);
  //quotes in resolved name get doubled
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
  //facts still show when nasa catalog fails
  const partial = await loadFacts(query => { if (!query.includes("pscomppars")) throw new Error("offline"); return [wasp12]; }).planetFacts("WASP-12 b");
  assert.equal(partial.name, "WASP-12 b");
  assert.equal("catalogUrl" in partial, false);
});

const card$ = await import("../src/lib/planet-card.ts");
const { catalogEntryFresh, catalogText, CATALOG_KEEP, CATALOG_RETRY, CATALOG_VERSION, nasaImage, nasaImageCredit, nasaPlanetEntry, planetImageAlt, planetLook, planetStats,
  remainingFactRows, sizeComparison, starColor, storedCatalog, temperatureColor, UNKNOWN_PLANET_COLOR } = card$;

//nasa shaped media record with no credit
const wasp12Media = { source_url: "https://assets.science.nasa.gov/dynamicimage/assets/science/missions/2024/03/wasp12b.png", mime_type: "image/png",
  caption: { rendered: "" }, credits: "", nasa_hds_core_meta_image_credit: "",
  media_details: { width: 712, height: 450, image_meta: { credit: "", copyright: "" }, sizes: {
    medium: { width: 300, height: 190, source_url: "https://assets.science.nasa.gov/dynamicimage/assets/science/missions/2024/03/wasp12b.png?w=300&h=300&fit=clip" },
    "card-sm": { width: 600, height: 379, source_url: "https://assets.science.nasa.gov/dynamicimage/assets/science/missions/2024/03/wasp12b.png?w=600&h=450&fit=clip" },
    large: { width: 712, height: 450, source_url: "https://assets.science.nasa.gov/dynamicimage/assets/science/missions/2024/03/wasp12b.png?w=712&h=450&fit=clip" } } } };

test("a NASA image needs a credit from its own record unless it is Exoplanet Catalog art", () => {
  assert.equal(nasaImageCredit(wasp12Media), null);
  assert.equal(nasaImage(wasp12Media), null);
  //nasa record for wasp 10 b
  const catalogArt = { ...wasp12Media, mime_type: "image/jpeg", media_details: { width: 1280, height: 720, image_meta: { credit: "", copyright: "" } },
    source_url: "https://assets.science.nasa.gov/dynamicimage/assets/science/astro/exo-explore/assets/content/planets/gasgiant-7.jpg" };
  assert.deepEqual([nasaImage(catalogArt).credit, nasaImage(catalogArt).generic], ["NASA/JPL-Caltech", true]);
  assert.equal(nasaImageCredit({ ...catalogArt, source_url: catalogArt.source_url.replace("gasgiant-7.jpg", "2024/03/wasp12b.png") }), "NASA/JPL-Caltech");
  assert.equal(nasaImageCredit({ ...catalogArt, credits: "NASA Ames" }), "NASA Ames");
  assert.equal(nasaImageCredit({ ...catalogArt, credits: "Getty Images" }), null);
  assert.equal(nasaImageCredit({ ...catalogArt, caption: { rendered: "All rights reserved." } }), null);
  assert.equal(nasaImageCredit({ ...catalogArt, source_url: catalogArt.source_url.replace("assets.science.nasa.gov", "assets.science.nasa.gov.example.org") }), null);
  assert.equal(nasaImageCredit({ ...wasp12Media, nasa_hds_core_meta_image_credit: "NASA/JPL-Caltech" }), "NASA/JPL-Caltech");
  assert.equal(nasaImageCredit({ ...wasp12Media, credits: "Credit: NASA, ESA, M. Kornmesser." }), "NASA, ESA, M. Kornmesser");
  assert.equal(nasaImageCredit({ ...wasp12Media, caption: { rendered: "<p>A hot planet. Image credit: NASA/JPL-Caltech/R. Hurt (IPAC).</p>" } }), "NASA/JPL-Caltech/R. Hurt (IPAC)");
  assert.equal(nasaImageCredit({ ...wasp12Media, media_details: { ...wasp12Media.media_details, image_meta: { credit: "NASA Ames" } } }), "NASA Ames");
  //rights or licence notes hide image
  for (const credit of ["© Jane Doe", "Jane Doe, used with permission", "Getty Images", "ESO (CC BY-NC)", "Copyright Example Observatory", "Licensed to NASA"]) {
    assert.equal(nasaImageCredit({ ...wasp12Media, credits: credit }), null);
  }
  assert.equal(nasaImageCredit({ ...wasp12Media, credits: "NASA", media_details: { ...wasp12Media.media_details, image_meta: { copyright: "Jane Doe" } } }), null);
  assert.equal(nasaImageCredit({ ...wasp12Media, credits: "NASA", caption: { rendered: "All rights reserved." } }), null);
  for (const none of [null, undefined, "NASA", 7, {}, { credits: ["NASA"] }, { credits: "<b></b>" }, { credits: "x".repeat(500) }]) assert.equal(nasaImageCredit(none), null);
});

test("a credited image gives the hero and grid sizes, served by NASA only", () => {
  const credited = { ...wasp12Media, credits: "NASA" }, image = nasaImage(credited);
  assert.deepEqual(image, { hero: { url: wasp12Media.media_details.sizes.large.source_url, width: 712, height: 450 },
    grid: { url: wasp12Media.media_details.sizes["card-sm"].source_url, width: 600, height: 379 }, credit: "NASA", generic: false });
  assert.equal(planetImageAlt("WASP-12 b", image), "Artist's rendering of WASP-12 b. Credit: NASA.");
  const generic = nasaImage({ ...credited, source_url: "https://assets.science.nasa.gov/dynamicimage/assets/science/astro/exo-explore/assets/content/planets/gasgiant-7.jpg", mime_type: "image/jpeg",
    media_details: { width: 1280, height: 720 } });
  assert.deepEqual([generic.generic, generic.hero.width, generic.grid.width], [true, 1280, 1280]);
  assert.equal(planetImageAlt("HAT-P-32 b", generic, "Gas Giant"), "Artist's rendering of a gas giant planet, used by NASA for HAT-P-32 b. Credit: NASA.");
  for (const bad of [{ ...credited, mime_type: "image/svg+xml" }, { ...credited, mime_type: "video/mp4" },
    { ...credited, source_url: "https://example.org/a.png", media_details: { width: 712, height: 450 } },
    { ...credited, source_url: "http://assets.science.nasa.gov/a.png", media_details: { width: 712, height: 450 } },
    { ...credited, source_url: "https://assets.science.nasa.gov.example.org/a.png", media_details: { width: 712, height: 450 } },
    { ...credited, media_details: { width: "712", height: 450 } }, { ...credited, media_details: {} }]) assert.equal(nasaImage(bad), null);
});

test("NASA's catalog text is read for the named planet as plain text", () => {
  const reply = [{ featured_media: 317626, acf: { exo_id: "WASP-12_b", planet_type: "Gas Giant", subtitle: "An egg-shaped world being devoured by its star",
    short_description: "The doomed planet WASP-12b is a hot Jupiter that orbits so close to its parent star, it&#8217;s being <em>torn apart</em>.", derived_description: "Derived." } }];
  assert.deepEqual(nasaPlanetEntry("WASP-12 b", reply), { type: "Gas Giant", subtitle: "An egg-shaped world being devoured by its star",
    description: "The doomed planet WASP-12b is a hot Jupiter that orbits so close to its parent star, it’s being torn apart .", media: 317626 });
  //empty subtitle absent and unknown type dropped
  assert.deepEqual(nasaPlanetEntry("X-1 b", [{ featured_media: 0, acf: { exo_id: "X-1_b", planet_type: "Unknown", subtitle: "", short_description: "", derived_description: "X-1 b is a planet." } }]),
    { description: "X-1 b is a planet." });
  for (const other of [[], null, { code: "rest_error" }, [{ acf: { exo_id: "WASP-12_c", planet_type: "Gas Giant" } }], [{ featured_media: 1 }]]) assert.deepEqual(nasaPlanetEntry("WASP-12 b", other), {});
  assert.equal(catalogText("a &amp; b &lt;script&gt;", 80), undefined);
  assert.equal(catalogText("x".repeat(81), 80), undefined);
  assert.equal(catalogText("  Rains   glass &mdash; sideways ", 80), "Rains glass — sideways");
});

test("a saved entry is used for seven days and a failed one is asked for again after 15 minutes", () => {
  const now = Date.UTC(2026, 10, 26);
  assert.equal(catalogEntryFresh({ saved: now - CATALOG_KEEP + 1000, complete: true }, now), true);
  assert.equal(catalogEntryFresh({ saved: now - CATALOG_KEEP, complete: true }, now), false);
  assert.equal(catalogEntryFresh({ saved: now - CATALOG_RETRY + 1000, complete: false }, now), true);
  assert.equal(catalogEntryFresh({ saved: now - CATALOG_RETRY, complete: false }, now), false);
  assert.deepEqual([CATALOG_KEEP, CATALOG_RETRY], [7 * 86_400_000, 900_000]);
  //missing broken or future time is stale
  for (const stale of [undefined, { saved: NaN, complete: true }, { saved: now + 3_600_000, complete: true }]) assert.equal(catalogEntryFresh(stale, now), false);
  const entry = { facts: { name: "WASP-12 b" }, type: "Gas Giant" };
  const stored = storedCatalog({ version: CATALOG_VERSION, entries: { wasp12b: { saved: now, complete: true, entry }, none: { saved: now, complete: false, entry: { facts: null } },
    broken: { saved: "now", complete: true, entry }, noFacts: { saved: now, complete: true, entry: { facts: "WASP-12 b" } }, empty: null } });
  assert.deepEqual([...stored.keys()], ["wasp12b", "none"]);
  assert.deepEqual(stored.get("wasp12b").entry, entry);
  assert.equal(stored.get("wasp12b").saved, now);
  for (const damaged of [null, "text", [], {}, { version: 4, entries: {} }, { version: "2", entries: {} }, { version: 3 }, { version: 3, entries: [] }]) assert.equal(storedCatalog(damaged).size, 0);
  //old file fills cards but needs lookup
  const older = storedCatalog({ version: 1, entries: { wasp12b: { saved: now, complete: true, entry } } });
  assert.deepEqual(older.get("wasp12b").entry, entry);
  assert.equal(catalogEntryFresh(older.get("wasp12b"), now), false);
  assert.equal(catalogEntryFresh(storedCatalog({ version: 2, entries: { wasp12b: { saved: now, complete: true, entry } } }).get("wasp12b"), now), false);
  assert.equal(CATALOG_VERSION, 3);
});

test("a card shows at most four large facts in a fixed order, in units a student reads", () => {
  assert.deepEqual(planetStats(planetFactsFromRow(wasp12)), [
    { key: "radius", label: "Radius", value: "1.97", unit: "R_J" }, { key: "year", label: "Year length", value: "1.09", unit: "days" },
    { key: "temperature", label: "Equilibrium temperature", value: "2,600", unit: "K", detail: "2,328 °C" },
    { key: "distance", label: "Distance from Earth", value: "1,390", unit: "light-years" }]);
  assert.deepEqual(planetStats(planetFactsFromRow(lhs1478), 2).map(stat => `${stat.value} ${stat.unit}`), ["1.17 R_⊕", "1.95 days"]);
  //period units switch and cold sign stays
  assert.deepEqual(planetStats({ name: "X", periodDays: 0.8134 }), [{ key: "year", label: "Year length", value: "19.5", unit: "hours" }]);
  assert.deepEqual(planetStats({ name: "X", periodDays: 4332.6, temperatureK: 110 }).map(stat => [stat.value, stat.unit, stat.detail]), [["11.9", "Earth years", undefined], ["110", "K", "−163 °C"]]);
  for (const none of [null, undefined, { name: "X" }]) assert.deepEqual(planetStats(none), []);
  //disclosure holds rows large facts skip
  const rest = remainingFactRows(planetFactsFromRow(wasp12)).map(([label]) => label);
  assert.deepEqual(rest, ["Mass", "Distance from star", "Transit depth", "Transit duration", "Host star", "Brightness", "Distance", "Sky position", "Discovered", "Planets in system", "Stars in system"]);
  assert.equal(remainingFactRows(planetFactsFromRow(lhs1478), "TOI1640")[0][0], "Archive name");
});

test("temperature sets the planet's colour and the star's light", () => {
  const parts = color => [1, 3, 5].map(at => parseInt(color.slice(at, at + 2), 16));
  const [coolR, , coolB] = parts(temperatureColor(200)), [warmR, warmG, warmB] = parts(temperatureColor(900)), [hotR, hotG, hotB] = parts(temperatureColor(1700));
  assert.ok(coolB > coolR, "a cool planet is blue-grey");
  assert.ok(warmR > warmG && warmG > warmB, "a warm planet is amber");
  assert.ok(hotR > 2 * hotG && hotR > 2 * hotB, "a hot planet is red");
  assert.equal(temperatureColor(3200), "#ffe0cf");
  assert.deepEqual([temperatureColor(1), temperatureColor(9000)], [temperatureColor(150), temperatureColor(3200)]);
  for (const kelvin of [0, 150, 451, 799, 1234, 2600, 5000]) assert.match(temperatureColor(kelvin), /^#[0-9a-f]{6}$/);
  for (const unknown of [undefined, NaN]) assert.equal(temperatureColor(unknown), UNKNOWN_PLANET_COLOR);
  const [mR, , mB] = parts(starColor(3000)), [aR, , aB] = parts(starColor(9500));
  assert.ok(mR > mB + 60, "a cool star is orange");
  assert.ok(aB > aR, "a hot star is blue-white");
  assert.equal(starColor(undefined), starColor(5800));
  //giants banded by nasa type then radius
  assert.equal(planetLook("WASP-12 b", { facts: planetFactsFromRow(wasp12), type: "Gas Giant" }).banded, true);
  assert.equal(planetLook("LHS 1478 b", { facts: planetFactsFromRow(lhs1478), type: "Super Earth" }).banded, false);
  assert.equal(planetLook("X", { facts: { name: "X", radiusJupiter: 1 } }).banded, true);
  assert.deepEqual(planetLook("X", null), { color: UNKNOWN_PLANET_COLOR, star: starColor(5800), banded: false, seed: planetLook("X", undefined).seed, glow: 0 });
  assert.notEqual(planetLook("WASP-12 b", null).seed, planetLook("WASP-43 b", null).seed);
});

test("the size comparison is to scale and units are standard symbols", () => {
  const giant = sizeComparison(planetFactsFromRow(wasp12));
  assert.equal(giant.body, "Jupiter");
  assert.equal(giant.planet, 1);
  assert.ok(Math.abs(giant.reference - 11.209 / 22.02564708) < 1e-9);
  assert.deepEqual(sizeComparison(planetFactsFromRow(lhs1478)).body, "Earth");
  //below 3.35 earth radii is earth sized
  assert.equal(sizeComparison({ name: "X", radiusEarth: 3.3 }).body, "Earth");
  assert.deepEqual(sizeComparison({ name: "X", radiusEarth: 3.4 }), { body: "Jupiter", planet: 3.4 / 11.209, reference: 1 });
  assert.deepEqual(sizeComparison({ name: "X", radiusEarth: 0.5 }), { body: "Earth", planet: 0.5, reference: 1 });
  for (const none of [null, undefined, { name: "X" }]) assert.equal(sizeComparison(none), null);
  //units use symbols and pages draw subscripts
  assert.deepEqual(factText.unitParts("WASP-12 · 6,270 K · 1.69 R_☉ · 1.33 M_☉"), ["WASP-12 · 6,270 K · 1.69 ", { letter: "R", sub: "☉", words: "solar radii" }, " · 1.33 ", { letter: "M", sub: "☉", words: "solar masses" }]);
  assert.deepEqual(factText.unitParts("R_J"), [{ letter: "R", sub: "J", words: "Jupiter radii" }]);
  assert.deepEqual(factText.unitParts("M_⊕"), [{ letter: "M", sub: "⊕", words: "Earth masses" }]);
  assert.deepEqual(factText.unitParts("TOI-1234 R_X days"), ["TOI-1234 R_X days"]);
  assert.equal(card$.contributionLine(5, 3, "2017-02-25", "2026-07-22"), "5 verified light curves from 3 observers, 2017-02-25 to 2026-07-22");
  assert.equal(card$.contributionLine(1, 1, "2026-05-02", "2026-05-02"), "1 verified light curve from 1 observer, 2026-05-02");
  assert.equal(card$.contributionLine(2, 1, null, null), "2 verified light curves from 1 observer");
});

function loadCatalog({ facts, reply, disk = {} }) {
  const exports = {}, requests = [], writes = [];
  const files = new Map(Object.entries(disk));
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/lib/planet-catalog.ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, { exports, URL, URLSearchParams, setTimeout, clearTimeout, Date, JSON, Object, Promise, Map, process: { env: { EXOPLANET_WORLD_DATA_ROOT: "/data" }, pid: 1, cwd: () => "/" },
    require: name => ({ "server-only": {}, "node:path": { join: (...parts) => parts.join("/").replace(/\/[^/]+\/\.\.$/, "") },
      "node:fs/promises": { mkdir: async () => {}, readFile: async path => { if (!files.has(path)) throw new Error("ENOENT"); return files.get(path); },
        writeFile: async (path, text) => { files.set(path, text); }, rename: async (from, to) => { files.set(to, files.get(from)); files.delete(from); writes.push(to); } },
      "./gallery.ts": { planetKey }, "./planet-fact-text.ts": factText, "./planet-card.ts": card$,
      "./planet-facts.ts": { planetFacts: async name => { requests.push(name); return facts(name); }, catalogJson: async url => { requests.push(url.pathname.split("/").pop()); return reply(url); } } })[name] });
  return { ...exports, requests, writes, files };
}
const settle = () => new Promise(resolve => setImmediate(resolve));
//compare sandbox values as plain json
const plain = value => JSON.parse(JSON.stringify(value));

test("planet listings preserve counts and search without sending light curve files", () => {
  const first = { ...card("WASP-12 b"), secondaryObserverCode: "ABC", dataSource: "LCO", graphs: [{ url: "unused.png" }] };
  const second = { ...card("WASP-12 b", null, 8, "BBB"), secondaryObserverCode: null, dataSource: "ESO" };
  const [row] = planetListings([first, first, second, card("WASP-7 b")]);
  assert.equal(row.slug, "wasp-12-b");
  assert.equal(row.count, 3);
  assert.equal(row.terms.length, 2);
  assert.doesNotMatch(JSON.stringify(row), /graphs|fitSnr|unused.png/);
  const matches = query => row.terms.some(term => matchesGallerySearch(term, query));
  assert.ok(matches("WASP-12 ABC LCO") && matches("BBB ESO"));
  assert.equal(matches("BBB LCO"), false);
});

test("the grid retains specific artwork and replaces shared NASA category pictures", () => {
  const facts = planetFactsFromRow(wasp12);
  const entry = { type: "Gas Giant", facts, description: "Details", image: { generic: true } };
  const grid = card$.gridEntry(entry);
  assert.equal(grid.image, undefined);
  assert.equal(grid.description, undefined);
  assert.deepEqual(planetStats(grid.facts, 2), planetStats(facts, 2));
  assert.deepEqual(planetLook("WASP-12 b", grid), planetLook("WASP-12 b", entry));
  const specific = { generic: false, credit: "NASA" };
  assert.equal(card$.gridEntry({ ...entry, image: specific }).image, specific);
  assert.notEqual(planetLook("WASP-12 b", grid).seed, planetLook("WASP-43 b", grid).seed);
});

test("planet requests reuse verification and display saved listings while a refresh runs", async () => {
  let calls = 0, at = 1_000_000, waiting = Promise.withResolvers();
  const files = new Map(), writes = [];
  const card = { target: "WASP-12 b", observerCode: "TEST", secondaryObserverCode: null, dataSource: "LCO" };
  const load = () => {
    const modules = { "server-only": {}, react: { cache: fn => fn }, "node:crypto": { randomUUID }, "node:path": { join: (...names) => names.join("/") },
      "node:fs/promises": { readFile: async name => files.get(name), writeFile: async (name, text) => files.set(name, text),
        rename: async (from, to) => { files.set(to, files.get(from)); writes.push(to); } },
      "@/lib/gallery": { galleryCard: value => value, planetListings },
      "@/lib/gallery-server": { verifiedGallery: async unavailable => {
        calls++;
        const result = await waiting.promise;
        if (result.partial) unavailable();
        return result.cards;
      } },
      "@/lib/planet-card": card$,
      "@/lib/planet-catalog": { planetCatalog: async () => ({ wasp12b: { type: "Gas Giant", facts: planetFactsFromRow(wasp12) } }) },
    };
    for (const name of ["gallery-first", "planet-snapshot", "planet-index"]) {
      const exports = {};
      vm.runInNewContext(ts.transpileModule(readFileSync(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8"), {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
      }).outputText, { exports, require: id => modules[id], setTimeout, clearTimeout, Date: { now: () => at },
        process: { env: { EXOPLANET_WORLD_DATA_ROOT: "/data" }, pid: 7 } });
      modules[`@/lib/${name}`] = exports;
    }
    return { ...modules["@/lib/gallery-first"], ...modules["@/lib/planet-snapshot"], ...modules["@/lib/planet-index"] };
  };
  const cold = load();
  const index = cold.firstPlanetIndex();
  const gallery = cold.galleryCards();
  waiting.resolve({ cards: [card] });
  assert.equal((await index).rows.length, 1);
  assert.equal((await gallery).complete, true);
  assert.equal(calls, 1);
  assert.equal(writes.length, 1);
  const restarted = load();
  assert.equal((await restarted.firstPlanetIndex()).rows[0].count, 1);
  assert.equal(calls, 1);
  at += 31_000;
  waiting = Promise.withResolvers();
  const shown = await restarted.firstPlanetIndex();
  assert.equal(shown.refreshing, true);
  assert.equal(shown.catalog.wasp12b.type, "Gas Giant");
  const refresh = restarted.refreshPlanetIndex();
  waiting.resolve({ cards: [card, card], partial: true });
  assert.equal((await refresh).partial, true);
  assert.equal(calls, 2);
  assert.equal(writes.length, 1);
  waiting = Promise.withResolvers();
  const retry = restarted.refreshPlanetIndex();
  waiting.resolve({ cards: [card, card] });
  assert.equal((await retry).rows[0].count, 2);
  assert.equal(writes.length, 2);
  at += 16 * 60_000;
  const background = load();
  await background.savePlanetSnapshot(planetListings([card, card, card]));
  assert.equal((await restarted.firstPlanetIndex()).rows[0].count, 3);
  assert.equal(calls, 3);
  at += 16 * 60_000;
  waiting = Promise.withResolvers();
  const idle = load();
  const ready = await idle.firstPlanetIndex();
  assert.equal(ready.rows[0].count, 3);
  assert.equal(ready.refreshing, true);
  waiting.resolve({ cards: [card], partial: true });
  await idle.refreshPlanetIndex();
  assert.equal(writes.length, 3);
  at += 20 * 60_000;
  assert.equal(await idle.planetSnapshot(), undefined);
});

test("the existing gallery check updates planet listings even without new links", async () => {
  const cards = [card("WASP-12 b")], saved = [], timers = [], errors = [];
  const previous = { "wasp-12-b": createHash("sha256").update(JSON.stringify(cards)).digest("hex") };
  let incomplete = false;
  const modules = {
    "node:crypto": { createHash }, "node:fs/promises": { readFile: async () => JSON.stringify(previous) },
    "node:path": { join: (...names) => names.join("/") }, "@/lib/public-seo": { SITE_URL: "https://example.test" },
    "@/lib/gallery": { galleryCard: item => item, galleryPlanets, planetListings },
    "@/lib/gallery-server": { verifiedGallery: async unavailable => { if (incomplete) unavailable(); return cards; } },
    "@/lib/planet-snapshot": { savePlanetSnapshot: async rows => saved.push(rows) },
  };
  const exports = {};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/lib/gallery-indexnow.ts", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, { exports, require: id => modules[id], console: { error: (...args) => errors.push(args) },
    setTimeout: run => { timers.push(run); return { unref() {} }; },
    process: { env: { EXOPLANET_WORLD_DATA_ROOT: "/data", NODE_ENV: "production", NEXT_PUBLIC_APP_URL: "https://example.test" } } });
  exports.startGalleryIndexNow();
  await timers.shift()();
  assert.equal(errors.length, 0);
  assert.deepEqual(saved, [planetListings(cards)]);
  incomplete = true;
  await timers.shift()();
  assert.equal(errors.length, 1);
  assert.equal(saved.length, 1);
});

test("the catalog answers at once from what is saved and fills the rest in the background, two at a time", async () => {
  let running = 0, most = 0;
  const names = ["WASP-12 b", "HAT-P-32 b", "Qatar-1 b", "WASP-43 b", "TOI-9999.01"];
  const lookup = Promise.withResolvers();
  const cold = loadCatalog({ facts: async name => { most = Math.max(most, ++running); await lookup.promise; running--; return name.startsWith("TOI") ? null : { name }; },
    reply: url => url.pathname.endsWith("/exoplanet") ? [{ featured_media: 317626, acf: { exo_id: url.searchParams.get("exo_id"), planet_type: "Gas Giant", subtitle: "" } }]
      : { ...wasp12Media, credits: url.pathname.endsWith("317626") ? "NASA/JPL-Caltech" : "" } });
  //cold start renders without catalog data
  assert.deepEqual(plain(await cold.planetCatalog(names)), {});
  assert.equal(cold.writes.length, 0);
  assert.equal(running, 2);
  lookup.resolve();
  await settle();
  assert.equal(most, 2);
  const filled = await cold.planetCatalog(names);
  assert.deepEqual(Object.keys(filled), ["wasp12b", "hatp32b", "qatar1b", "wasp43b", "toi9999.01"]);
  assert.deepEqual([filled.wasp12b.facts.name, filled.wasp12b.type, filled.wasp12b.image.credit, filled["toi9999.01"].facts], ["WASP-12 b", "Gas Giant", "NASA/JPL-Caltech", null]);
  //each planet looked up once
  assert.equal(cold.requests.filter(name => names.includes(name)).length, 5);
  const file = JSON.parse(cold.files.get("/data/planet-catalog.json"));
  assert.deepEqual([file.version, Object.keys(file.entries).length, file.entries.wasp12b.complete, file.entries["toi9999.01"].complete], [3, 5, true, false]);

  const warm = loadCatalog({ facts: async () => { throw new Error("offline"); }, reply: () => { throw new Error("offline"); }, disk: { "/data/planet-catalog.json": cold.files.get("/data/planet-catalog.json") } });
  assert.equal((await warm.planetCatalogEntry("WASP-12b")).image.credit, "NASA/JPL-Caltech");
  assert.equal(warm.requests.length, 0);
});

test("a planet page waits a bounded time for a first lookup and never throws", async () => {
  const lookup = Promise.withResolvers();
  const slow = loadCatalog({ facts: async name => { await lookup.promise; return { name }; }, reply: () => [] });
  assert.equal(await slow.planetCatalogEntry("WASP-12 b", 10), null);
  lookup.resolve();
  await settle();
  assert.deepEqual(plain(await slow.planetCatalogEntry("WASP-12 b", 10)), { facts: { name: "WASP-12 b" } });
  //nasa failure keeps archive facts
  const partial = loadCatalog({ facts: async name => ({ name }), reply: () => { throw new Error("offline"); }, disk: { "/data/planet-catalog.json": "{not json" } });
  assert.deepEqual(plain(await partial.planetCatalogEntry("WASP-12 b")), { facts: { name: "WASP-12 b" } });
  await settle();
  assert.equal(JSON.parse(partial.files.get("/data/planet-catalog.json")).entries.wasp12b.complete, false);
  const failing = loadCatalog({ facts: async () => { throw new Error("offline"); }, reply: () => [] });
  assert.equal(await failing.planetCatalogEntry("WASP-12 b"), null);
  for (const name of ["", "x".repeat(81), "a/b", null, 7]) assert.equal(await failing.planetCatalogEntry(name), null);
  assert.deepEqual(plain(await failing.planetCatalog(["", null, "a/b"])), {});
});

const orbit$ = await import("../src/lib/planet-orbit.ts");
const { transitPosition } = await import("../src/lib/transit-geometry.ts");
const { anomalyAt, apoapsis, AU_PER_EARTH_RADIUS, AU_PER_JUPITER_RADIUS, AU_PER_SOLAR_RADIUS, cameraBasis, discRule, earthCamera, eccentricAnomaly, fitScale,
  MARKER_BELOW_PX, MERCURY_ORBIT_AU, orbitPath, orbitPathNear, orbitRows, orbitSystem, planetPosition, screenPoint, skyPosition, SPEED_STEPS, speedFor, speedLabel,
  transitWindow, trueAnomaly, viewPoint, viewWidthLabel } = orbit$;
//pscomppars values from 2026-11-26
const orbitRow = (name, period, axis, eccentricity, inclination, periastron, radj, star, teff, eqt) => ({ pl_name: name, pl_orbper: period, pl_orbsmax: axis,
  pl_orbeccen: eccentricity, pl_orbincl: inclination, pl_orblper: periastron, pl_radj: radj, pl_rade: radj * 11.209, st_rad: star, st_teff: teff, pl_eqt: eqt, pl_radelim: 0 });
const wasp12Orbit = orbitRow("WASP-12 b", 1.091418901, .0234, .0447, 81.8, 272.7, 1.965, 1.69, 6265, 2601);
const hd80606 = orbitRow("HD 80606 b", 111.436765, .4603, .93183, 89.24, -58.887, 1.032, 1.05, 5565, 405);
const near = (actual, expected, tolerance, label) => assert.ok(Math.abs(actual - expected) <= tolerance, `${label ?? "value"}: ${actual} is not within ${tolerance} of ${expected}`);

test("the archive's eccentricity, inclination and argument of periastron are read and range-checked", () => {
  for (const column of ["pl_orbeccen", "pl_orbincl", "pl_orblper", "pl_orbeccenlim", "pl_orbincllim", "pl_orblperlim"]) assert.ok(PLANET_FACT_COLUMNS.includes(column));
  const facts = planetFactsFromRow(hd80606);
  assert.deepEqual([facts.eccentricity, facts.inclinationDeg, facts.periastronDeg], [.93183, 89.24, -58.887]);
  assert.equal(planetFactsFromRow({ ...wasp12Orbit, pl_orbeccen: 0 }).eccentricity, 0);
  //upper limit is not an orbit shape
  const limit = planetFactsFromRow({ ...wasp12Orbit, pl_orbeccen: .33, pl_orbeccenlim: 1, pl_orbincllim: 0, pl_orblperlim: null });
  assert.deepEqual(["eccentricity" in limit, limit.eccentricityBelow, limit.inclinationDeg], [false, .33, 81.8]);
  const circle = orbitSystem(limit, true);
  assert.deepEqual([circle.eccentricity, circle.assumed.circular], [0, true]);
  assert.equal(Object.fromEntries(orbitRows(limit, circle)).Eccentricity, "Below 0.33 (upper limit). Drawn as a circle.");
  assert.equal("inclinationDeg" in planetFactsFromRow({ ...wasp12Orbit, pl_orbincllim: -1 }), false);
  assert.equal("periastronDeg" in planetFactsFromRow({ ...wasp12Orbit, pl_orblperlim: 1 }), false);
  for (const [column, key, bad] of [["pl_orbeccen", "eccentricity", [-.1, 1, 1.2, "0.1", null, NaN]], ["pl_orbincl", "inclinationDeg", [-1, 181, null]], ["pl_orblper", "periastronDeg", [-361, 400, null]]]) {
    for (const value of bad) assert.equal(key in planetFactsFromRow({ ...wasp12Orbit, [column]: value }), false, `${column} ${value}`);
  }
});

test("lengths convert to au with the IAU nominal radii", () => {
  near(AU_PER_SOLAR_RADIUS, .00465047, 1e-8);
  near(AU_PER_JUPITER_RADIUS, 4.7789e-4, 1e-8);
  near(AU_PER_EARTH_RADIUS, 4.2635e-5, 1e-9);
  near(AU_PER_JUPITER_RADIUS / AU_PER_EARTH_RADIUS, 11.209, .001);
  const system = orbitSystem(planetFactsFromRow(wasp12Orbit), true);
  near(system.starRadiusAu, 1.69 * .00465047, 1e-8);
  near(system.planetRadiusAu, 1.965 * 4.7789e-4, 1e-8);
  assert.deepEqual([system.axisAu, system.eccentricity, system.inclinationDeg, system.periastronDeg, system.periodDays], [.0234, .0447, 81.8, 272.7, 1.091418901]);
  assert.deepEqual(system.assumed, { circular: false, edgeOn: false, periastron: false });
  assert.equal(MERCURY_ORBIT_AU, .387);
});

test("no orbit is drawn without the orbit's size, the star's radius or the period, and missing shape values are named", () => {
  const facts = planetFactsFromRow(wasp12Orbit);
  for (const missing of ["orbitAu", "starRadiusSun", "periodDays"]) { const partial = { ...facts }; delete partial[missing]; assert.equal(orbitSystem(partial, true), null, missing); }
  assert.equal(orbitSystem(null, true), null);
  assert.equal(orbitSystem(undefined, true), null);
  //periastron inside star is catalog error
  assert.equal(orbitSystem({ ...facts, eccentricity: .9 }, true), null);
  const bare = { name: "X b", orbitAu: .05, starRadiusSun: 1, periodDays: 4 };
  const assumed = orbitSystem(bare, true);
  assert.deepEqual([assumed.eccentricity, assumed.inclinationDeg, assumed.planetRadiusAu], [0, 90, undefined]);
  assert.deepEqual(assumed.assumed, { circular: true, edgeOn: true, periastron: false });
  //non transiting planet gets no inclination
  const unknown = orbitSystem(bare, false);
  assert.equal("inclinationDeg" in unknown, false);
  assert.equal(transitWindow(unknown), null);
  assert.equal(orbitSystem({ ...bare, eccentricity: .3 }, true).assumed.periastron, true);
  const rows = Object.fromEntries(orbitRows(bare, assumed));
  assert.equal(rows.Eccentricity, "Not in the archive. Drawn as a circle.");
  assert.equal(rows.Inclination, "Not in the archive. Drawn edge-on (90°) because the planet transits.");
  assert.equal(rows["Planet radius"], "Not in the archive. Only the planet's position is marked.");
  assert.deepEqual(orbitRows(facts, orbitSystem(facts, true)), [["Orbit radius (semi-major axis)", "0.0234 au"], ["Eccentricity", "0.0447"], ["Period", "1.09 days"],
    ["Inclination", "81.8°"], ["Star radius", "1.69 R_☉ (0.00786 au)"], ["Planet radius", "1.97 R_J (0.000939 au)"]]);
});

test("Kepler's equation is solved for every eccentricity and the planet moves fastest at periastron", () => {
  for (const e of [0, .0447, .3, .6, .8, .93183, .99]) {
    for (let index = -40; index <= 80; index++) {
      const M = index * Math.PI / 20 + .013, E = eccentricAnomaly(M, e);
      near(E - e * Math.sin(E), M, 1e-10, `e=${e} M=${M}`);
    }
  }
  assert.equal(eccentricAnomaly(1.2, 0), 1.2);
  near(eccentricAnomaly(Math.PI, .7), Math.PI, 1e-12);
  //e is 90 degrees at 0.5 eccentricity
  near(eccentricAnomaly(Math.PI / 2 - .5, .5), Math.PI / 2, 1e-12);
  near(trueAnomaly(Math.PI / 2, .5), 2 * Math.PI / 3, 1e-12);
  const system = orbitSystem(planetFactsFromRow(hd80606), true), P = system.periodDays;
  const distance = days => Math.hypot(...planetPosition(system, days));
  const days = Array.from({ length: 4000 }, (_, index) => P * index / 4000);
  const closest = days.reduce((best, day) => distance(day) < distance(best) ? day : best);
  near(distance(closest), system.axisAu * (1 - system.eccentricity), 1e-4);
  near(Math.max(...days.map(distance)), apoapsis(system), 1e-6);
  //hd 80606 b transits after periastron
  near(P - closest, 5.78, .1, "days from periastron to transit");
  //kepler second law gives speed ratio
  const speed = day => Math.hypot(...planetPosition(system, day + 1e-4).map((value, axis) => value - planetPosition(system, day - 1e-4)[axis]));
  near(speed(closest) / speed(closest + P / 2), (1 + system.eccentricity) / (1 - system.eccentricity), .3);
  const area = day => { const [x1, y1] = planetPosition(system, day), [x2, y2] = planetPosition(system, day + .01); return Math.abs(x1 * y2 - x2 * y1) / 2; };
  near(area(closest) / area(closest + P / 2), 1, 1e-3);
  //one period later planet returns
  planetPosition(system, 3).forEach((value, axis) => near(planetPosition(system, 3 + P)[axis], value, 1e-12));
  near(anomalyAt(system, P) - anomalyAt(system, 0), 2 * Math.PI, 1e-9);
});

test("the camera's axes are perpendicular, the projection has no perspective and the orbit line passes through the planet", () => {
  for (const camera of [{ azimuth: 0, elevation: 0 }, { azimuth: -.56, elevation: .52 }, { azimuth: 2.2, elevation: -1.1 }, earthCamera(81.8)]) {
    const { right, up, toward } = cameraBasis(camera), dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    for (const [a, b, expected] of [[right, right, 1], [up, up, 1], [toward, toward, 1], [right, up, 0], [right, toward, 0], [up, toward, 0]]) near(dot(a, b), expected, 1e-12);
    const cross = [right[1] * up[2] - right[2] * up[1], right[2] * up[0] - right[0] * up[2], right[0] * up[1] - right[1] * up[0]];
    cross.forEach((value, axis) => near(value, toward[axis], 1e-12));
    //moving toward viewer changes depth only
    const basis = { right, up, toward }, point = [.01, -.02, .005], nearer = point.map((value, axis) => value + .3 * toward[axis]);
    near(viewPoint(nearer, basis).x, viewPoint(point, basis).x, 1e-12);
    near(viewPoint(nearer, basis).y, viewPoint(point, basis).y, 1e-12);
    near(viewPoint(nearer, basis).depth - viewPoint(point, basis).depth, .3, 1e-12);
  }
  //top down view keeps lengths in plane
  const above = cameraBasis({ azimuth: .4, elevation: Math.PI / 2 }), seen = viewPoint([.03, .04, 0], above);
  near(Math.hypot(seen.x, seen.y), .05, 1e-12);
  assert.deepEqual(screenPoint({ x: .01, y: .02 }, { x: 0, y: 0 }, 1000, 300, 200), { x: 310, y: 180 });
  assert.deepEqual(screenPoint({ x: .01, y: .02 }, { x: .01, y: .02 }, 1000, 300, 200), { x: 300, y: 200 });
  const system = orbitSystem(planetFactsFromRow(hd80606), true);
  const path = orbitPath(system, 64);
  assert.equal(path.length, 65);
  path[0].forEach((value, axis) => near(path[64][axis], value, 1e-12));
  //nearest corner is the planet centre
  const scale = 100 / system.planetRadiusAu, E = anomalyAt(system, 7), line = orbitPathNear(system, E, scale), planet = planetPosition(system, 7);
  const gaps = line.map(point => Math.hypot(...point.map((value, axis) => value - planet[axis])) * scale);
  assert.equal(Math.min(...gaps), 0);
  const sorted = [...gaps].sort((a, b) => a - b);
  assert.ok(sorted[1] < 2500 && sorted[1] > 1, `nearest step ${sorted[1]} px`);
  assert.ok(line.length < 900);
  line[0].forEach((value, axis) => near(line[line.length - 1][axis], value, 1e-12));
});

test("bodies are drawn at true size with a ring marker below 1.5 px, never enlarged", () => {
  assert.equal(MARKER_BELOW_PX, 1.5);
  const system = orbitSystem(planetFactsFromRow(wasp12Orbit), true);
  //whole orbit view marks planet not star
  const whole = fitScale(apoapsis(system), 1100, 460);
  near(whole * apoapsis(system), 230 * .86, 1e-9);
  assert.equal(fitScale(apoapsis(system), 460, 1100), whole);
  const planet = discRule(system.planetRadiusAu, whole), star = discRule(system.starRadiusAu, whole);
  near(planet.radius, system.planetRadiusAu * whole, 1e-12);
  assert.deepEqual([planet.marker, star.marker], [false, false]);
  //mercury view shrinks planet but marks it
  const wide = fitScale(MERCURY_ORBIT_AU, 1100, 460), small = discRule(system.planetRadiusAu, wide);
  assert.equal(small.marker, true);
  near(small.radius, .48, .01);
  //drawn radius ratio equals real ratio
  for (const scale of [1, wide, whole, 1e6]) near(discRule(system.planetRadiusAu, scale).radius / discRule(system.starRadiusAu, scale).radius, system.planetRadiusAu / system.starRadiusAu, 1e-12);
  assert.deepEqual([discRule(1, 1.49).marker, discRule(1, 1.5).marker], [true, false]);
});

test("the view from Earth agrees with the transit view and gives the archive's transit", () => {
  assert.deepEqual(earthCamera(90), { azimuth: 0, elevation: 0 });
  near(earthCamera(81.8).elevation, -8.2 * Math.PI / 180, 1e-12);
  //circular orbit matches transit view geometry
  const circular = { axisAu: .0234, eccentricity: 0, periodDays: 1.0914, periastronDeg: 90, inclinationDeg: 81.8, starRadiusAu: 1.69 * AU_PER_SOLAR_RADIUS, planetRadiusAu: 1.965 * AU_PER_JUPITER_RADIUS, assumed: {} };
  const geometry = { radiusRatio: circular.planetRadiusAu / circular.starRadiusAu, scaledAxis: circular.axisAu / circular.starRadiusAu, inclination: 81.8, u1: .3, u2: .2 };
  for (const phase of [-.3, -.05, -.01, 0, .02, .1, .25, .5]) {
    const sky = skyPosition(circular, phase * circular.periodDays), expected = transitPosition(phase, geometry);
    near(sky.x, expected.x, 1e-9, `x at phase ${phase}`);
    near(sky.y, expected.y, 1e-9, `y at phase ${phase}`);
    if (Math.abs(Math.abs(phase) - .25) > 1e-9) assert.equal(sky.inFront, Math.cos(2 * Math.PI * phase) >= 0);
  }
  //circle has no periastron so result matches
  near(skyPosition({ ...circular, periastronDeg: 17 }, .03).x, skyPosition(circular, .03).x, 1e-12);
  //wasp 12 b archive impact and duration
  const wasp12 = transitWindow(orbitSystem(planetFactsFromRow(wasp12Orbit), true));
  near(wasp12.impact, .424, .03);
  near(wasp12.durationHours, 3.001, .15);
  near(wasp12.ingressDays, -wasp12.egressDays, .002);
  //hd 80606 b archive impact and duration
  const hd = transitWindow(orbitSystem(planetFactsFromRow(hd80606), true));
  near(hd.impact, .75, .08);
  near(hd.durationHours, 11.98, 1.2);
  //tilted far enough planet misses star
  assert.equal(transitWindow({ ...circular, inclinationDeg: 60 }), null);
});

test("playback speed and view width read in plain words", () => {
  assert.equal(speedLabel(2), "1 second = 2 hours");
  assert.equal(speedLabel(1), "1 second = 1 hour");
  assert.equal(speedLabel(.25), "1 second = 15 minutes");
  assert.equal(speedLabel(1 / 60), "1 second = 1 minute");
  assert.equal(speedLabel(120), "1 second = 5 days");
  assert.equal(speedLabel(8766), "1 second = 1 year");
  for (const step of SPEED_STEPS) assert.match(speedLabel(step), /^1 second = [\d.,]+ (minute|hour|day|year)s?$/);
  //orbit and transit playback durations
  assert.equal(SPEED_STEPS[speedFor(1.091418901 * 24, 10)], 2);
  assert.equal(SPEED_STEPS[speedFor(3, 6)], .5);
  assert.equal(speedFor(1e-6, 10), 0);
  assert.equal(viewWidthLabel(1100, 1100 / .094), "View is 0.094 au wide");
});
