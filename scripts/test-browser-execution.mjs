import test from "node:test";
import assert from "node:assert/strict";
import { allowedBrowserCatalog, validBrowserCatalogQuery } from "../src/lib/browser-catalog.ts";
import { localWorkspaceUrl } from "../src/lib/local-execution.ts";
import { solvedTargetPixel } from "../src/lib/reference-aids.ts";

test("browser catalogue relay allows public science data and rejects arbitrary hosts, uploads and credentials", () => {
  for (const address of [
    "https://exoplanetarchive.ipac.caltech.edu/TAP/sync?query=select+pl_name+from+ps",
    "https://apps.aavso.org/vsp/api/chart/?ra=12&dec=3",
    "https://vsx.aavso.org/index.php?view=api.list",
    "https://ftp.gwdg.de/pub/misc/phoenix/SpecInt50FITS/PHOENIX-ACES-AGSS-COND-SPECINT-2011/Z+0.0/",
    "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de430.bsp",
    "https://hpiers.obspm.fr/iers/eop/eopc04/eopc04.1962-now",
  ]) assert.ok(allowedBrowserCatalog(address, "GET"), address);
  for (const address of ["http://localhost:8001/jobs", "http://169.254.169.254/latest/meta-data/",
    "https://exoplanetarchive.ipac.caltech.edu.evil.test/TAP/sync", "https://secret:password@apps.aavso.org/vsp/api/chart/",
    "file:///etc/passwd", "https://apps.aavso.org/account/", "https://apps.aavso.org:8765/vsp/api/chart/",
    "https://ftp.gwdg.de/pub/misc/phoenix/SpecInt50FITS/../../private",
  ]) assert.equal(allowedBrowserCatalog(address, "GET"), null, address);
  assert.ok(allowedBrowserCatalog("https://gea.esac.esa.int/tap-server/tap/sync", "POST"));
  assert.ok(allowedBrowserCatalog("https://gaia.ari.uni-heidelberg.de/tap/sync", "POST"));
  assert.equal(allowedBrowserCatalog("https://apps.aavso.org/vsp/api/chart/", "POST"), null);
  assert.equal(allowedBrowserCatalog("https://gaia.ari.uni-heidelberg.de/tap/sync", "PUT"), null);
  assert.equal(allowedBrowserCatalog("http://apps.aavso.org/vsp/api/chart/", "GET").protocol, "https:");
});

test("browser runs open the browser workspace, without a loopback/helper URL", () => {
  const id = "11111111-1111-4111-8111-111111111111";
  assert.equal(localWorkspaceUrl({ kind: "local", runtime: "browser" }, id), `/browser/index.html#job=${id}`);
  assert.equal(localWorkspaceUrl({ kind: "local", runtime: "browser" }, "https://evil.test"), "/browser/index.html");
});

test("unverified FITS-header WCS never automatically selects a scientific target", () => {
  const reference = { reference_file: "image.fits", frame_review_revision: "revision", width: 100, height: 100 };
  const solution = { ...reference, solver: "header", state: "succeeded", planet_name: "WASP-12 b",
    markers: [{ kind: "catalog-target", pixel: [42, 42] }] };
  assert.equal(solvedTargetPixel(solution, reference, "WASP-12 b"), null);
});

test("catalogue POST accepts bounded read-only Gaia forms and rejects file uploads", () => {
  const form = { REQUEST: "doQuery", LANG: "ADQL", FORMAT: "csv", MAXREC: "2000", QUERY: "SELECT TOP 2000 ra,dec FROM gaiadr3.gaia_source" };
  assert.equal(validBrowserCatalogQuery(new URLSearchParams(form).toString()), true);
  assert.equal(validBrowserCatalogQuery(new URLSearchParams({ ...form, UPLOAD: "observation.fits" }).toString()), false);
  assert.equal(validBrowserCatalogQuery(new URLSearchParams({ ...form, MAXREC: "9999" }).toString()), false);
  assert.equal(validBrowserCatalogQuery(new URLSearchParams({ ...form, QUERY: "DELETE FROM gaiadr3.gaia_source" }).toString()), false);
  assert.equal(validBrowserCatalogQuery("SIMPLE  =                    T"), false);
});
