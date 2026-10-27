import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import ts from "typescript";
import * as plainFindings from "../src/lib/plain-findings.ts";

const require = createRequire(import.meta.url);
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function evidence() {
  const exports = {};
  const classes = new Proxy({}, { get: (_, name) => String(name) });
  const mocks = { react: React, "react/jsx-runtime": require("react/jsx-runtime"), "lucide-react": require("lucide-react"), "./discovery.module.css": { __esModule: true, default: classes }, "@/lib/plain-findings": plainFindings };
  const source = ts.transpileModule(readFileSync(new URL("../src/components/investigation-archive.tsx", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name] ?? require(name), Math, Number, String, Object });
  return exports.InvestigationArchiveEvidence;
}

const archive = {
  version: "archive-checks-1", rows: [], radius_arcsec: 150, ephemeris_source: "TESS joint fit (no catalog errors)", depth_ppm: 522.4,
  target: null, blended: [{ source_id: "659575410220979648", rp: 8.58, g: 9.1, separation_arcsec: 0 }, { source_id: "6595754102209424512", rp: 8.57, g: 9.1, separation_arcsec: 1 }],
  stars_total: 25, stars: [
    { source_id: "11", separation_arcsec: 30.2, rp: 15, g: 15.5, band: "RP", required_depth: 0.1, photometry: "eclipse" },
    { source_id: "12", separation_arcsec: 61, rp: null, g: 18, band: "G − 1", required_depth: 0.0004, photometry: null },
  ],
  variables_total: 1, variables: [{ catalog: "VSX", name: "ASASSN-V J1", type: "EA", period_days: 6.0006, separation_arcsec: 36.4, period_ratio: 2, binary: true, exoplanet: false, url: "https://vizier.cds.unistra.fr/viz-bin/VizieR?-source=B/vsx" }],
  ztf: { status: "checked", finding: null }, rubin: { status: "not_evaluated", finding: "Not configured." },
  lco: { status: "checked", finding: "48 frames in transit on 1 night, 1 with baseline.", frames: 120, truncated: false, archive: "https://archive.lco.global/",
    nights: [{ night: "2023-05-01", site: "lsc", telescope: "1m0a", instrument: "fa15", filter: "ip", object: "TOI-966", frames: 120, in_transit: 48, before: 40, after: 32,
      timing_reliable: true, predicted_mid_bjd_tdb: 2460066.61234, timing_sigma_minutes: 6.2, first: "", last: "" }] },
};

test("archive evidence lists blends, possible sources, variables and LCO nights", () => {
  const html = renderToStaticMarkup(React.createElement(evidence(), { archive }));
  assert.match(html, /Stars within 2\.5′ · transit times measured across TESS sectors/);
  assert.match(html, /Blended with the target: 659575410220979648 \(RP 8\.58\), 6595754102209424512 \(RP 8\.57\)/);
  assert.match(html, /<td>30\.2″<\/td><td>RP 15\.00<\/td><td>10\.0%<\/td><td>Dims in transit<\/td>/);
  assert.match(html, /<td>G 18\.00<\/td><td>400 ppm<\/td><td>—<\/td>/);
  assert.match(html, /2 of 25 shown/);
  assert.match(html, /ZTF: — · Rubin: Not configured\./);
  assert.match(html, /<td>6\.00060 d<\/td><td>36″<\/td><td>2×<\/td>/);
  assert.match(html, /48 of 120<\/td><td>before, after<\/td><td>2460066\.6123 ± 6 min/);
  assert.match(html, /To reduce them: New observation → LCO/);
});

test("reports without archive checks render nothing, and empty sections say None", () => {
  const Evidence = evidence();
  assert.equal(renderToStaticMarkup(React.createElement(Evidence, { archive: { rows: [] } })), "");
  const html = renderToStaticMarkup(React.createElement(Evidence, { archive: { ...archive, blended: [], stars: [], stars_total: 0, variables: [], lco: { status: "checked", finding: "None cover the star.", nights: [] } } }));
  assert.equal((html.match(/None\./g) ?? []).length, 3);
  assert.doesNotMatch(html, /In transit/);
});
