import test from "node:test";
import assert from "node:assert/strict";
import { allowedBrowserCatalog, validBrowserCatalogQuery } from "../src/lib/browser-catalog.ts";
import { localWorkspaceUrl } from "../src/lib/local-execution.ts";
import { solvedTargetPixel } from "../src/lib/reference-aids.ts";
import { BROWSER_MAX_SOURCE_BYTES, DEFAULT_REDUCTION_EXECUTION, executionForSize, requestedExecution } from "../src/lib/reduction-execution.ts";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { browserSourceReceipt, verifyBrowserSourceReceipt } from "../src/lib/browser-source.ts";
import { browserReferenceImage } from "../src/lib/browser-reference-image.ts";

test("cached older workers cannot turn their JSON export metadata into an invalid image upload", () => {
  for (const reply of [{ path: "/observations/reference.fits", hints: {} }, { image: undefined }, { image: new Uint8Array() }]) {
    assert.throws(() => browserReferenceImage(reply), /runtime is out of date.*saved observation is preserved/);
  }
  const image = new Uint8Array(2880);
  image.set(new TextEncoder().encode("SIMPLE  =                    T"));
  assert.equal(browserReferenceImage({ image, hints: {} }), image);
});

test("new reductions default to the browser and larger files automatically select the server", () => {
  assert.equal(DEFAULT_REDUCTION_EXECUTION, "browser");
  for (const query of ["", "?execution=browser", "?execution=unknown"]) assert.equal(requestedExecution(query), "browser");
  assert.equal(requestedExecution("?execution=server"), "server");
  assert.equal(executionForSize("browser", BROWSER_MAX_SOURCE_BYTES), "browser");
  assert.equal(executionForSize("browser", BROWSER_MAX_SOURCE_BYTES + 1), "server");
  assert.equal(executionForSize("server", 1), "server");
});

test("uploading an oversized file uses the server once, without staging it in browser storage", async () => {
  const source = readFileSync(new URL("../src/components/transit-dashboard.tsx", import.meta.url), "utf8");
  const start = source.indexOf("  const uploadObservation = (file: File)");
  const body = ts.transpileModule(source.slice(start, source.indexOf("\n  const prepareNew", start)), {}).outputText;
  for (const [preferred, size, expected] of [["browser", BROWSER_MAX_SOURCE_BYTES, "browser"], ["browser", BROWSER_MAX_SOURCE_BYTES + 1, "server"], ["server", 100, "server"]]) {
    const calls = [], stored = [], selected = [];
    const file = { name: "observation.zip", size };
    const context = { execution: preferred, executionForSize, user: { id: "owner" },
      setExecution: value => selected.push(value), setToast: () => {}, setUploadProgress: () => {},
      stageBrowserUpload: async (_user, input) => { stored.push(input); return { id: "browser-job" }; },
      openSignIn: () => { throw Error("Unexpected sign-in"); }, isNewObservationPath: () => true,
      window: { location: { pathname: "/observations/new", assign: path => calls.push({ navigation: path }) } },
      XMLHttpRequest: class { upload = {}; open(method, path) { calls.push({ method, path }); } setRequestHeader() {} send(input) { calls.push({ uploaded: input }); } },
      apiErrorMessage: () => "Unexpected staging error",
    };
    vm.createContext(context);
    vm.runInContext(body + "\nglobalThis.upload = uploadObservation;", context);
    context.upload(file);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(stored.length, expected === "browser" ? 1 : 0);
    assert.equal(calls.filter(call => call.uploaded).length, expected === "server" ? 1 : 0);
    if (preferred === "browser" && expected === "server") assert.deepEqual(selected, ["server"]);
  }
});

test("browser transfer receipts bind original bytes to the owner and observation and expire", () => {
  const source = { owner: "owner", jobId: "job", checksum: "a".repeat(64), size: 123, name: "observation.zip" };
  const secret = "test-only-browser-source-secret-".repeat(2), now = 1_700_000_000_000;
  const receipt = browserSourceReceipt(source, secret, now);
  assert.equal(verifyBrowserSourceReceipt(receipt, "owner", "job", secret, now).checksum, source.checksum);
  assert.equal(verifyBrowserSourceReceipt(receipt, "other", "job", secret, now), null);
  assert.equal(verifyBrowserSourceReceipt(receipt, "owner", "other", secret, now), null);
  assert.equal(verifyBrowserSourceReceipt(receipt.slice(0,-1) + (receipt.endsWith("a") ? "b" : "a"), "owner", "job", secret, now), null);
  assert.equal(verifyBrowserSourceReceipt(receipt, "owner", "job", secret, now + 24*60*60_000), null);
  assert.equal(verifyBrowserSourceReceipt(receipt, "owner", "job", "changed-"+secret, now), null);
});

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
