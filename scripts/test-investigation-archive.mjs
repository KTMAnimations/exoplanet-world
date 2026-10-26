import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";

const require = createRequire(import.meta.url);
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function evidence() {
  const exports = {};
  const classes = new Proxy({}, { get: (_, name) => String(name) });
  const mocks = { react: React, "react/jsx-runtime": require("react/jsx-runtime"), "lucide-react": require("lucide-react"), "./discovery.module.css": { __esModule: true, default: classes } };
  const source = ts.transpileModule(readFileSync(new URL("../src/components/investigation-archive.tsx", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? require(name), Math, Number, String, Object });
  return exports.InvestigationArchiveEvidence;
}

const archive = {
  version: "archive-checks-1", rows: [], radius_arcsec: 150, ephemeris_source: "SPOC TCE uncertainties, zero covariance assumed", depth_ppm: 522.4,
  target: null, blended: [{ source_id: "659575410220979648", rp: 8.58, g: 9.1, separation_arcsec: 0 }, { source_id: "6595754102209424512", rp: 8.57, g: 9.1, separation_arcsec: 1 }],
  stars_total: 25, stars: [
    { source_id: "11", separation_arcsec: 30.2, rp: 15, g: 15.5, band: "RP", required_depth: 0.1, photometry: "eclipse" },
    { source_id: "12", separation_arcsec: 61, rp: null, g: 18, band: "G − 1", required_depth: 0.0004, photometry: null },
  ],
  variables_total: 1, variables: [{ catalog: "VSX", name: "ASASSN-V J1", type: "EA", period_days: 6.0006, separation_arcsec: 36.4, period_ratio: 2, binary: true, exoplanet: false, url: "https://vizier.cds.unistra.fr/viz-bin/VizieR?-source=B/vsx" }],
  ztf: { status: "checked", finding: null }, rubin: { status: "not_evaluated", finding: "Rubin data access is not configured on this server." },
  lco: { status: "checked", finding: "48 public frames on 1 night during predicted transits, 1 with baseline before and after.", frames: 120, truncated: false, archive: "https://archive.lco.global/",
    nights: [{ night: "2023-05-01", site: "lsc", telescope: "1m0a", instrument: "fa15", filter: "ip", object: "TOI-966", frames: 120, in_transit: 48, before: 40, after: 32,
      timing_reliable: true, predicted_mid_bjd_tdb: 2460066.61234, timing_sigma_minutes: 6.2, first: "", last: "" }] },
};

test("archive evidence lists blends, neighbors, variables and LCO nights", () => {
  const html = renderToStaticMarkup(React.createElement(evidence(), { archive }));
  assert.match(html, /Timing: SPOC TCE uncertainties, zero covariance assumed/);
  assert.match(html, /Depth used: 522 ppm/);
  assert.match(html, /resolves 2 stars within 2″ of this TIC star: 659575410220979648 \(RP 8\.58, 0\.0″\)/);
  assert.match(html, /<td>30\.2″<\/td><td>RP 15\.00<\/td><td>10\.0%<\/td><td>Dims at transit times<\/td>/);
  assert.match(html, /G 18\.00<small>No RP; G − 1 used<\/small><\/td><td>400 ppm<\/td><td>No usable data/);
  assert.match(html, /Closest 2 of 25; all are in the exported report/);
  assert.match(html, /Rubin: Rubin data access is not configured on this server/);
  assert.match(html, /<td>6\.00060 d<\/td><td>36″<\/td><td>Twice<\/td>/);
  assert.match(html, /48 of 120<\/td><td>Before and after<\/td><td>BJD_TDB 2460066\.6123<small>± 6 min/);
  assert.match(html, /search New observation → LCO for the archive object and night/);
});

test("reports without archive checks render nothing, and empty sections say so", () => {
  const Evidence = evidence();
  assert.equal(renderToStaticMarkup(React.createElement(Evidence, { archive: { rows: [] } })), "");
  const html = renderToStaticMarkup(React.createElement(Evidence, { archive: { ...archive, blended: [], stars: [], stars_total: 0, variables: [], lco: { status: "checked", finding: "No public LCO frames cover this star.", nights: [] } } }));
  assert.match(html, /None within 2\.5′/);
  assert.match(html, /None listed within 2\.5′/);
  assert.match(html, /No public LCO frames cover this star/);
  assert.doesNotMatch(html, /Frames in transit/);
});
