import test from "node:test";
import assert from "node:assert/strict";
import { galleryPlanets, matchesGallerySearch, planetBySlug, planetKey, planetSummary } from "../src/lib/gallery.ts";
import { planetCatalogKey } from "../src/lib/finder-chart.ts";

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
