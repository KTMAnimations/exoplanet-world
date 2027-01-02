import * as reloadHolds from "../src/lib/reload-holds.ts";
import { downloadDirectoryFrames, frameTransferReport, ORIGINAL_DOWNLOAD_CONCURRENCY, passingTransferFailure } from "../src/lib/browser-directory-transfer.ts";
import test from "node:test";
import assert from "node:assert/strict";
import { allowedBrowserCatalog, browserCatalogCacheControl, downloadPhoenixBatch, validBrowserCatalogQuery, validPhoenixBatch } from "../src/lib/browser-catalog.ts";
import { solvedTargetPixel } from "../src/lib/reference-aids.ts";
import { archiveImportNeedsServer, DEFAULT_REDUCTION_EXECUTION, requestedExecution } from "../src/lib/reduction-execution.ts";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { browserSourceReceipt, verifyBrowserSourceReceipt } from "../src/lib/browser-source.ts";
import { browserReferenceImage } from "../src/lib/browser-reference-image.ts";
import { browserSourceNeedsReconnect } from "../src/lib/browser-source-recovery.ts";
import { serializeQuality } from "../src/lib/jobs.ts";
import { fitSnr } from "../src/lib/fit-snr.ts";
import { BROWSER_EXPANDED_LIMIT, checkBrowserArchive } from "../src/lib/browser-archive-limit.ts";
import { ApiResponseError, scienceRuntimeNeedsReload } from "../src/lib/api-response.ts";
import { browserStorageBudget, LocalSourceUnavailable, readLocalSource, writeLocalSource } from "../src/lib/browser-disk-storage.ts";
import { receiptUrl } from "../src/lib/aavso-receipt.ts";
import * as storagePlan from "../src/lib/browser-storage-plan.ts";
import { createHash } from "node:crypto";
import { reductionProgress } from "../src/lib/reduction-progress.ts";
import { backgroundTimeout, resetBackgroundTimerForTests, TICKER_SOURCE } from "../src/lib/background-timer.ts";
import * as archiveProviders from "../src/lib/archive-providers.ts";
//modules workspace imports that tests keep
const workspaceStubs = { '@/lib/archive-providers': archiveProviders, '@/components/latest-frame': { LatestFrame: 'LatestFrame', latestFrameIndex: () => null } };

test('artificial Chromium estimates do not impose a false 10 GiB cap, while actual budgets remain checked', () => {
  const gib = 1024 ** 3;
  for (const agent of ['Chrome/156.0.0.0', 'HeadlessChrome/156.0.0.0', 'Chromium/156.0.0.0', 'Edg/156.0.0.0']) {
    assert.equal(browserStorageBudget({ usage: 3*gib, quota: 13*gib }, agent), null);
  }
  assert.equal(browserStorageBudget({ usage: 3*gib, quota: 13*gib }, 'Firefox/144.0'), 10*gib);
  assert.equal(browserStorageBudget({ usage: 3*gib, quota: 28*gib }, 'Chrome/156.0'), 25*gib);
  assert.equal(browserStorageBudget({ usage: 0, quota: 512*1024**2 }, 'Chrome/156.0'), 512*1024**2);
  assert.equal(browserStorageBudget(undefined, 'Chrome/156.0'), null);
});

function archiveWithDeclaredSizes(sizes) {
  const directory = new Uint8Array(sizes.length * 46);
  const view = new DataView(directory.buffer);
  for (const [index, size] of sizes.entries()) {
    const offset = index * 46;
    view.setUint32(offset, 0x02014b50, true);
    view.setUint32(offset + 24, size, true);
  }
  const end = new Uint8Array(22);
  const footer = new DataView(end.buffer);
  footer.setUint32(0, 0x06054b50, true);
  footer.setUint16(8, sizes.length, true);
  footer.setUint16(10, sizes.length, true);
  footer.setUint32(12, directory.length, true);
  return Object.assign(new Blob([directory, end]), { name: "frames.zip" });
}

test("browser archive preflight reads declared expanded ZIP size without unpacking it", async () => {
  assert.equal(await checkBrowserArchive(archiveWithDeclaredSizes([BROWSER_EXPANDED_LIMIT])), "fits");
  assert.equal(await checkBrowserArchive(archiveWithDeclaredSizes([BROWSER_EXPANDED_LIMIT, 1])), "too-large");
  assert.equal(await checkBrowserArchive(archiveWithDeclaredSizes([0xffffffff])), "server-only");
  assert.equal(await checkBrowserArchive(archiveWithDeclaredSizes(Array(10_001).fill(0))), "server-only");
  assert.equal(await checkBrowserArchive(Object.assign(new Blob(["report"]), { name: "report.txt" })), "fits");
  assert.equal(await checkBrowserArchive(Object.assign(new Blob(["broken"]), { name: "broken.zip" })), "server-only");
});

test('disk-backed archives lift the aggregate RAM cap while retaining ZIP and file-count validation', async () => {
  assert.equal(await checkBrowserArchive(archiveWithDeclaredSizes([BROWSER_EXPANDED_LIMIT, 1]), true), 'fits');
  assert.equal(await checkBrowserArchive(archiveWithDeclaredSizes(Array(10_001).fill(0)), true), 'server-only');
  const directory = new Uint8Array(58), view = new DataView(directory.buffer);
  view.setUint32(0, 0x02014b50, true);
  view.setUint32(24, 0xffffffff, true); view.setUint16(30, 12, true);
  view.setUint16(46, 1, true); view.setUint16(48, 8, true); view.setBigUint64(50, BigInt(15 * 1024 ** 3), true);
  const record = new Uint8Array(56), wide = new DataView(record.buffer);
  wide.setUint32(0, 0x06064b50, true); wide.setBigUint64(4, BigInt(44), true);
  wide.setBigUint64(24, BigInt(1), true); wide.setBigUint64(32, BigInt(1), true); wide.setBigUint64(40, BigInt(directory.length), true);
  const locator = new Uint8Array(20), address = new DataView(locator.buffer);
  address.setUint32(0, 0x07064b50, true); address.setBigUint64(8, BigInt(directory.length), true); address.setUint32(16, 1, true);
  const footer = new Uint8Array(22), end = new DataView(footer.buffer);
  end.setUint32(0, 0x06054b50, true); end.setUint16(8, 0xffff, true); end.setUint16(10, 0xffff, true);
  end.setUint32(12, 0xffffffff, true); end.setUint32(16, 0xffffffff, true);
  const file = Object.assign(new Blob([directory, record, locator, footer]), { name: 'large.zip' });
  assert.equal(await checkBrowserArchive(file, true), 'fits');
  assert.equal(await checkBrowserArchive(file, false), 'too-large');
  address.setBigUint64(8, BigInt(2 ** 54), true);
  const corrupt = Object.assign(new Blob([directory, record, locator, footer]), { name: 'corrupt.zip' });
  await assert.rejects(checkBrowserArchive(corrupt, true), /exact file sizes/);
});

test('source reconnection is offered for original-input read failures, never internal review files', () => {
  assert.equal(browserSourceNeedsReconnect({ error: "FileNotFoundError: No such file or directory: '/observations/job/observation-review.json'" }), false);
  assert.equal(browserSourceNeedsReconnect({ error: 'Could not load the science source bundle' }), false);
  assert.equal(browserSourceNeedsReconnect({ error: 'Browser storage quota exceeded' }), false);
  assert.equal(browserSourceNeedsReconnect({ sourceUnavailable: true, error: 'Original input unavailable' }), true);
  assert.equal(browserSourceNeedsReconnect({ error: 'The browser could not read the saved observation file (NotFoundError: object not found).' }), true);
  assert.equal(browserSourceNeedsReconnect({ error: 'The saved observation file is unavailable. Reconnect the original file below.' }), true);
  assert.equal(browserSourceNeedsReconnect({}), false);
});

test("cached older workers cannot turn their JSON export metadata into an invalid image upload", () => {
  for (const reply of [{ path: "/observations/reference.fits", hints: {} }, { image: undefined }, { image: new Uint8Array() }]) {
    assert.throws(() => browserReferenceImage(reply), /Reference image unavailable.*Reload/);
  }
  const image = new Uint8Array(2880);
  image.set(new TextEncoder().encode("SIMPLE  =                    T"));
  assert.equal(browserReferenceImage({ image, hints: {} }), image);
});

test("new reductions default to the browser and server execution requires an explicit choice", () => {
  assert.equal(DEFAULT_REDUCTION_EXECUTION, "browser");
  for (const query of ["", "?execution=browser", "?execution=unknown"]) assert.equal(requestedExecution(query), "browser");
  assert.equal(requestedExecution("?execution=server"), "server");
});

test("uploads use the selected device unless ZIP metadata exceeds the browser limit", async () => {
  const source = readFileSync(new URL("../src/components/transit-dashboard.tsx", import.meta.url), "utf8");
  const start = source.indexOf("  const uploadObservation = async (file: File)");
  const body = ts.transpileModule(source.slice(start, source.indexOf("\n  const prepareNew", start)), {}).outputText;
  for (const [preferred, size, check, expected] of [["browser", 256 * 1024**2, "fits", "browser"], ["browser", 300 * 1024**2, "fits", "browser"], ["browser", 100, "too-large", "server"], ["browser", 100, "server-only", "server"], ["server", 100, "fits", "server"]]) {
    const calls = [], stored = [], selected = [];
    const file = { name: "observation.zip", size };
    const context = { track: () => {}, followJob: () => {}, queueing: false, execution: preferred, user: { id: "owner" },
      setExecution: value => selected.push(value), setToast: () => {}, setUploadProgress: () => {},
      checkBrowserArchive: async () => check,
      stageBrowserUpload: async (_user, input) => { stored.push(input); return { id: "browser-job" }; },
      openSignIn: () => { throw Error("Unexpected sign-in"); }, isNewObservationPath: () => true,
      browser: { open: async () => {} }, router: { replace: path => calls.push({ navigation: path }) }, replaceInPlace: path => calls.push({ navigation: path }), observationPath: id => `/observations/${id}`,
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
    assert.deepEqual(selected, check === "fits" ? [] : ["server"]);
  }
});

test("browser transfer receipts bind original bytes to the owner and observation and expire", () => {
  const source = { owner: "owner", jobId: "job", checksum: "a".repeat(64), size: 300 * 1024**2, name: "observation.zip" };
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

test("a browser keeps a complete PHOENIX model spectrum and asks again for anything that can change", () => {
  const library = "https://ftp.gwdg.de/pub/misc/phoenix/SpecInt50FITS/PHOENIX-ACES-AGSS-COND-SPECINT-2011/";
  const spectrum = allowedBrowserCatalog(library + "Z-0.0/lte06000-4.00-0.0.PHOENIX-ACES-AGSS-COND-SPECINT-2011.fits", "GET");
  const kept = "private, max-age=31536000, immutable", day = "private, max-age=86400";
  assert.equal(browserCatalogCacheControl(spectrum, "334080"), kept);
  //unknown length or partial blocks are incomplete
  for (const length of [null, "", "0", "334081", "1272", "-2880", "2880.5", "abc"]) assert.equal(browserCatalogCacheControl(spectrum, length), day, String(length));
  for (const address of [library, library + "Z-0.0/", "https://exoplanetarchive.ipac.caltech.edu/TAP/sync?query=select+pl_name+from+ps",
    "https://apps.aavso.org/vsp/api/chart/?ra=12&dec=3", "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de430.bsp",
    "https://hpiers.obspm.fr/iers/eop/eopc04/lte06000.fits"]) {
    assert.equal(browserCatalogCacheControl(allowedBrowserCatalog(address, "GET"), "334080"), day, address);
  }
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

const gaiaMirrors = ["https://gea.esac.esa.int/tap-server/tap/sync", "https://gaia.ari.uni-heidelberg.de/tap/sync"];
const gaiaColumns = "source_id,ra,dec,phot_g_mean_mag,bp_rp,ruwe,phot_g_mean_flux_over_error,phot_variable_flag,pmra,pmdec,ref_epoch";
const gaiaStar = "2801541166419139840,0.01,20.5,12.3,,,65,NOT_AVAILABLE,-3.5,1.25,2016.0";
const gaiaCSV = gaiaColumns + "\n" + gaiaStar + "\n";
function gaiaBody(radius = .1, depth = 17, ra = 359.99) {
  const query = `SELECT TOP 2000 source_id,ra,dec,phot_g_mean_mag,bp_rp,ruwe,
        phot_g_mean_flux_over_error,phot_variable_flag,pmra,pmdec,ref_epoch
        FROM gaiadr3.gaia_source WHERE CONTAINS(POINT('ICRS',ra,dec),
        CIRCLE('ICRS',${ra.toFixed(8)},20.50000000,${radius.toFixed(8)}))=1
        AND phot_g_mean_mag<${depth} ORDER BY phot_g_mean_mag ASC`;
  return new URLSearchParams({ REQUEST: "doQuery", LANG: "ADQL", FORMAT: "csv", MAXREC: "2000", QUERY: query }).toString();
}

function catalogRelay(reply = () => new Response(gaiaCSV)) {
  const calls = [], deadlines = [];
  let now = 100, user = "one", sameOrigin = true;
  const mocks = {
    "next/server": { NextResponse: Response },
    "@/lib/session": {
      requireUser: async () => { if (!user) throw new Response("", { status: 401 }); return { id: user }; },
      assertSameOrigin: () => { if (!sameOrigin) throw new Response("", { status: 403 }); },
    },
    "@/lib/browser-catalog": { allowedBrowserCatalog, browserCatalogCacheControl, downloadPhoenixBatch, validBrowserCatalogQuery, validPhoenixBatch },
  };
  function load(name) {
    const exports = {};
    vm.runInNewContext(ts.transpileModule(readFileSync(new URL(name, import.meta.url), "utf8"),
      { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText, {
      exports, require: key => mocks[key], Buffer, URL, URLSearchParams, ReadableStream, Response, TextDecoder, Date: { now: () => now },
      AbortSignal: { timeout: ms => { deadlines.push(ms); return AbortSignal.timeout(ms); } },
      fetch: async (url, options) => { calls.push({ url: String(url), options }); return reply(new URL(url), options); },
    });
    return exports;
  }
  mocks["@/lib/browser-gaia"] = load("../src/lib/browser-gaia.ts");
  const route = load("../src/app/api/browser/catalog/route.ts");
  return { calls, deadlines, advance: ms => { now += ms; }, account: (id, origin = true) => { user = id; sameOrigin = origin; },
    get: urls => route.GET(new Request("https://example.test/api/browser/catalog?" +
      new URLSearchParams(urls.map((url, i) => [i ? "phoenix" : "url", url])))),
    post: (body = gaiaBody(), address = gaiaMirrors[0], warm = false) => route.POST(new Request("https://example.test/api/browser/catalog?url=" + encodeURIComponent(address) + (warm ? "&warm=1" : ""),
      { method: "POST", body, headers: { "Content-Type": "application/x-www-form-urlencoded" } })) };
}

test("the catalogue relay never presents a partial ephemeris kernel as a complete private download", async () => {
  const url = "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de430.bsp";
  const replies = [{ status: 206 }, { headers: { "content-range": "bytes 0-25/412" } }, {}];
  const relay = catalogRelay(() => new Response("kernel", replies.shift()));
  assert.equal((await relay.get([url])).status, 502);
  assert.equal((await relay.get([url])).status, 502);
  const complete = await relay.get([url]);
  assert.equal(complete.headers.get("cache-control"), "private, max-age=86400");
  assert.equal(await complete.text(), "kernel");
});

test("PHOENIX groups charge each file against account quotas and keep the listings in order", async () => {
  const root = "https://ftp.gwdg.de/pub/misc/phoenix/SpecInt50FITS/PHOENIX-ACES-AGSS-COND-SPECINT-2011/";
  const urls = ["Z-1.0/", "Z+0.5/", "Z-0.0/"].map(path => root + path);
  const listing = url => '<html>Index of ' + new URL(url).pathname + '<a href="lte06000.fits">file</a></html>';
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const relay = catalogRelay(async url => { await gate; return new Response(listing(url)); });
  relay.account(null);
  assert.equal((await relay.get(urls)).status, 401);
  relay.account("first");
  for (const group of [[urls[0], gaiaMirrors[0]], [urls[0], "http://localhost/"], [urls[0], urls[0]], [...urls, root + "Z-3.0/"]])
    assert.equal((await relay.get(group)).status, 400);
  assert.equal(relay.calls.length, 0);
  const busy = Promise.all(Array.from({ length: 4 }, () => relay.get(urls)));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal((await relay.get(urls)).status, 429);
  assert.equal(relay.calls.length, 12);
  release();
  for (const response of await busy) {
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("cache-control"), "private, max-age=86400");
    assert.equal(response.headers.get("x-phoenix-files"), "3");
    const bytes = Buffer.from(await response.arrayBuffer());
    let offset = 0;
    for (const url of urls) {
      const length = bytes.readUInt32BE(offset);
      assert.equal(bytes.toString("utf8", offset + 4, offset + 4 + length), listing(url));
      offset += 4 + length;
    }
    assert.equal(offset, bytes.length);
  }
  for (let i = 4; i < 160; i++) assert.equal((await relay.get(urls)).status, 200);
  assert.equal((await relay.get(urls)).status, 429);
  assert.equal(relay.calls.length, 480);
  relay.account("second");
  assert.equal((await relay.get(urls)).status, 200);
  relay.account("first");
  relay.advance(60001);
  assert.equal((await relay.get(urls)).status, 200);
  const mismatched = catalogRelay(() => new Response(listing(urls[0])));
  assert.equal((await mismatched.get(urls)).status, 502);
});

test("warming a solved Gaia field returns no extra bytes and shares only exact validated cones", async () => {
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const relay = catalogRelay(async () => { await gate; return new Response(gaiaCSV); });
  const warm = (body = gaiaBody()) => relay.post(body, gaiaMirrors[0], true);
  relay.account(null);
  assert.equal((await warm()).status, 401);
  relay.account("one", false);
  assert.equal((await warm()).status, 403);
  relay.account("one");
  assert.equal((await warm(gaiaBody().replace("gaiadr3", "other"))).status, 400);
  assert.equal(relay.calls.length, 0);
  const early = warm();
  const reading = relay.post();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(relay.calls.length, 1);
  release();
  const stored = await early;
  assert.equal(stored.status, 204);
  assert.equal(await stored.text(), "");
  assert.equal(stored.headers.get("cache-control"), "private, no-store");
  assert.equal(await (await reading).text(), gaiaCSV);
  assert.equal(await (await relay.post()).text(), gaiaCSV);
  assert.equal(relay.calls.length, 1);
  await relay.post(gaiaBody(.2));
  assert.equal(relay.calls.length, 2);
});

test("concurrent public Gaia cones share bytes after account and origin checks, including across RA zero", async () => {
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const relay = catalogRelay(async () => { await gate; return new Response(gaiaCSV); });
  const pending = Promise.all(Array.from({ length: 12 }, () => relay.post()));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal((await relay.post()).status, 429);
  assert.equal(relay.calls.length, 1);
  release();
  for (const response of await pending) {
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("cache-control"), "private, no-store");
    assert.equal(await response.text(), gaiaCSV);
  }
  relay.account(null);
  assert.equal((await relay.post()).status, 401);
  relay.account("two", false);
  assert.equal((await relay.post()).status, 403);
  relay.account("two");
  assert.equal(await (await relay.post(gaiaBody(), gaiaMirrors[1])).text(), gaiaCSV);
  assert.deepEqual(relay.deadlines, [15_000]);
  assert.equal(relay.calls[0].options.body, gaiaBody());
  assert.equal(relay.calls[0].options.redirect, "error");
  assert.equal(relay.calls[0].options.cache, "no-store");
});

test("IRSA accepts only exact worker DR3 cones and shares validated fields across mirrors", async () => {
  const irsa = "https://irsa.ipac.caltech.edu/TAP/sync";
  const body = gaiaBody().replace("gaiadr3.gaia_source", "gaia_dr3_source");
  const relay = catalogRelay();
  for (const invalid of [gaiaBody(), body.replace("gaia_dr3_source", "other"), body.replace("359.99000000", "360.00000000")])
    assert.equal((await relay.post(invalid, irsa)).status, 400);
  assert.equal((await relay.post(body, irsa + "?extra=1")).status, 400);
  assert.equal((await relay.get([irsa])).status, 400);
  assert.equal(relay.calls.length, 0);
  assert.equal(await (await relay.post(body, irsa)).text(), gaiaCSV);
  assert.equal(await (await relay.post()).text(), gaiaCSV);
  assert.equal(relay.calls.length, 1);
  assert.equal(relay.calls[0].url, irsa);
  assert.equal(relay.calls[0].options.body, body);
  assert.deepEqual(relay.deadlines, [20_000]);
  const bad = catalogRelay(url => new Response(url.href === irsa ? gaiaCSV.replace("0.01", "180") : gaiaCSV));
  assert.equal((await bad.post(body, irsa)).status, 502);
  assert.equal(await (await bad.post()).text(), gaiaCSV);
  assert.equal(bad.calls.length, 2);
});

test("the Gaia relay never serves or stores partial, empty, unrelated, malformed or failed fields", async () => {
  let current;
  const relay = catalogRelay(() => current());
  for (const failure of [
    () => { throw Error("offline"); },
    () => new Response(gaiaCSV, { status: 206 }),
    () => new Response(gaiaCSV, { headers: { "Content-Range": "bytes 0-127/256" } }),
    () => new Response(gaiaCSV, { headers: { "Content-Length": String(gaiaCSV.length + 1) } }),
    () => new Response(gaiaCSV, { headers: { "Content-Length": "5", "Content-Encoding": "identity" } }),
    () => new Response(gaiaCSV, { headers: { "Content-Type": "text/html" } }),
    () => new Response(gaiaCSV, { headers: { "Content-Length": "5000001" } }),
    () => new Response(new Uint8Array(5_000_001)),
    ...["", "<html>Maintenance</html>", gaiaColumns + "\n", gaiaCSV.slice(0, -1), gaiaCSV + "truncated\n",
      gaiaCSV.replace("pmra", "pmdec"), gaiaCSV.replace("0.01", "NaN"), gaiaCSV.replace("0.01", "170"),
      gaiaCSV.replace("12.3", "Infinity"), gaiaCSV.replace("2801541166419139840", "bad"), gaiaCSV + gaiaStar + "\n",
      gaiaColumns + "\n" + (gaiaStar + "\n").repeat(2001)].map(data => () => new Response(data)),
  ]) {
    current = failure;
    const before = relay.calls.length;
    const both = await Promise.all([relay.post(), relay.post()]);
    assert.deepEqual(both.map(result => result.status), [502, 502]);
    assert.equal(relay.calls.length, before + 1);
  }
  current = () => new Response(gaiaCSV);
  assert.equal(await (await relay.post(gaiaBody(), gaiaMirrors[1])).text(), gaiaCSV);
  assert.equal(relay.calls.at(-1).url, gaiaMirrors[1]);
  assert.equal(await (await relay.post()).text(), gaiaCSV);
  assert.equal(relay.calls.at(-1).url, gaiaMirrors[1]);
});

test("only identical worker cones share recent DR3 data and the cache is bounded", async () => {
  const relay = catalogRelay();
  for (const body of [gaiaBody(), gaiaBody(.2), gaiaBody(.2, 21), gaiaBody(.2, 21, .01), gaiaBody()])
    assert.equal(await (await relay.post(body)).text(), gaiaCSV);
  assert.equal(relay.calls.length, 4);
  relay.advance(600_000);
  await relay.post();
  assert.equal(relay.calls.length, 5);
  for (let i = 0; i < 24; i++) await relay.post(gaiaBody(.3 + i * .01));
  await relay.post();
  assert.equal(relay.calls.length, 30);
  for (let i = 0; i < 2; i++) {
    await (await relay.post(gaiaBody().replace("gaiadr3", "gaiadr2"))).text();
    await (await relay.post(gaiaBody(), gaiaMirrors[0] + "?other=1")).text();
  }
  assert.deepEqual(relay.deadlines.slice(30), [60_000, 60_000, 60_000, 60_000]);
});

test('a pinned science manifest stays available after its deployment files are retired', async () => {
  const records = new Map(), requests = [];
  let retired = false;
  const scope = { Response, TextDecoder, Uint8Array, URL, AbortController, AbortSignal, setTimeout, clearTimeout,
    browserRuntimeManifestURL: '/browser/runtime-0123456789abcdef.json',
    fetch: async url => { requests.push(url); return retired ? new Response('', { status: 404 })
      : Response.json({ indexURL: '/api/browser/runtime/0.26.4/' }); },
    caches: { open: async () => ({ match: async url => records.has(url) ? new Response(records.get(url)) : undefined,
      put: async (url, response) => records.set(url, await response.arrayBuffer()) }) },
    postMessage() {}, importScripts() { throw Error('Stop before loading the interpreter'); },
  };
  const source = readFileSync(new URL('../services/browser_runner/worker.js', import.meta.url), 'utf8');
  vm.runInNewContext(source + '\nglobalThis.testInitialize=initialize;', scope);
  await assert.rejects(scope.testInitialize('https://example.test'), /Stop before loading the interpreter/);
  retired = true;
  await assert.rejects(scope.testInitialize('https://example.test'), /Stop before loading the interpreter/);
  assert.equal(requests.length, 1, 'Restoring an open observation must reuse its pinned manifest');
  scope.browserRuntimeManifestURL = '/browser/runtime-fedcba9876543210.json';
  await assert.rejects(scope.testInitialize('https://example.test'), /Scientific files unavailable\. Reload this page\./);
  assert.equal(requests.length, 2, 'Missing retired assets need a reload, not repeated download attempts');
});

function browserAdapter({ storage, disk, compute, diagnosticsStatus = { state: "idle" }, timers = { setTimeout, clearTimeout }, channel, holdSnapshot = false, failFirstMount = false, rejectReplacement = false, holdSolveStatus = false, holdLocalSolve = false, holdMount = false, holdPreparation = false, requireReview = false, networkOverride, targetCheckResult = { state: 'clear' }, workspaceState = { version: 1, excluded_frames: ["excluded.fits"], solutions: [{ wcs_header: "solved WCS" }] } } = {}) {
  const exports = {}, workers = [], commands = [], networkCalls = [];
  let releaseSolve, solveStarted = false;
  const solveGate = new Promise(resolve => { releaseSolve = resolve; });
  class Worker {
    constructor() { workers.push(this); }
    terminate() { this.terminated = true; }
    postMessage(request) {
      commands.push({ worker: workers.indexOf(this), ...request });
      if (requireReview && request.command === 'workspace-import' && !this.inspected) {
        queueMicrotask(() => this.onmessage({ data: { id: request.id, error: 'FileNotFoundError: observation-review.json' } }));
        return;
      }
      if (['diagnostics', 'suggestions', 'reduce', 'solve-copy-match'].includes(request.command) || holdLocalSolve && request.command === 'solve-local' || holdMount && request.command === 'mount') { this.pending = request; return; }
      if (request.command === 'mount' && (failFirstMount && workers.indexOf(this) === 0 || rejectReplacement && request.expectedSha256)) {
        const fatal = failFirstMount && workers.indexOf(this) === 0;
        queueMicrotask(() => this.onmessage({ data: { id: request.id, error: fatal ? 'Science bundle not found' : 'This file does not match the original observation', fatal } }));
        return;
      }
      let result = {};
      if (request.command === 'preparation-plan') result = {token:'token',revision:'rev',identity:'identity',review:{frames:[0,1,2].map(i=>({path:`${i}.fits`}))},remaining:[0,1,2],calibrations:[],status:{state:'preparing',completed:0,total:3,frames:{}}};
      if (request.command === 'preparation-local') {
        result = {state:request.index===2?'succeeded':'preparing',completed:request.index+1,total:3,frames:{}};
        if (holdPreparation) { this.preparationPending = {request,result}; return; }
      }
      if (request.command === "diagnostics-status") result = diagnosticsStatus;
      if (request.command === 'inspect') { this.inspected = true; result = { metadata: { target: 'Target', telescope: 'Camera', observed_at: '2026-10-21', frame_count: 45 }, sourceSha256: 'a'.repeat(64), pixelScale: 1.1 }; }
      if (request.command === 'workspace-export') result = workspaceState;
      if (request.command === 'source-checksum') result = 'a'.repeat(64);
      if (request.command === 'bundle') result = new Uint8Array([1, 2, 3]);
      if (request.command === 'image-scale') result = 1.1;
      if (request.command === 'target-check') result = targetCheckResult;
      if (request.command === 'snapshot') {
        if (holdSnapshot && workers.indexOf(this) === 0) { this.snapshotPending = request; return; }
        result = new Uint8Array([1, 2, 3]);
      }
      if (request.command === 'solve-export') {
        const image = new Uint8Array(2880); image.set(new TextEncoder().encode('SIMPLE  =                    T'));
        result = { image, hints: {} };
      }
      queueMicrotask(() => this.onmessage({ data: { id: request.id, result } }));
    }
  }
  const network = async (url, init) => {
    networkCalls.push({ url, init });
    const overridden = await networkOverride?.(url, init); if (overridden) return overridden;
    if (url.includes('/solve?') && (init.method === 'POST' || holdSolveStatus && init.method === 'GET')) {
      solveStarted = true; await solveGate; return Response.json({ state: init.method === 'POST' ? 'queued' : 'idle' });
    }
    return Response.json({});
  };
  const source = ts.transpileModule(readFileSync(new URL('../services/browser_runner/client.ts', import.meta.url), 'utf8'),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  const preparation = {};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../services/browser_runner/frame-preparation.ts', import.meta.url), 'utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,
    {exports:preparation,Worker,Blob,navigator:{hardwareConcurrency:8},location:{origin:'https://example.test'},...timers});
  vm.runInNewContext(source + '\nexports.currentRecord = currentRecord; exports.encodedRecord = encodedRecord; exports.observationStore = observationStore; exports.restoredBrowserJob = restoredBrowserJob; exports.useSavedRecords = records => { stored = async (_mode, operation, name = "observations") => name === "observations" && records ? operation({get: id => records.find(row => row.id === id), index: () => ({getAll: () => records})}) : undefined; };', { exports, require: name => ({
    '@/lib/jobs': { serializeQuality },
    './frame-preparation': preparation,
    '@/lib/background-timer': { backgroundTimeout(callback, delay) {
      const timer = timers.setTimeout(callback, delay);
      timer?.unref?.();
      return () => timers.clearTimeout(timer);
    } },
    '@/lib/local-compute-budget': {claimBackgroundComputation: async () => () => {}, watchForegroundComputation: () => () => {}, coresPerObservation: () => 8, ...compute},
    '@/lib/api-response': { apiErrorMessage: error => String(error.message), readApiResponse: async response => {
      const data = await response.json(); if (!response.ok) throw new ApiResponseError(response.status,data.error); return data;
    }, ApiResponseError, scienceRuntimeNeedsReload }, '@/lib/browser-reference-image': { browserReferenceImage }, '@/lib/observation-review-draft': { seedReviewSession() {} },
    '@/lib/client-log': { reportClientProblem(problem) { (globalThis.clientProblems ??= []).push(problem); }, watchUncaughtProblems() {}, reloadForUpdateOnce() { globalThis.pageReloads = (globalThis.pageReloads ?? 0) + 1; return true; } },
    '@/lib/draft-storage': { setStoredItem: (key, value) => (storage ?? { setItem() {} }).setItem(key, value) },
    '@/lib/browser-archive-limit': { checkBrowserArchive: async () => 'fits', browserArchiveSize: async file => file.size },
    '@/lib/archive-providers': archiveProviders,
    '@/lib/browser-disk-storage': { browserDiskAvailable: () => false, LocalSourceUnavailable, readLocalSource: async source => source.file, ...disk },
  })[name], fetch: network, Worker, Response, URL, Request, URLSearchParams, location: { origin: 'https://example.test' },
    BroadcastChannel: channel, ...timers, Uint8Array, ArrayBuffer, Blob, File, AbortController, AbortSignal, crypto: globalThis.crypto, structuredClone, queueMicrotask,
    navigator: { hardwareConcurrency:8, deviceMemory:8 }, indexedDB: {}, __BROWSER_WORKER_URL__: '/browser/worker-0000000000000000.js', localStorage: storage ?? { getItem: () => 'device', setItem() {} } });
  const workspace = new exports.BrowserWorkspace({ id: 'owner', observerCode: 'TEST' });
  const file = new File(['original input'], 'observation.zip');
  const job = { id: 'job', state: 'ready', registered: true, sourceName: file.name, sourceSize: file.size, checksumSha256: 'a'.repeat(64), sequence: 0, attempt: 'attempt' };
  workspace.jobs.set(job.id, job); workspace.files.set(job.id, file);
  const originalSave = workspace.save.bind(workspace);
  workspace.save = async () => {}; //persistence tested with real indexeddb elsewhere
  return { workspace, workers, commands, networkCalls, job, file, releaseSolve, originalSave, persistence: exports, useSavedRecords: exports.useSavedRecords, requestBrowserStop: exports.requestBrowserStop, restoredBrowserJob: exports.restoredBrowserJob,
    waitForSolve: async () => { for (let i = 0; i < 30 && !solveStarted; i++) await new Promise(resolve => setImmediate(resolve)); assert.ok(solveStarted); } };
}

test('plot retries read the exact saved browser artifact without server fallback or reinspection', async () => {
  const h = browserAdapter();
  const path = 'output/FinalLightCurve_HAT-P-32 b.png', bytes = new Uint8Array([137, 80, 78, 71]);
  h.job.state = 'succeeded'; h.job.artifacts = [{ kind: 'plot', path }];
  const rpc = h.workspace.rpc.bind(h.workspace), reads = [];
  h.workspace.rpc = (command, job, body) => {
    if (command !== 'file') return rpc(command, job, body);
    reads.push(body.path); return Promise.resolve(bytes);
  };
  const url = '/api/jobs/job/artifacts/' + path.split('/').map(encodeURIComponent).join('/') + '?v=saved';
  const response = await h.workspace.fetch(url, { cache: 'no-store' });
  assert.equal(response.status, 200); assert.equal(response.headers.get('Content-Type'), 'image/png');
  assert.equal(response.headers.get('Cache-Control'), 'private, no-store');
  assert.deepEqual(new Uint8Array(await response.arrayBuffer()), bytes);
  assert.deepEqual(reads, [path]);
  assert.deepEqual(h.commands.map(c => c.command), ['mount']);
  assert.equal(h.networkCalls.length, 0);
  for (const missing of ['output/private.png', 'output%2F..%2Fsource.zip']) {
    assert.equal((await h.workspace.fetch('/api/jobs/job/artifacts/' + missing)).status, 404);
  }
  assert.equal(reads.length, 1); assert.equal(h.networkCalls.length, 0);
  h.workspace.dispose();
});

test('aborting a local plot request does not cancel the workspace or read another file', async () => {
  const h = browserAdapter(); h.job.state = 'succeeded'; h.job.artifacts = [{ path: 'output/plot.png' }];
  let controller = new AbortController(); controller.abort();
  assert.equal((await h.workspace.fetch('/api/jobs/job/artifacts/output/plot.png', { signal: controller.signal })).status, 422);
  assert.equal(h.commands.length, 0); assert.equal(h.networkCalls.length, 0);
  let release;
  h.workspace.mount = () => new Promise(resolve => { release = resolve; });
  const pending = h.workspace.fetch(new Request('https://example.test/api/jobs/job/artifacts/output/plot.png', {
    signal: (controller = new AbortController()).signal,
  }));
  controller.abort(); release();
  assert.equal((await pending).status, 422); assert.equal(h.commands.length, 0);
  assert.equal(h.job.state, 'succeeded'); h.workspace.dispose();
});

test('restoring a light curve publishes it before later saved outputs finish loading', async () => {
  const h = browserAdapter(); h.job.state = 'succeeded';
  h.job.artifacts = [{ kind: 'plot', path: 'output/plot.png' }, { kind: 'other', path: 'output/report.txt' }];
  let release;
  h.workspace.mount = async () => {};
  h.workspace.rpc = async (_command, _job, { path }) => path.endsWith('.png') ? new Uint8Array([1])
    : new Promise(resolve => { release = () => resolve(new Uint8Array([2])); });
  const updates = [];
  h.workspace.onChange = () => updates.push([...h.workspace.urls.keys()]);
  const loading = h.workspace.loadArtifacts(h.job);
  assert.equal(h.workspace.loadArtifacts(h.job), loading, 'Restoration is shared by concurrent viewers');
  await new Promise(setImmediate);
  assert.deepEqual(updates, [['job/output/plot.png']]);
  release(); await loading;
  assert.deepEqual(updates.at(-1), ['job/output/plot.png', 'job/output/report.txt']);
  assert.equal(h.networkCalls.length, 0); h.workspace.dispose();
});

test('a slow or failed preview cannot delay uploading a completed browser result', async () => {
  for (const fail of [false, true]) {
    const h = browserAdapter();
    let previewStarted = false, finishPreview;
    const preview = new Promise((resolve, reject) => { finishPreview = () => fail ? reject(Error('Preview unavailable')) : resolve(); });
    h.workspace.loadArtifacts = () => { previewStarted = true; return preview; };
    await h.workspace.run(h.job, { selection: {} });
    const worker = h.workers.at(-1);
    worker.onmessage({ data: { id: worker.pending.id, result: { metadata: {}, artifacts: [{ kind: 'plot', path: 'output/plot.png' }], quality: null } } });
    for (let i = 0; i < 30 && !previewStarted; i++) await new Promise(setImmediate);
    assert.equal(previewStarted, true); assert.equal(h.job.synced, true);
    assert.equal(h.networkCalls.filter(call => call.url.endsWith('/results')).length, 1);
    finishPreview(); await new Promise(setImmediate);
    assert.equal(h.job.state, 'succeeded'); assert.equal(h.job.syncError, '');
    assert.equal(h.commands.filter(c => c.command === 'reduce').length, 1);
    h.workspace.dispose();
  }
});

test('an observation the account handed back while its files are here is taken back and the refused request sent again', async () => {
  let assigned = false; const calls = [];
  const h = browserAdapter({ networkOverride: async (url, init) => {
    const path = url.replace('/api/browser/', '');
    if (path === 'jobs' && init.method === 'POST') {
      const body = JSON.parse(init.body); calls.push(['register', body.adoptReceipt, body.attempt]);
      if (body.adoptReceipt !== 'receipt') return Response.json({ error: 'The observation changed or its browser transfer expired. Open it again from Observations.' }, { status: 409 });
      assigned = true; return Response.json({ job: {}, attempt: body.attempt }, { status: 202 });
    }
    if (path.endsWith('/status')) { calls.push(['status', assigned]); return assigned ? Response.json({ accepted: true }) : Response.json({ error: 'Local observation not found.' }, { status: 404 }); }
    return undefined;
  } });
  h.job.adoptReceipt = 'receipt';
  await h.workspace.syncStatus(h.job);
  assert.deepEqual(calls, [['status', false], ['register', 'receipt', 'attempt'], ['status', true]]);
  assert.deepEqual([h.job.registered, h.job.syncError], [true, '']);
  //still this browser's so request goes once
  calls.length = 0;
  await h.workspace.syncStatus(h.job);
  assert.deepEqual(calls, [['status', true]]);
  //expired receipt or new refusal keeps refusal
  assigned = false; calls.length = 0; h.job.adoptReceipt = 'expired';
  await h.workspace.syncStatus(h.job);
  assert.deepEqual(calls.map(call => call[0]), ['status', 'register']);
  assert.equal(h.job.syncError, 'Local observation not found.');
  for (const change of [{ adoptReceipt: undefined }, { adoptReceipt: 'receipt', serverMode: true }]) {
    Object.assign(h.job, { registered: true, serverMode: false }, change); calls.length = 0;
    const response = await h.workspace.owned(h.job, async () => Response.json({ error: 'Local observation not found.' }, { status: 404 }));
    assert.deepEqual([response.status, calls.length], [404, 0]);
  }
  Object.assign(h.job, { adoptReceipt: 'receipt', serverMode: false, registered: true });
  const other = await h.workspace.owned(h.job, async () => Response.json({ error: 'Browser observation not found.' }, { status: 404 }));
  assert.deepEqual([other.status, calls.length, h.job.registered], [404, 0, true]);
  h.workspace.dispose();
});

test('browser status recovery clears stale outage messages without hiding unsaved results', async () => {
  let offline = true;
  const h = browserAdapter({ networkOverride: async url => url.endsWith('/status') && offline
    ? Response.json({ error: 'Service unavailable.' }, { status: 503 }) : undefined });
  await h.workspace.syncStatus(h.job);
  assert.equal(h.job.syncError, 'Service unavailable.');
  offline = false;
  await h.workspace.syncStatus(h.job);
  assert.equal(h.job.syncError, '');
  h.job.state = 'succeeded'; h.job.syncError = 'Saving results needs retry.';
  await h.workspace.syncStatus(h.job);
  assert.equal(h.job.syncError, 'Saving results needs retry.');
  h.workspace.dispose();
});

test('automatic Local result sync and a Submit click share one bundle and upload, and a failed upload can retry', {timeout: 10_000}, async () => {
  let started, uploads = 0;
  const h = browserAdapter({networkOverride:async path => {
    if (!path.endsWith('/results')) return;
    uploads++;
    return new Promise(resolve => started.resolve(resolve));
  }});
  h.job.state = 'succeeded';
  for (const status of [503, 200]) {
    started = Promise.withResolvers();
    const first = h.workspace.syncResults(h.job);
    assert.equal(h.workspace.syncResults(h.job), first);
    const finish = await Promise.race([started.promise, first]);
    assert.equal(typeof finish, 'function', 'Sync ended before uploading');
    finish(Response.json(status === 200 ? {} : {error:'offline'}, {status})); await first;
    assert.equal(!!h.job.synced, status === 200);
  }
  await h.workspace.syncResults(h.job);
  assert.equal(uploads, 2);
  assert.equal(h.commands.filter(c => c.command === 'bundle').length, 2);
  h.workspace.dispose();
});

test('a reopened local fit immediately resumes its failed upload without a second reduction', { timeout: 10_000 }, async () => {
  let uploads = 0;
  const h = browserAdapter({ networkOverride: async url => {
    if (url.endsWith('/results')) return ++uploads === 1 ? Response.json({ error: 'offline' }, { status: 503 }) : Response.json({});
  } });
  Object.assign(h.job, { state: 'succeeded', progress: 100, synced: false });
  await h.workspace.syncResults(h.job);
  assert.equal(h.job.synced, false);
  h.workspace.startStaged(h.job);
  h.workspace.startStaged(h.job);
  for (let i = 0; i < 100 && !h.job.synced; i++) await new Promise(setImmediate);
  assert.equal(h.job.synced, true);
  assert.equal(h.job.syncError, '');
  assert.equal(uploads, 2);
  assert.equal(h.commands.some(call => ['inspect', 'reduce'].includes(call.command)), false);
  h.workspace.dispose();
});

test('a hidden page retries an interrupted upload even while its preview is unavailable', { timeout: 10_000 }, async () => {
  const timers = [];
  let uploads = 0;
  const h = browserAdapter({ timers: { setTimeout(callback, delay) { timers.push({ callback, delay }); }, clearTimeout() {} },
    networkOverride: async url => {
      if (url.endsWith('/results')) return ++uploads === 1 ? Response.json({ error: 'offline' }, { status: 503 }) : Response.json({});
    } });
  const preview = Promise.withResolvers();
  h.workspace.loadArtifacts = () => preview.promise;
  Object.assign(h.job, { state: 'succeeded', synced: false });
  h.workspace.startStaged(h.job);
  for (let i = 0; i < 100 && !timers.some(timer => timer.delay === 10_000); i++) await new Promise(setImmediate);
  assert.equal(uploads, 1);
  timers.find(timer => timer.delay === 10_000).callback();
  for (let i = 0; i < 100 && !h.job.synced; i++) await new Promise(setImmediate);
  assert.equal(h.job.synced, true);
  assert.equal(uploads, 2);
  preview.resolve();
  h.workspace.dispose();
});

test('a failed result save reports the save error while retaining completed local results', async () => {
  const h = browserAdapter({ networkOverride: async url => url.endsWith('/results')
    ? Response.json({ error: 'Result format unavailable.' }, { status: 422 }) : undefined });
  h.job.state = 'succeeded'; h.job.progress = 100; h.job.synced = false;
  await h.workspace.syncResults(h.job);
  assert.equal(h.job.state, 'succeeded'); assert.equal(h.job.synced, false);
  assert.equal(h.job.syncError, 'Result format unavailable.');
  const progress = h.networkCalls.filter(call => call.url.endsWith('/status')).at(-1);
  assert.ok(progress, 'Failed saves immediately update the account status');
  const body = JSON.parse(progress.init.body);
  assert.equal(body.state, 'succeeded'); assert.equal(body.syncError, 'Result format unavailable.');
  h.workspace.dispose();
});

test('a late successful status reply cannot erase a newer attempt failure', async () => {
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const h = browserAdapter({ networkOverride: async url => {
    if (url.endsWith('/status')) { await gate; return Response.json({}); }
  } });
  const syncing = h.workspace.syncStatus(h.job);
  await new Promise(setImmediate);
  h.job.attempt = 'new-attempt'; h.job.syncError = 'New attempt unavailable.';
  release(); await syncing;
  assert.equal(h.job.syncError, 'New attempt unavailable.');
  h.workspace.dispose();
});

test('completed browser fits expose SNR before account sync and recover metrics from older saved results', async () => {
  const h = browserAdapter();
  const quality = { radius_ratio: .12, radius_ratio_uncertainty: .02, residual_scatter_percent: 1.09,
    comparison_star: '#2', transit_depth_percent: 1.44, transit_depth_uncertainty_percent: .48 };
  let synced = false;
  h.workspace.syncResults = async job => { job.syncError = 'Account unavailable'; synced = true; };
  await h.workspace.run(h.job, { selection: {} });
  const worker = h.workers.at(-1);
  assert.equal(worker.pending.command, 'reduce');
  worker.onmessage({ data: { id: worker.pending.id, result: { metadata: {}, artifacts: [], quality } } });
  for (let i = 0; i < 30 && !synced; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(synced, true); assert.equal(h.job.state, 'succeeded');
  assert.equal(h.job.syncError, 'Account unavailable');
  assert.equal(fitSnr(h.job.quality), 6);
  assert.equal(h.job.quality.residualScatterPercent, 1.09);
  assert.equal(h.job.quality.comparisonStar, '#2');
  const legacy = { ...h.job, quality };
  const restored = h.restoredBrowserJob(legacy);
  assert.equal(fitSnr(restored.quality), 6);
  assert.equal(legacy.quality, quality, 'Reading old results must preserve the original saved record');
  assert.deepEqual(h.restoredBrowserJob(h.job).quality, h.job.quality, 'Current browser metrics stay unchanged on restore');
  assert.equal(h.restoredBrowserJob({ ...legacy, quality: null }).quality, null);
  assert.equal(h.restoredBrowserJob({ ...legacy, quality: { radius_ratio: .12, radius_ratio_uncertainty: 0, residual_scatter_percent: 0 } }).quality.residualScatterPercent, 0);
  assert.equal(fitSnr(h.restoredBrowserJob({ ...legacy, quality: { radius_ratio: .12, radius_ratio_uncertainty: 0 } }).quality), null);
  h.workspace.dispose();
});

test('fatal worker replies discard the interpreter, reject all pending work with the original cause, and ignore late messages', async () => {
  const h = browserAdapter(); await h.workspace.mount(h.job, false);
  const first = h.workspace.rpc('diagnostics', h.job), second = h.workspace.rpc('reduce', h.job);
  const old = h.workers[0], request = old.pending;
  old.onmessage({ data: { id: request.id, error: 'Original file read failed', fatal: true } });
  const failures = await Promise.allSettled([first, second]);
  assert.ok(failures.every(failure => failure.status === 'rejected' && failure.reason.message === 'Original file read failed'));
  assert.equal(old.terminated, true); assert.equal(h.workspace.worker, null); assert.equal(h.workspace.mounted, null);
  assert.match(h.job.logTail, /Original file read failed/);
  assert.equal(h.job.state, 'failed');
  await h.workspace.fetch('/api/jobs/job/retry', { method: 'POST' });
  for (let i = 0; i < 30 && h.job.state !== 'ready'; i++) await new Promise(resolve => setImmediate(resolve));
  old.onmessage({ data: { id: request.id, error: 'Late stale error', fatal: true } });
  assert.equal(h.workers[1].terminated, undefined); assert.equal(h.workspace.mounted, h.job.id);
  h.workspace.dispose();
});

test('an initialization failure is retried with a new worker instead of reusing its rejected boot promise', async () => {
  const h = browserAdapter({ failFirstMount: true });
  await assert.rejects(h.workspace.mount(h.job, false), /Science bundle not found/);
  assert.equal(h.workers[0].terminated, true);
  await h.workspace.fetch('/api/jobs/job/retry', { method: 'POST' });
  for (let i = 0; i < 30 && h.job.state !== 'ready'; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.workers.length, 2); assert.equal(h.workspace.mounted, h.job.id);
  h.workspace.dispose();
});

test('a worker file replaced by a site update asks for a reload and reports it; any other silent stop asks for a retry', async () => {
  for (const [status, expected] of [[404, /Scientific files unavailable\. Reload this page\.$/], [200, /could not start\. Retry to restore/]]) {
    globalThis.clientProblems = [];
    const h = browserAdapter({ networkOverride: (url, init) => init?.method === 'HEAD' ? new Response(null, { status }) : null });
    await h.workspace.mount(h.job, false); h.workspace.stopWorker();
    const pending = h.workspace.rpc('image-scale', h.job); const outcome = assert.rejects(pending, expected);
    const worker = h.workers.at(-1); worker.onmessage = () => {};
    worker.onerror({ message: '' });
    await outcome;
    assert.equal(h.job.state, 'failed'); assert.match(h.job.error, expected);
    assert.ok(globalThis.clientProblems.some(problem => problem.kind === 'worker-stopped' && problem.context.answered === false));
    h.workspace.dispose();
  }
});

test('an unreadable source during review exposes recovery and retains the last healthy checkpoint', async () => {
  const h = browserAdapter(); await h.workspace.mount(h.job, false);
  await h.workspace.fetch('/api/jobs/job/diagnostics', { method: 'POST', body: '{}' });
  const snapshot = h.workspace.snapshots.get(h.job.id), worker = h.workers[0];
  worker.onmessage({ data: { id: worker.pending.id, error: 'NotFoundError: The object can not be found here.', sourceUnavailable: true, fatal: false } });
  for (let i = 0; i < 30 && h.workspace.active; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.job.state, 'failed'); assert.match(h.job.error, /object can not be found/);
  assert.equal(h.job.message, 'Browser science stopped');
  assert.equal(worker.terminated, true); assert.equal(h.workspace.snapshots.get(h.job.id), snapshot);
  await h.workspace.fetch('/api/jobs/job/retry', { method: 'POST' });
  for (let i = 0; i < 30 && h.job.state !== 'ready'; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.job.state, 'ready'); assert.equal(h.workers.length, 2);
  h.workspace.dispose();
});

test('Restore starts a fresh interpreter using the same source, checkpoint and attempt and preserves review on inspection', async () => {
  const h = browserAdapter(); await h.workspace.mount(h.job, false);
  h.job.state = 'failed'; h.job.error = 'The object can not be found here.';
  const snapshot = new Blob(['saved exclusions and WCS']); h.workspace.snapshots.set(h.job.id, snapshot);
  h.workspace.cache.set('job/review:{}', { stale: true });
  assert.equal((await h.workspace.fetch('/api/jobs/job/retry', { method: 'POST' })).status, 200);
  for (let i = 0; i < 30 && h.job.state !== 'ready'; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.job.state, 'ready'); assert.equal(h.job.attempt, 'attempt'); assert.equal(h.job.checksumSha256, 'a'.repeat(64));
  assert.equal(h.workers[0].terminated, true);
  const restored = h.commands.find(command => command.worker === 1 && command.command === 'mount');
  assert.equal(restored.file, h.file); assert.equal(restored.snapshot, snapshot);
  assert.ok(h.commands.some(command => command.worker === 1 && command.command === 'inspect' && command.restore === true));
  assert.equal(h.workspace.cache.has('job/review:{}'), false);
  h.workspace.dispose();
});

test('Restore and source reconnection cannot interrupt another active browser calculation', async () => {
  const h = browserAdapter(); h.workspace.active = 'another-job'; h.job.state = 'failed';
  const response = await h.workspace.fetch('/api/jobs/job/retry', { method: 'POST' });
  //busy not refused so auto retries later
  assert.equal(response.status, 409); assert.match((await response.json()).error, /calculation to finish/);
  await assert.rejects(h.workspace.reconnectSource(h.job, h.file), /calculation to finish/);
  assert.equal(h.workers.length, 0); assert.equal(h.workspace.active, 'another-job');
  h.workspace.dispose();
});

test('a late plate-status or preview request cannot reopen a stopped worker and block source reconnection', async () => {
  const h = browserAdapter({ holdSolveStatus: true });
  const status = h.workspace.fetch('/api/jobs/job/selection/solve?reference_file=frame.fits&revision=rev');
  await h.waitForSolve();
  await h.workspace.fetch('/api/jobs/job/cancel', { method: 'POST' });
  h.releaseSolve();
  assert.equal((await status).status, 422);
  assert.equal((await h.workspace.fetch('/api/jobs/job/review')).status, 422);
  assert.equal(h.workers.length, 0); assert.equal(h.workspace.active, null); assert.equal(h.workspace.mounting, null);
  h.workspace.dispose();
});

test('reconnecting rejects a different source before replacing saved bytes or its review checkpoint', async () => {
  const h = browserAdapter({ rejectReplacement: true }); h.job.state = 'failed';
  const snapshot = new Blob(['saved exclusions and WCS']); h.workspace.snapshots.set(h.job.id, snapshot);
  await assert.rejects(h.workspace.reconnectSource(h.job, new File(['short'], 'observation.zip')), /same size/);
  assert.equal(h.workers.length, 0);
  await assert.rejects(h.workspace.reconnectSource(h.job, new File(['different data'], 'observation.zip')), /does not match/);
  assert.equal(h.workspace.files.get(h.job.id), h.file); assert.equal(h.workspace.snapshots.get(h.job.id), snapshot);
  assert.equal(h.job.state, 'failed'); assert.equal(h.job.attempt, 'attempt'); assert.equal(h.workspace.active, null);
  assert.equal(h.workers[0].terminated, true);
  h.workspace.dispose();
});

test('speculative playback, reference pixels and automatic calibration never cancel Local comparison checks', async () => {
  const h = browserAdapter();
  const options = {method:'POST', body:JSON.stringify({reference_file:'a.fits', revision:'rev', target:[2,2], comparisons:[[4,4]]})};
  await h.workspace.fetch('/api/jobs/job/diagnostics', options);
  const worker = h.workers[0], pending = worker.pending;
  assert.equal(pending.command, 'diagnostics');
  for (const url of ['frames/1?resolution=preview','frames/0?resolution=full','selection/calibrate']) {
    assert.ok((await h.workspace.fetch('/api/jobs/job/' + url, {...(url.includes('calibrate') && options),priority:'low'})).ok);
    assert.equal(worker.terminated, undefined);
    assert.equal(h.workspace.active,'job');
  }
  worker.onmessage({data:{id:pending.id, result:{state:'succeeded'}}});
  await new Promise(setImmediate);
  assert.equal((await (await h.workspace.fetch('/api/jobs/job/diagnostics?status=true',options)).json()).state,'succeeded');
  h.workspace.dispose();
});

test('plate solving interrupts optional browser checks, restores the checkpoint and ignores late replies and stale Stop clicks', async () => {
  for (const action of ['diagnostics', 'selection/suggestions']) {
    const h = browserAdapter();
    const request = { reference_file: 'frame.fits', revision: 'rev', target: [2, 2], comparisons: [[4, 4]] };
    const options = { method: 'POST', body: JSON.stringify(request) };
    assert.equal((await (await h.workspace.fetch('/api/jobs/job/' + action, options)).json()).state, 'queued');
    assert.equal(h.commands.at(-1).command, action === 'diagnostics' ? 'diagnostics' : 'suggestions');
    const originalWorker = h.workers[0], pending = originalWorker.pending;
    const solve = h.workspace.fetch('/api/jobs/job/selection/solve', { method: 'POST',
      body: JSON.stringify({ reference_file: 'frame.fits', revision: 'rev', planet_name: 'WASP-12 b' }) });
    await h.waitForSolve();
    assert.equal(originalWorker.terminated, true);
    const restored = h.commands.find(command => command.worker === 1 && command.command === 'mount');
    assert.equal(restored.file, h.file);
    assert.deepEqual([...new Uint8Array(await restored.snapshot.arrayBuffer())], [1, 2, 3]);
    assert.ok(h.commands.some(command => command.worker === 1 && command.command === 'inspect' && command.restore === true));
    originalWorker.onmessage({ data: { id: pending.id, result: { state: 'succeeded', stars: ['stale'] } } });
    await h.workspace.fetch('/api/jobs/job/' + action + '?stop=true', options);
    assert.equal(h.workers[1].terminated, undefined, 'A stale comparison Stop must not terminate a plate solve');
    assert.equal(h.workspace.active, 'job');
    const status = await (await h.workspace.fetch('/api/jobs/job/' + action + '?status=true', options)).json();
    assert.equal(status.state, 'cancelled');
    assert.equal(status.stars.length, 0);
    h.releaseSolve();
    assert.equal((await solve).status, 200);
    assert.equal(h.workspace.active, null);
    assert.equal(h.job.state, 'ready');
    assert.equal(h.networkCalls.some(call => call.url === '/api/jobs'), false);
    h.workspace.dispose();
  }
});

test('local quick-look snapshots wake the correct workspace even when an update beats subscription', async () => {
  const h = browserAdapter(), other = browserAdapter();
  await h.workspace.run(h.job, {selection:{}});
  await other.workspace.run(other.job, {selection:{}});
  const path = '/api/jobs/job/quick-look';
  const next = await h.workspace.fetch(path);
  const gone = new AbortController(), alive = new AbortController();
  let reads = 0;
  next.whenUpdated(gone.signal, () => assert.fail('detached reader'));
  gone.abort();
  next.whenUpdated(alive.signal, () => reads++);
  const preview = frames => ({event:'progress', quickLook:{frames}});
  other.workers[0].onmessage({data:preview(9)});
  await new Promise(setImmediate);
  assert.equal(reads,0);
  h.workers[0].onmessage({data:preview(1)});
  h.workers[0].onmessage({data:preview(2)});
  await new Promise(setImmediate);
  assert.equal(reads,1,'the next read sees both updates');
  next.whenUpdated(alive.signal, () => reads++);
  await new Promise(setImmediate);
  assert.equal(reads,2,'a late subscriber reads the current value immediately');
  assert.deepEqual(await (await h.workspace.fetch(path)).json(),{preview:{frames:2}});
  h.workspace.dispose(); other.workspace.dispose();
});

test('waiting model and target requests resume immediately on worker release and cancelled waits stay cancelled', async () => {
  const h=browserAdapter();
  const path='/api/jobs/job/transit-model';
  h.workspace.active='job';
  const target=await h.workspace.fetch('/api/jobs/job/selection/target-check',{method:'POST',body:'{}'});
  assert.equal(target.status,409);
  const gone=new AbortController(), current=new AbortController();
  let wakeups=0;
  target.whenUpdated(gone.signal,()=>assert.fail('cancelled target wakeup'));
  target.whenUpdated(current.signal,()=>wakeups++,1500);
  const cancelled=h.workspace.fetch(path,{signal:gone.signal});
  const model=h.workspace.fetch(path);
  gone.abort();
  await cancelled.catch(()=>{});
  assert.equal(h.commands.length,0);
  h.workspace.active=null;
  await new Promise(setImmediate);
  assert.equal(wakeups,1);
  assert.equal((await model).status,200);
  assert.equal(h.commands.filter(c=>c.command==='transit-model').length,1);
  const opening=new AbortController();
  h.workspace.mounting={id:'job',promise:new Promise(()=>{})};
  const duringOpen=h.workspace.fetch(path,{signal:opening.signal});
  await new Promise(setImmediate);
  opening.abort();
  await duringOpen.catch(()=>{});
  assert.equal(h.commands.filter(c=>c.command==='transit-model').length,1,'cancelling during mount does not start another read');
  h.workspace.dispose();
});

test('browser comparison progress reaches the polled analysis status', async () => {
  const h = browserAdapter({ holdSnapshot: true });
  const options = { method: 'POST', body: JSON.stringify({ reference_file: 'frame.fits', revision: 'rev', target: [2, 2], comparisons: [[4, 4]] }) };
  const analysis = h.workspace.fetch('/api/jobs/job/diagnostics', options);
  for (let i = 0; i < 30 && !h.workers[0]?.snapshotPending; i++) await new Promise(resolve => setImmediate(resolve));
  h.workers[0].onmessage({ data: { event: true, completed: 20, total: 45, message: 'Preparing observation' } });
  const preparing = await (await h.workspace.fetch('/api/jobs/job/diagnostics?status=true', options)).json();
  assert.equal(preparing.state, 'solving');
  assert.deepEqual(await (await h.workspace.fetch('/api/jobs/job/diagnostics', options)).json(), preparing,
    'An identical start request rejoins the running check during preparation');
  assert.equal(preparing.phase, 'preparing');
  assert.equal(preparing.message, 'Preparing observation');
  assert.equal(typeof preparing.started_at, 'number');
  assert.equal(preparing.completed_frames, undefined, 'Setup frame counts are not comparison measurements');
  h.workers[0].onmessage({ data: { id: h.workers[0].snapshotPending.id, result: new Uint8Array([1, 2, 3]) } });
  await analysis;
  for (const completed of [0, 12, 45]) {
    h.workers[0].onmessage({ data: { event: true, completed, total: 45, message: `Measuring comparison stars: ${completed} of 45` } });
    const status = await (await h.workspace.fetch('/api/jobs/job/diagnostics?status=true', options)).json();
    assert.equal(status.state, 'solving');
    assert.equal(status.completed_frames, completed);
    assert.equal(status.total_frames, 45);
    assert.equal(status.started_at, preparing.started_at, 'Frame progress must not restart the elapsed timer');
  }
  const listener = new AbortController();
  let refreshed = 0;
  (await analysis).whenUpdated(listener.signal, () => refreshed++, 3000);
  const worker = h.workers[0], checkpoint = worker.snapshotPending;
  worker.onmessage({ data: { id: worker.pending.id, result: { state: 'succeeded', completed_frames: 45, total_frames: 45, stars: [] } } });
  for (let i = 0; i < 30 && worker.snapshotPending === checkpoint; i++) await new Promise(resolve => setImmediate(resolve));
  const saving = await (await h.workspace.fetch('/api/jobs/job/diagnostics?status=true', options)).json();
  assert.equal(saving.state, 'solving');
  assert.equal(refreshed, 0, 'Uncommitted star results cannot wake the reviewer');
  assert.equal(saving.message, 'Saving comparison-star results…');
  assert.equal(saving.completed_frames, undefined, 'Finished frame counts must not masquerade as save progress');
  assert.equal(saving.total_frames, undefined);
  assert.equal(saving.started_at, preparing.started_at);
  worker.onmessage({ data: { event: true, completed: 1, total: 1, message: 'Internal snapshot progress' } });
  assert.equal((await (await h.workspace.fetch('/api/jobs/job/diagnostics?status=true', options)).json()).message, saving.message);
  worker.onmessage({ data: { id: worker.snapshotPending.id, result: new Uint8Array([1, 2, 3]) } });
  for (let i = 0; i < 30 && h.workspace.active; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(refreshed, 1, 'The saved result wakes the reviewer without a poll');
  assert.equal((await (await h.workspace.fetch('/api/jobs/job/diagnostics?status=true', options)).json()).state, 'succeeded');
  h.workspace.dispose();
});

test('foreground browser actions never stop an active reduction or another observation', async () => {
  for (const active of ['job', 'another-job']) {
    const h = browserAdapter(); h.workspace.active = active;
    const response = await h.workspace.fetch('/api/jobs/job/selection/solve', { method: 'POST', body: '{}' });
    assert.equal(response.status, 422);
    assert.match((await response.json()).error, /calculation to finish/);
    assert.equal(h.workspace.active, active);
    assert.equal(h.workers.length, 0);
    h.workspace.dispose();
  }
});


test('a plate solve requested while comparison setup is saving waits only for its checkpoint, then takes priority', async () => {
  const h = browserAdapter({ holdSnapshot: true });
  const analysis = h.workspace.fetch('/api/jobs/job/diagnostics', { method: 'POST', body: '{}' });
  for (let i = 0; i < 30 && !h.workers[0]?.snapshotPending; i++) await new Promise(resolve => setImmediate(resolve));
  const worker = h.workers[0]; assert.ok(worker.snapshotPending);
  const solve = h.workspace.fetch('/api/jobs/job/selection/solve', { method: 'POST', body: '{}' });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(worker.terminated, undefined, 'Do not interrupt the checkpoint that preserves frame exclusions and WCS');
  worker.onmessage({ data: { id: worker.snapshotPending.id, result: new Uint8Array([1, 2, 3]) } });
  assert.equal((await analysis).status, 200);
  await h.waitForSolve();
  assert.equal(worker.terminated, true);
  h.releaseSolve(); assert.equal((await solve).status, 200);
  h.workspace.dispose();
});

test('explicit catalog retries and reductions also take priority over optional browser diagnostics', async () => {
  for (const action of ['selection/catalog', 'run']) {
    const h = browserAdapter();
    await h.workspace.fetch('/api/jobs/job/diagnostics', { method: 'POST', body: '{}' });
    const response = await h.workspace.fetch('/api/jobs/job/' + action, { method: 'POST', body: '{}' });
    assert.equal(response.status, 200);
    assert.equal(h.workers[0].terminated, true);
    assert.equal(h.commands.at(-1).command, action === 'run' ? 'reduce' : 'solve');
    if (action === 'run') {
      assert.equal(h.job.state, 'running');
      await h.workspace.fetch('/api/jobs/job/cancel', { method: 'POST' });
    }
    h.workspace.dispose();
  }
});

test('frame review interrupts hidden optional checks and restores saved review choices before loading pixels', async () => {
  for (const action of ['diagnostics', 'selection/suggestions']) {
    const h = browserAdapter();
    await h.workspace.fetch('/api/jobs/job/' + action, { method: 'POST', body: '{}' });
    const originalWorker = h.workers[0], pending = originalWorker.pending;
    assert.equal(h.job.state, 'ready', 'Optional checks do not appear as a reduction');
    const responses = await Promise.all(['calibrated', 'uploaded'].map(view =>
      h.workspace.fetch('/api/jobs/job/frames/29?view=' + view + '&resolution=preview')));
    assert.deepEqual(responses.map(response => response.status), [200, 200]);
    assert.equal(originalWorker.terminated, true);
    const restored = h.commands.find(command => command.worker === 1 && command.command === 'mount');
    assert.equal(restored.file, h.file);
    assert.deepEqual([...new Uint8Array(await restored.snapshot.arrayBuffer())], [1, 2, 3]);
    assert.equal(h.commands.filter(command => command.worker === 1 && command.command === 'inspect' && command.restore).length, 1);
    assert.equal(h.commands.filter(command => command.worker === 1 && command.command === 'frame' && command.index === 29).length, 2);
    originalWorker.onmessage({ data: { id: pending.id, result: { state: 'succeeded', stars: ['stale'] } } });
    const status = await (await h.workspace.fetch('/api/jobs/job/' + action + '?status=true', { method: 'POST', body: '{}' })).json();
    assert.equal(status.state, 'cancelled');
    assert.equal(status.stars.length, 0);
    assert.equal(h.workspace.active, null);
    assert.equal(h.job.state, 'ready');
    h.workspace.dispose();
  }
});

test('saving frame exclusions and calibrating a reference also take priority over optional checks', async () => {
  for (const [action, method, command] of [['review', 'PATCH', 'review'], ['selection/calibrate', 'POST', 'calibrate']]) {
    const h = browserAdapter();
    await h.workspace.fetch('/api/jobs/job/diagnostics', { method: 'POST', body: '{}' });
    const response = await h.workspace.fetch('/api/jobs/job/' + action, { method, body: JSON.stringify({ excluded_frames: ['excluded.fits'] }) });
    assert.equal(response.status, 200);
    assert.equal(h.workers[0].terminated, true);
    assert.ok(h.commands.some(request => request.worker === 1 && request.command === command && request.excluded_frames[0] === 'excluded.fits'));
    h.workspace.dispose();
  }
});

test('an abandoned frame request cannot stop a check, including while its checkpoint is saving', async () => {
  for (const holdSnapshot of [false, true]) {
    const h = browserAdapter({ holdSnapshot });
    const analysis = h.workspace.fetch('/api/jobs/job/diagnostics', { method: 'POST', body: '{}' });
    for (let i = 0; i < 30 && !(holdSnapshot ? h.workers[0]?.snapshotPending : h.workers[0]?.pending); i++) await new Promise(resolve => setImmediate(resolve));
    const controller = new AbortController();
    if (!holdSnapshot) controller.abort();
    const frame = h.workspace.fetch('/api/jobs/job/frames/29', { signal: controller.signal });
    if (holdSnapshot) {
      await new Promise(resolve => setImmediate(resolve));
      controller.abort();
      const snapshot = h.workers[0].snapshotPending;
      h.workers[0].onmessage({ data: { id: snapshot.id, result: new Uint8Array([1, 2, 3]) } });
    }
    assert.equal((await analysis).status, 200);
    assert.equal((await frame).status, 422);
    assert.equal(h.workers[0].terminated, undefined);
    assert.equal(h.workspace.active, 'job');
    assert.equal(h.commands.some(request => request.command === 'frame'), false);
    h.workspace.dispose();
  }
});

test('frame review cannot interrupt an EXOTIC reduction or another observation', async () => {
  for (const active of ['job', 'another-job']) {
    const h = browserAdapter(); h.workspace.active = active;
    const response = await h.workspace.fetch('/api/jobs/job/frames/29');
    assert.equal(response.status, 422);
    assert.equal(h.workspace.active, active);
    assert.equal(h.workers.length, 0);
    h.workspace.dispose();
  }
});

test('explicit Server selection uploads a browser-only original and transfers the existing solved review without changing IDs', async () => {
  let uploaded = false;
  const h = browserAdapter({ networkOverride: async (url, init) => {
    if (url.endsWith('/execution/source')) { assert.equal(init.method,'PUT'); uploaded=true; return Response.json({transferred:true}); }
    if (url.endsWith('/execution')) {
      assert.notEqual(h.job.serverMode,true,'Browser ownership remains until the server accepts the handoff');
      assert.equal(h.workspace.isBusy(h.job.id),true,'A pending handoff locks execution without reopening the browser source');
      return uploaded ? Response.json({job:{id:'job',state:'ready',execution:null}}) : Response.json({sourceRequired:true},{status:409});
    }
  }});
  const serverJob=await h.workspace.returnToServer(h.job);
  assert.equal(serverJob.id,h.job.id);assert.equal(h.job.serverMode,true);
  const upload=h.networkCalls.find(call=>call.url.endsWith('/execution/source'));
  assert.equal(upload.init.body,h.file);assert.equal(upload.init.headers['x-browser-attempt'],h.job.attempt);
  const transfers=h.networkCalls.filter(call=>call.url.endsWith('/execution'));
  assert.equal(transfers.length,2);assert.deepEqual(JSON.parse(transfers[1].init.body).workspace.solutions,[{wcs_header:'solved WCS'}]);
  assert.equal(h.commands.some(call=>call.command==='reduce'),false);
  assert.equal(h.workspace.files.get(h.job.id),h.file);
  assert.ok(h.workers.every(worker=>worker.terminated), 'Server handoff releases idle scientific heaps');
  assert.ok(h.workspace.snapshots.has(h.job.id), 'The latest review survives releasing the interpreter');
  assert.equal(h.workspace.mounted,null);
  assert.equal(h.workspace.isBusy(h.job.id),false);
  h.workspace.dispose();
});
test('server handoff reuses a server original without uploading it again and preserves browser review on failure', async () => {
  for(const fail of [false,true]) {
    const h=browserAdapter({networkOverride: async url=> url.endsWith('/execution') ? Response.json(fail ? {error:'Server offline'} : {job:{id:'job',state:'ready'}},{status:fail?503:200}) : undefined});
    if(fail) { await assert.rejects(h.workspace.returnToServer(h.job),/Server offline/);assert.equal(h.job.serverMode,false); }
    else await h.workspace.returnToServer(h.job);
    assert.equal(h.workers[0].terminated,fail ? undefined : true);
    assert.equal(h.networkCalls.some(call=>call.url.endsWith('/execution/source')),false);
    assert.equal(h.workspace.files.get(h.job.id),h.file);assert.equal(h.job.state,'ready');
    h.workspace.dispose();
  }
});
test('switching execution never interrupts an active calculation, plate solve or reference mount', async () => {
  for(const kind of ['active','plate','mounting']) {
    const h=browserAdapter();
    if(kind==='active')h.workspace.active=h.job.id;
    if(kind==='plate')h.workspace.cache.set('job/plate:{}',{state:'solving'});
    if(kind==='mounting')h.workspace.mounting={id:h.job.id};
    assert.equal(h.workspace.isBusy(h.job.id),true);
    await assert.rejects(h.workspace.returnToServer(h.job),/active operation/);
    assert.equal(h.networkCalls.length,0);assert.equal(h.job.serverMode,undefined);
    if(kind==='mounting') h.workspace.mounting=null;
    h.workspace.dispose();
  }
});
test('a browser inspection failure can transfer its verified original to Server without loading the failed dataset', async () => {
  const h=browserAdapter({networkOverride:async url=> url.endsWith('/execution') ? Response.json({job:{id:'job',state:'queued'}}) : undefined});
  h.job.state='failed';delete h.job.checksumSha256;
  await h.workspace.returnToServer(h.job);
  assert.ok(h.commands.some(call=>call.command==='source-checksum'));
  assert.equal(h.commands.some(call=>call.command==='inspect'),false);
  assert.equal(h.job.checksumSha256,'a'.repeat(64));
  h.workspace.dispose();
});


test('only background directory copies request review choices and still verify the manifest', async () => {
  const id = crypto.randomUUID();
  for (const preparedOnly of [true, false]) {
    const h = browserAdapter({ networkOverride: async url => {
      if (url.includes('/browser-source')) return Response.json({ version: 2 }, { headers: {
        'x-browser-source-receipt': 'verified', 'x-observation-name': 'NOIRLab-test.zip', 'x-observation-size': '42',
      } });
      if (url.endsWith('/execution')) return Response.json({ busy: false, workspace: null });
      if (url.includes('/review?')) return Response.json({ frames: [] });
    } });
    h.useSavedRecords([]);
    await assert.rejects(h.workspace.importObservation(id, preparedOnly, false), /Invalid original frame manifest/);
    assert.deepEqual(h.networkCalls.filter(call => call.url.includes('/review?')).map(call => call.url),
      [`/api/jobs/${id}/review?prepare=false${preparedOnly ? '&handoff=true' : ''}`]);
    assert.equal(h.workspace.jobs.has(id), false);
    h.workspace.dispose();
  }
});

test('restoring a server handoff releases browser activity before announcing Ready to the review', async()=>{
  const id='11111111-1111-4111-8111-111111111111';
  const h=browserAdapter({networkOverride:async url=> {
    if(/\/browser-source(?:\?|$)/.test(url))return new Response('input',{headers:{'x-browser-source-receipt':'receipt','x-observation-name':'observation.zip'}});
    if(url.endsWith('/execution'))return Response.json({busy:false,source_available:true,workspace:{version:1}});
    if(/\/review(?:\?|$)/.test(url))return Response.json({frames:[]});
  }});
  h.workspace.jobs.delete('job');h.workspace.files.delete('job');h.job.id=id;h.job.serverMode=true;
  h.workspace.jobs.set(id,h.job);h.workspace.files.set(id,h.file);
  const ready=[];h.workspace.onChange=()=>{if(h.job.state==='ready'&&!h.job.serverMode)ready.push(h.workspace.active);};
  await h.workspace.importObservation(id);
  assert.ok(ready.length);assert.ok(ready.every(active=>active===null));
  assert.equal(h.job.state,'ready');assert.equal(h.job.serverMode,false);
  assert.ok(h.commands.some(command=>command.command==='workspace-import'));
  h.workspace.dispose();
});

test('cached source identity allows local restoration when the worker service is unavailable', async () => {
  const id='11111111-1111-4111-8111-111111111111';
  const h=browserAdapter({networkOverride:async url=>{
    if(/\/browser-source(?:\?|$)/.test(url))return Response.json({cached:true},{headers:{
      'x-browser-source-cached':'true','x-browser-source-receipt':'receipt','x-observation-name':'observation.zip'}});
    if(url.endsWith('/execution'))return Response.json({error:'Worker unavailable'},{status:502});
    if(/\/review(?:\?|$)/.test(url))return Response.json({frames:[]});
  }});
  h.workspace.jobs.delete('job');h.workspace.files.delete('job');h.job.id=id;h.job.serverMode=true;
  h.workspace.jobs.set(id,h.job);h.workspace.files.set(id,h.file);
  await h.workspace.importObservation(id);
  assert.equal(h.job.state,'ready');assert.equal(h.job.serverMode,false);
  assert.equal(h.job.checksumSha256,'a'.repeat(64));
  assert.match(h.job.message,/saved local review/);
  assert.ok(h.networkCalls.some(call=>call.url.includes('cached='+ 'a'.repeat(64))));
  assert.ok(h.commands.some(command=>command.command==='mount'&&command.expectedSha256==='a'.repeat(64)));
  h.workspace.dispose();
});

test('server handoffs without a browser checkpoint rebuild the review before applying saved choices', async () => {
  for (const sourceAlreadyMounted of [false, true]) {
    const id = '11111111-1111-4111-8111-111111111111';
    const h = browserAdapter({ requireReview: true, networkOverride: async url => {
      if (/\/browser-source(?:\?|$)/.test(url)) return new Response('input', { headers: { 'x-browser-source-receipt': 'receipt', 'x-observation-name': 'observation.zip' } });
      if (url.endsWith('/execution')) return Response.json({ busy: false, workspace: { version: 1, excluded_frames: ['saved-frame.fits'], solutions: [] } });
      if (/\/review(?:\?|$)/.test(url)) return Response.json({ frames: [] });
    } });
    h.workspace.jobs.delete('job'); h.workspace.files.delete('job'); h.job.id = id;
    h.workspace.jobs.set(id, h.job); h.workspace.files.set(id, h.file);
    if (sourceAlreadyMounted) await h.workspace.mount(h.job, false);
    h.job.serverMode = true;
    await h.workspace.importObservation(id);
    const inspect = h.commands.findIndex(command => command.command === 'inspect');
    const imported = h.commands.findIndex(command => command.command === 'workspace-import');
    const snapshot = h.commands.findIndex(command => command.command === 'snapshot');
    assert.ok(inspect >= 0 && inspect < imported && imported < snapshot, 'Create the review, apply exclusions, then persist the restored checkpoint');
    assert.equal(h.commands.filter(command => command.command === 'inspect').length, 1);
    assert.equal(h.commands[inspect].restore, false);
    assert.deepEqual(h.commands[imported].workspace.excluded_frames, ['saved-frame.fits']);
    assert.equal(h.workspace.files.get(id), h.file);
    assert.equal(h.job.state, 'ready'); assert.equal(h.job.error, null); assert.equal(h.workspace.active, null);
    h.workspace.dispose();
  }
});

test('missing stored originals are retried with fresh handles without interpreting unrelated exceptions', async t => {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const source = {key:'b'.repeat(64),file:crypto.randomUUID(),name:'frames.zip',size:3};
  let reads = 0, failure, persistent = false;
  const directory = {async getDirectoryHandle(){return directory;},async getFileHandle(){
    if (reads === 1 || persistent) throw failure;
    return {async getFile(){return new File(['zip'],source.file);}};
  }};
  Object.defineProperty(globalThis,'navigator',{configurable:true,value:{storage:{async getDirectory(){reads++;return directory;}}}});
  t.after(()=>{if(previous)Object.defineProperty(globalThis,'navigator',previous);else delete globalThis.navigator;});
  for (const name of ['NotFoundError','NotReadableError']) {
    failure = new DOMException('Missing original',name);
    reads=0;persistent=false;
    assert.equal(await (await readLocalSource(source)).text(),'zip');
    assert.equal(reads,2);
    reads=0;persistent=true;
    await assert.rejects(readLocalSource(source),LocalSourceUnavailable);
    assert.equal(reads,2);
  }
  for (const name of ['AbortError','NotAllowedError','QuotaExceededError']) {
    failure = new DOMException('Storage refused',name);
    reads=0;await assert.rejects(readLocalSource(source),error=>error===failure);
    assert.equal(reads,1);
  }
  persistent=false;
  await assert.rejects(readLocalSource({...source,size:4}),LocalSourceUnavailable);
});

test('concurrent frame reads share only the current observation directory lookup', async t => {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  let opens = 0, files = 0;
  const directory = key => ({
    async getDirectoryHandle(name) { return directory(name === 'sources' ? key : name); },
    async getFileHandle(file) {
      files++;
      return {async getFile() { return new File([key], file); }};
    },
  });
  Object.defineProperty(globalThis, 'navigator', {configurable:true, value:{storage:{
    async getDirectory() { opens++; return directory(); },
  }}});
  t.after(() => { if (previous) Object.defineProperty(globalThis, 'navigator', previous); else delete globalThis.navigator; });
  const sources = ['a', 'a', 'b', 'a'].map((id, index) => ({
    key:id.repeat(64), file:crypto.randomUUID(), name:`frame-${index}.fits`, size:64,
  }));
  const read = await Promise.all(sources.map(readLocalSource));
  assert.deepEqual(await Promise.all(read.map(file => file.text())), sources.map(source => source.key));
  assert.deepEqual(read.map(file => file.name), sources.map(source => source.name));
  assert.equal(opens, 2);
  assert.equal(files, 4);
  await readLocalSource(sources[0]);
  assert.equal(opens, 3);
});

test('persistent original read failures mark only the current ZIP or frame run as recoverable', async () => {
  for (const directory of [true,false]) {
    const h = browserAdapter({disk:{readLocalSource:async()=>{throw new LocalSourceUnavailable('Original unavailable');}}});
    if (directory) h.workspace.directories.set('job',{files:[{}]});
    else h.workspace.sources.set('job',{});
    const snapshot = new Blob(['review']);
    h.workspace.snapshots.set('job',snapshot);
    await h.workspace.inspect(h.job);
    assert.equal(h.job.state,'failed');assert.equal(h.job.progress,1);
    assert.equal(h.job.sourceUnavailable,true);
    assert.equal(h.workspace.snapshots.get('job'),snapshot);
    assert.equal(h.commands.length,0);assert.equal(h.networkCalls.length,0);
    h.workspace.dispose();
  }
});

test('archive recovery checks control and never sends a local file, review or stale attempt', async () => {
  const sourceName = 'MicroObservatory-night.zip';
  const h = browserAdapter({networkOverride:async()=>Response.json({job:{id:'job',sourceName,state:'queued',progress:0}})});
  Object.assign(h.job,{state:'failed',sourceUnavailable:true,adoptReceipt:'proof',sourceName});
  Object.assign(h.workspace,{observationId:'job',deviceId:'here',ownsWorkspaceLock:true});
  const recover = () => h.workspace.recoverArchive('job',h.job.attempt);
  await assert.rejects(h.workspace.recoverArchive('job','older'));
  for (const change of [{state:'succeeded'},{state:'running'},{state:'cancelled'},{sourceUnavailable:false},{adoptReceipt:null},
    {sourceName:'upload.zip'},{submission:{}},{artifacts:[{path:'result.txt'}]},{originalsReleased:'2026-12-25'}]) {
    const before = {...h.job};
    Object.assign(h.job,change);await assert.rejects(recover());
    for (const key in change) h.job[key] = before[key];
  }
  h.workspace.ownsWorkspaceLock=false;await assert.rejects(recover());h.workspace.ownsWorkspaceLock=true;
  assert.equal(h.networkCalls.length,0);
  const result=await recover();
  assert.equal(result.state,'queued');assert.equal(h.job.restoringArchive,true);
  assert.equal(h.networkCalls.length,1);
  const [{url,init}] = h.networkCalls;
  assert.equal(url,'/api/jobs/job/execution');
  assert.deepEqual(JSON.parse(init.body),{execution:'restore-archive',owner:'owner',attempt:'attempt',deviceId:'here',sourceName,checksum:'a'.repeat(64)});
  assert.equal(h.workspace.files.get('job'),h.file);
  h.workspace.dispose();
});

test('a superseded archive restoration leaves its previous local references and review untouched', async () => {
  let release;
  const sourceName = 'MicroObservatory-night.zip';
  const h = browserAdapter({networkOverride:async()=>new Promise(resolve=>{release=()=>resolve(Response.json({job:{id:'job',sourceName,state:'ready',progress:18}}));})});
  Object.assign(h.job,{state:'failed',sourceUnavailable:true,adoptReceipt:'proof',sourceName});
  Object.assign(h.workspace,{observationId:'job',deviceId:'here',ownsWorkspaceLock:true});
  const previous=new Blob(['review']);
  h.workspace.snapshots.set('job',previous);
  const pending=h.workspace.recoverArchive('job',h.job.attempt);
  await new Promise(setImmediate);
  await assert.rejects(h.workspace.recoverArchive('job',h.job.attempt));
  h.workspace.dispose();release();
  await assert.rejects(pending);
  assert.equal(h.job.serverMode,undefined);
  assert.equal(h.workspace.files.get('job'),h.file);assert.equal(h.workspace.snapshots.get('job'),previous);
  assert.equal(h.networkCalls.length,1);
});

test('worker source failures persist a specific reconnect signal', async () => {
  const h = browserAdapter();
  await h.workspace.mount(h.job, false);
  const request = h.workspace.rpc('diagnostics', h.job);
  const pending = h.workers[0].pending;
  h.workers[0].onmessage({ data: { id: pending.id, error: 'Original input unavailable', sourceUnavailable: true } });
  await assert.rejects(request, /Original input unavailable/);
  assert.equal(h.job.sourceUnavailable, true);
  assert.equal(h.job.state, 'failed');
  assert.equal(browserSourceNeedsReconnect(h.job), true);
  h.workspace.dispose();
});


test('Stop terminates an initial restore and never automatically restarts inspection',async()=>{
  const h=browserAdapter({holdMount:true});
  const opening=h.workspace.fetch('/api/jobs/job/review');
  for(let i=0;i<30&&!h.workers[0]?.pending;i++)await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.workspace.isBusy('job'),true);
  assert.equal((await h.workspace.fetch('/api/jobs/job/stop-and-edit',{method:'POST'})).status,200);
  assert.equal((await opening).status,422);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.job.state,'cancelled');assert.equal(h.job.pendingInspection,false);assert.equal(h.workspace.isBusy('job'),false);
  assert.equal(h.workers[0].terminated,true);assert.equal(h.workers.length,1);
  h.workspace.startStaged(h.job);assert.equal(h.workers.length,1);
  assert.equal(h.workspace.files.get('job'),h.file);h.workspace.dispose();
});
test('Stop preserves the checkpoint during EXOTIC and optional comparison work until Resume is explicitly requested',async()=>{
  for(const action of ['run','diagnostics']) {
    const h=browserAdapter();await h.workspace.fetch('/api/jobs/job/'+action,{method:'POST',body:'{}'});
    const snapshot=h.workspace.snapshots.get('job'),old=h.workers[0],pending=old.pending;
    assert.equal((await h.workspace.fetch('/api/jobs/job/cancel',{method:'POST'})).status,200);
    old.onmessage({data:{id:pending.id,result:{state:'succeeded'}}});
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(h.job.state,'cancelled');assert.equal(h.workspace.active,null);assert.equal(h.workspace.snapshots.get('job'),snapshot);
    assert.equal(h.workers.length,1);assert.equal(h.workspace.files.get('job'),h.file);
    h.workspace.dispose();
  }
});
test('an explicit stop aborts plate requests, cancels server assistance and ignores the delayed upload response',async()=>{
  const h=browserAdapter();const solving=h.workspace.fetch('/api/jobs/job/selection/solve',{method:'POST',body:JSON.stringify({reference_file:'frame.fits',revision:'rev',planet_name:'WASP-12 b'})});
  await h.waitForSolve();const posted=h.networkCalls.find(call=>call.url.includes('/solve?')&&call.init.method==='POST');
  assert.equal(h.workspace.executionLocation('job'),'browser','Plate-solving assistance must not change the selected reduction host');
  await h.workspace.cancel('job');assert.equal(posted.init.signal.aborted,true);
  assert.ok(h.networkCalls.some(call=>call.url.includes('/solve?')&&call.init.method==='DELETE'));
  h.releaseSolve();assert.equal((await solving).status,422);
  assert.equal(h.job.state,'cancelled');assert.equal(h.workspace.isBusy('job'),false);h.workspace.dispose();
});
test('background frame checks yield to foreground computation and never start a second calculation',async()=>{
  const h=browserAdapter();h.workspace.active='job';
  const response=await h.workspace.fetch('/api/jobs/job/review/preparation?revision=rev');
  assert.equal(response.status,200);assert.equal((await response.json()).state,'preparing');assert.equal(h.workers.length,0);
  h.workspace.dispose();
});

test('frame preparation continues to completion without status polling',async()=>{
  const h=browserAdapter();
  const url='/api/jobs/job/review/preparation?revision=rev';
  assert.equal((await h.workspace.fetch(url)).status,200);
  for(let i=0;i<30&&h.workspace.preparation;i++)await new Promise(resolve=>setImmediate(resolve));
  assert.equal((await(await h.workspace.fetch(url)).json()).state,'succeeded');
  assert.deepEqual(h.commands.filter(item=>item.command==='preparation-local').map(item=>item.index),[0,1,2]);
  assert.equal(h.commands.filter(item=>item.command==='preparation-plan').length,1);
  h.workspace.dispose();
});

test('a hidden review has frames checked without playback images, under the same status as a visible one',async()=>{
  const url='/api/jobs/job/review/preparation?revision=rev';
  for(const [headers,playback] of [[{'x-frame-playback':'none'},[false,false,false]],[undefined,[undefined,undefined,undefined]]]){
    const h=browserAdapter();
    assert.equal((await h.workspace.fetch(url,headers?{headers}:undefined)).status,200);
    for(let i=0;i<30&&h.workspace.preparation;i++)await new Promise(resolve=>setImmediate(resolve));
    //request without header reads hidden review status
    assert.equal((await(await h.workspace.fetch(url)).json()).state,'succeeded');
    assert.deepEqual(h.commands.filter(item=>item.command==='preparation-local').map(item=>item.playback),playback);
    assert.equal(h.commands.filter(item=>item.command==='preparation-plan').length,1);
    h.workspace.dispose();
  }
});

test('foreground computation cancels optional preparation and ignores its late status',async()=>{
  const h=browserAdapter({holdPreparation:true});
  const url='/api/jobs/job/review/preparation?revision=rev';
  await h.workspace.fetch(url);
  for(let i=0;i<30&&!h.workers[0]?.preparationPending;i++)await new Promise(resolve=>setImmediate(resolve));
  const worker=h.workers[0],pending=worker.preparationPending;
  assert.ok(pending);
  await h.workspace.fetch('/api/jobs/job/diagnostics',{method:'POST',body:'{}'});
  worker.onmessage({data:{id:pending.request.id,result:pending.result}});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.workspace.preparation,null);
  assert.equal(h.commands.filter(item=>item.command==='preparation-local').length,1);
  h.workspace.dispose();
});


test('a completed lazy mount unlocks the execution choice without waiting for another status event',async()=>{
  const h=browserAdapter();const busy=[];h.workspace.onChange=()=>busy.push(h.workspace.isBusy('job'));
  await h.workspace.mount(h.job,false);assert.ok(busy.includes(true));assert.equal(busy.at(-1),false);h.workspace.dispose();
});

test('returning to an observation while its source is opening reattaches its existing controller', async () => {
  const exports = {}, states = [], gates = new Map(), clients = new Map();
  class Workspace {
    preparationStatus() {}
    jobs = new Map();
    constructor(user, id) { this.user = user; this.observationId = id; clients.set(id, this); }
    async initialize() {}
    async importObservation(id) {
      if (id === 'broken') throw new Error('This observation is unavailable.');
      await new Promise(resolve => gates.set(id, resolve));
      const job = { id }; this.jobs.set(id, job); return job;
    }
    startStaged() {}
  }
  const react = {
    useState(initial) { const index = states.length; states.push(initial); return [initial, value => { states[index] = typeof value === 'function' ? value(states[index]) : value; }]; },
    useRef: current => ({ current }), useCallback: callback => callback, useEffect() {},
  };
  const source = ts.transpileModule(readFileSync(new URL('../src/components/browser-observation-workspace.tsx', import.meta.url), 'utf8'),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 } }).outputText;
  vm.runInNewContext(source, { exports, require: name => workspaceStubs[name] ?? (name === '@/lib/reduction-progress' ? { reductionProgress } : name === 'react' ? react
    : name === './keep-running' ? { useKeepRunningTasks() {} }
    : name.includes('services/browser_runner/client') ? { BrowserWorkspace: Workspace }
    : name === '@/lib/api-response' ? { ApiResponseError, apiErrorMessage: error => error.message } : {})});
  const hook = exports.useBrowserWorkspace({ id: 'owner', observerCode: 'TEST' });
  const first = hook.open('first'); await new Promise(setImmediate);
  assert.equal(states[2], clients.get('first'));
  const second = hook.open('second'); await new Promise(setImmediate);
  await assert.rejects(hook.open('broken'), /observation is unavailable/);
  assert.match(states[3], /observation is unavailable/);
  const returning = hook.open('first'); await new Promise(setImmediate);
  assert.equal(states[3], '', 'Returning to a pending observation clears the other observation’s error');
  assert.equal(states[2], clients.get('first'), 'A pending source transfer must not leave Opening observation stuck');
  gates.get('first')(); await first; await returning;
  gates.get('second')(); await second;
  assert.equal(states[2], clients.get('first'), 'A late background opening must not replace the selected observation');
});

test('the active executor overrides a contradictory saved preference', async () => {
  const { runningExecution } = await import('../src/lib/reduction-execution.ts');
  //browser records have no cloud metadata
  assert.equal(runningExecution({ state: 'running' }, 'server', true), 'browser');
  assert.equal(runningExecution({ state: 'queued', execution: { runtime: 'browser' } }, 'server'), 'browser');
  assert.equal(runningExecution({ state: 'running' }, 'browser'), 'server');
  assert.equal(runningExecution({ state: 'ready' }, 'server', true), 'server');
});

test('archive imports hand off to Local only after server import is ready', async () => {
  const { defaultAccountExecution, runningExecution } = await import('../src/lib/reduction-execution.ts');
  for (const sourceName of ['LCO-night.zip', 'MicroObservatory-night.zip']) {
    const pending = { sourceName, execution: null, state: 'running', progress: 3 };
    assert.equal(runningExecution(pending, 'browser'), 'server');
    const ready = { ...pending, state: 'ready', progress: 18 };
    assert.equal(defaultAccountExecution(ready), 'browser');
    assert.equal(runningExecution(ready, defaultAccountExecution(ready)), 'browser');
    assert.equal(runningExecution(ready, 'server'), 'server', 'Explicit Server choice wins');
    assert.equal(runningExecution({ ...pending, state: 'failed', sourceSize: 0 }, 'browser'), 'server');
    assert.equal(runningExecution({ ...ready, state: 'running', progress: 40 }, 'browser'), 'server', 'Never take over an active server reduction');
    assert.equal(defaultAccountExecution({ ...ready, state: 'succeeded' }), 'server', 'Viewing a saved result must not transfer its original data');
  }
  assert.equal(defaultAccountExecution({ state: 'ready', sourceName: 'large-upload.zip' }), 'server');
});

test('execution choices survive reopening and remain isolated by account and observation', async () => {
  const { saveExecutionChoice, storedExecutionChoice } = await import('../src/lib/reduction-execution.ts');
  const data = new Map(), storage = { getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value) };
  for (const value of ['server', 'browser']) {
    saveExecutionChoice('owner', 'observation', value, storage);
    assert.equal(storedExecutionChoice('owner', 'observation', storage), value);
    assert.equal(storedExecutionChoice('other-owner', 'observation', storage), undefined);
    assert.equal(storedExecutionChoice('owner', 'other-observation', storage), undefined);
  }
  const blocked = { getItem() { throw Error('Storage blocked'); }, setItem() { throw Error('Storage blocked'); } };
  assert.equal(storedExecutionChoice('owner', 'observation', blocked), undefined);
  assert.doesNotThrow(() => saveExecutionChoice('owner', 'observation', 'browser', blocked));
});

test('import completion preserves Local or explicit Server through route navigation and reload', async () => {
  const source = readFileSync(new URL('../src/components/transit-dashboard.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  const openImportedObservation =');
  const body = ts.transpileModule(source.slice(start, source.indexOf('\n  const uploadObservation', start)), {}).outputText;
  const { saveExecutionChoice, storedExecutionChoice, requestedExecution, DEFAULT_REDUCTION_EXECUTION } = await import('../src/lib/reduction-execution.ts');
  for (const execution of ['browser', 'server']) {
    const saved = new Map(), choices = {}, routes = [];
    let jobs = [];
    const storage = { getItem: key => saved.get(key), setItem: (key, value) => saved.set(key, value) };
    const context = { useCallback: fn => fn, addToQueue: assert.fail, setToast: assert.fail, followJob: () => {}, queueing: false, execution: execution === 'browser' ? 'server' : 'browser', user: { id: 'owner' }, requestedExecution, DEFAULT_REDUCTION_EXECUTION,
      saveExecutionChoice: (owner, id, value) => saveExecutionChoice(owner, id, value, storage),
      setExecutionChoices: update => Object.assign(choices, update(choices)), setJobs: update => { jobs = update(jobs); },
      isNewObservationPath: path => path === '/observations/new/archive', observationPath: id => `/observations/${id}`,
      window: { location: { pathname: '/observations/new/archive', search: execution === 'server' ? '?execution=server' : '' } }, router: { replace: url => routes.push(url) }, replaceInPlace: url => routes.push(url) };
    vm.createContext(context); vm.runInContext(body + '\nglobalThis.imported = openImportedObservation;', context);
    context.imported({ id: 'imported', state: 'running', progress: 3, sourceName: 'LCO-night.zip' });
    assert.equal(choices.imported, execution); assert.equal(jobs[0].id, 'imported');
    assert.equal(new URL(routes[0], 'https://example.test').searchParams.get('execution'), execution);
    assert.equal(storedExecutionChoice('owner', 'imported', storage), execution);
  }
});

test("with auto mode on, a ZIP too large for the browser is uploaded and queued for the server", async () => {
  const source = readFileSync(new URL("../src/components/transit-dashboard.tsx", import.meta.url), "utf8");
  const start = source.indexOf("  const uploadObservation = async (file: File)");
  const body = ts.transpileModule(source.slice(start, source.indexOf("\n  const prepareNew", start)), {}).outputText;
  const calls = [], selected = [], queued = [], requests = [];
  const context = { track: () => {}, followJob: () => {}, queueing: true, execution: "browser", user: { id: "owner" }, Promise, JSON, encodeURIComponent,
    addToQueue: (...item) => { queued.push(item); return true; }, saveExecutionChoice: () => {}, setExecutionChoices: () => {}, setJobs: () => {},
    setExecution: value => selected.push(value), setToast: () => {}, setUploadProgress: () => {},
    checkBrowserArchive: async () => "too-large", stageBrowserUpload: async () => { throw Error("Unexpected browser save"); },
    openSignIn: () => { throw Error("Unexpected sign-in"); }, isNewObservationPath: () => true,
    router: { replace: path => calls.push(path) }, replaceInPlace: path => calls.push(path), observationPath: id => `/observations/${id}`,
    window: { location: { pathname: "/observations/new" } },
    XMLHttpRequest: class { upload = {}; constructor() { requests.push(this); } open() {} setRequestHeader() {} send() {} },
    apiErrorMessage: () => "Unexpected error",
  };
  vm.createContext(context);
  vm.runInContext(body + "\nglobalThis.upload = uploadObservation;", context);
  const finished = context.upload({ name: "large.zip", size: 100 });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length, 1);
  Object.assign(requests[0], { status: 200, responseText: JSON.stringify({ job: { id: "server-job" } }) });
  requests[0].onload();
  await finished;
  assert.deepEqual(queued, [["server-job", "large.zip", "server"]]);
  assert.deepEqual(calls, []);
  //next file checked alone without switching page
  assert.deepEqual(selected, []);
});

test('with auto mode on, an archive import joins the queue and its review is not opened', async () => {
  const source = readFileSync(new URL('../src/components/transit-dashboard.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  const openImportedObservation =');
  const body = ts.transpileModule(source.slice(start, source.indexOf('\n  const uploadObservation', start)), {}).outputText;
  const { requestedExecution, DEFAULT_REDUCTION_EXECUTION } = await import('../src/lib/reduction-execution.ts');
  const run = accepts => {
    const routes = [], queued = [], toasts = [];
    let jobs = [];
    const context = { useCallback: fn => fn, followJob: () => {}, queueing: true, user: { id: 'owner' }, requestedExecution, DEFAULT_REDUCTION_EXECUTION,
      addToQueue: (...item) => { queued.push(item); return accepts; }, setToast: text => toasts.push(text),
      saveExecutionChoice: () => {}, setExecutionChoices: () => {}, setJobs: update => { jobs = update(jobs); },
      isNewObservationPath: path => path === '/observations/new/archive', observationPath: id => `/observations/${id}`,
      window: { location: { pathname: '/observations/new/archive', search: '' } }, router: { replace: url => routes.push(url) }, replaceInPlace: url => routes.push(url) };
    vm.createContext(context); vm.runInContext(body + '\nglobalThis.imported = openImportedObservation;', context);
    context.imported({ id: 'imported', state: 'running', progress: 3, sourceName: 'MicroObservatory-HAT-P-32-2026-11-02.zip', target: 'HAT-P-32 b' });
    return { routes, queued, toasts, jobs };
  };
  const added = run(true);
  assert.deepEqual(added.queued, [['imported', 'HAT-P-32 b', 'browser']]);
  assert.deepEqual(added.routes, []);
  assert.deepEqual(added.toasts, ['Added to the auto queue.']);
  assert.equal(added.jobs[0].id, 'imported');
  //full queue leaves import to open normally
  const refused = run(false);
  assert.equal(refused.routes.length, 1);
});

test('choosing Local shows the transfer before its original files finish downloading', async () => {
  const source = readFileSync(new URL('../src/components/transit-dashboard.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  const chooseExecution = async');
  const body = ts.transpileModule(source.slice(start, source.indexOf('\n  const loadAccount', start)), {}).outputText;
  const { runningExecution } = await import('../src/lib/reduction-execution.ts');
  for (const fail of [false, true]) {
    let finish, reject;
    const transfer = new Promise((resolve, fail) => { finish = resolve; reject = fail; });
    const choices = {}, messages = [], requested = [];
    const job = { id: 'large-lco', state: 'ready', progress: 18, sourceName: 'LCO-wasp-95.zip', sourceSize: 0 };
    const context = { activeJob: job, browserJob: undefined, serverActive: false, jobActionBusy: false, reviewActivity: false,
      user: { id: 'owner' }, saveExecutionChoice() {},
      archiveImportNeedsServer, URL,
      browser: { open: async id => { requested.push(id); await transfer; } },
      setExecutionChoices: update => Object.assign(choices, update(choices)),
      setLocalOpenRequests() {}, setJobAction() {}, setToast: message => messages.push(message), apiErrorMessage: error => error.message,
      window: { location: { href: 'https://example.test/observations/large-lco?execution=server' },
        history: { replaceState(_state, _title, url) { this.url = String(url); } } },
      fetch() { throw Error('Opening Local must not start or cancel server processing'); },
    };
    vm.createContext(context); vm.runInContext(body+'\nglobalThis.choose = chooseExecution;', context);
    const pending = context.choose('browser');
    assert.equal(choices[job.id], 'browser', 'The pending download must expose the Local progress view');
    assert.equal(runningExecution(job, choices[job.id]), 'browser');
    assert.deepEqual(requested, [job.id]);
    assert.equal(new URL(context.window.history.url).searchParams.has('execution'), false);
    if (fail) reject(Error('The transfer was interrupted')); else finish();
    await pending;
    assert.deepEqual(messages, [], 'Opening errors are displayed by the workspace; cancellation must not toast an error');
  }
});

test('reopening a server-backed local copy labels its pending import Local', () => {
  const h = browserAdapter();
  h.job.serverMode = true;
  assert.equal(h.workspace.executionLocation(h.job.id), 'server');
  h.workspace.importing.set(h.job.id, new AbortController());
  assert.equal(h.workspace.executionLocation(h.job.id), 'browser');
  h.workspace.importing.delete(h.job.id);
  assert.equal(h.workspace.executionLocation(h.job.id), 'server');
  h.workspace.dispose();
});

test('a failed archive import keeps its server recovery despite a browser preference', async () => {
  const { runningExecution } = await import('../src/lib/reduction-execution.ts');
  const failed = { state: 'failed', progress: 3, sourceName: 'LCO-wasp-95-2025-10-10.zip', sourceSize: 0, execution: null };
  for (const sourceName of [failed.sourceName, 'MicroObservatory-WASP-50-2026-10-22.zip', 'Liverpool-WASP-10-2026-11-11.zip']) {
    const job = { ...failed, sourceName };
    assert.equal(archiveImportNeedsServer(job), true);
    assert.equal(runningExecution(job, 'browser'), 'server');
    assert.equal(runningExecution({ ...job, state: 'ready', progress: 18 }, 'browser'), 'browser');
    assert.equal(runningExecution({ ...job, progress: 55 }, 'browser'), 'browser');
    assert.equal(runningExecution({ ...job, sourceSize: 100 }, 'browser'), 'browser');
    assert.equal(runningExecution(job, 'browser', true), 'browser');
    assert.equal(runningExecution({ ...job, execution: { runtime: 'browser' } }, 'browser'), 'browser');
  }
});

test('Stop routes a browser-owned run to its workspace even when the view preference says Server', async () => {
  const source = readFileSync(new URL('../src/components/transit-dashboard.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  const stopObservation = async');
  const body = ts.transpileModule(source.slice(start, source.indexOf('\n  const retryObservation', start)), {}).outputText;
  for (const localPresent of [true, false]) {
    const job = { id: 'job', state: 'running', execution: { kind: 'local', runtime: 'browser' } };
    const stopped = [], notices = [];
    const context = { jobActionBusy: false, browserView:false, mutatingJob: { current: null }, removingJobs: { current: new Set() }, setHiddenJobs() {}, jobs: [job],
      browser: { cancelPrefetch: async () => {}, jobs: localPresent ? [job] : [], workspace: null, stop: async id => { stopped.push(id); return null; } },
      setJobAction() {}, setToast: value => notices.push(value), apiErrorMessage: error => error.message,
      fetch() { throw Error('Browser Stop must never call the server cancellation endpoint'); },
    };
    vm.createContext(context); vm.runInContext(body+'\nglobalThis.stop = stopObservation;', context);
    await context.stop(job, false);
    assert.deepEqual(stopped, ['job']); assert.match(notices.at(-1), /stopped/);
  }
});

test('Deleting a finished browser run stops only an outstanding server sync before removing its copies', async () => {
  const source = readFileSync(new URL('../src/components/transit-dashboard.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  const stopObservation = async');
  const body = ts.transpileModule(source.slice(start, source.indexOf('\n  const retryObservation', start)), {}).outputText;
  const run = async ({ localPresent, otherTab = false, serverRecord = true, serverState = 'succeeded', stopError = false }) => {
    const job = { id: 'job', state: 'succeeded', progress: 100, execution: { kind: 'local', runtime: 'browser', phase: 'complete' } };
    const calls = [], notices = [];
    let remaining = [job], queue = [job, { id: "other" }];
    const context = { changeQueue: update => { queue = update(queue); }, jobActionBusy: false, browserView: false, mutatingJob: { current: null }, removingJobs: { current: new Set() }, setHiddenJobs() {}, jobs: serverRecord ? [{ ...job, state: serverState }] : [],
      browser: { cancelPrefetch: async () => {}, jobs: localPresent ? [job] : [], workspace: null,
        stop: async id => {
          calls.push(['stop', id]);
          if (serverState === 'succeeded' || stopError) throw Error('Could not confirm the stopped run.');
          return otherTab ? null : { jobs: new Map([['job', job]]) };
        },
        discard: async id => { calls.push(['discard', id]); return !otherTab; } },
      setJobAction() {}, setToast: value => notices.push(value), apiErrorMessage: error => error.message,
      readApiResponse: async response => response.json(), clearObservationDrafts() {}, setJobs: update => { remaining = update(remaining); },
      setCheckoutOpened() {}, setDeleteCandidate() {}, observationPath: id => `/observations/${id}`,
      window: { location: { pathname: '/observations/job' } }, router: { replace: path => calls.push(['route', path]) }, replaceInPlace: path => calls.push(['route', path]), AbortSignal,
      fetch: async (url, init) => { calls.push([init.method, url]); return Response.json({ removed: true }); },
    };
    vm.createContext(context); vm.runInContext(body + '\nglobalThis.remove = stopObservation;', context);
    //hidden once deletion starts unless not deleted
    const shown = [];
    let hidden = new Set();
    context.setHiddenJobs = update => { const next = update(hidden); if (next.has('job') !== hidden.has('job')) shown.push(next.has('job')); hidden = next; };
    await context.remove(job, true, true);
    assert.deepEqual(queue.map(item => item.id), remaining.length ? ['job', 'other'] : ['other']);
    return { calls, notice: notices.at(-1), remaining, shown: shown.slice(1), hidden: hidden.has('job') };
  };
  //other browser has no local copy
  let result = await run({ localPresent: false });
  //page leaves before the account answers
  assert.deepEqual(result.calls, [['route', '/observations'], ['DELETE', '/api/jobs/job?badData=true']]);
  assert.equal(result.remaining.length, 0); assert.match(result.notice, /marked as bad/);
  //local copy removed without cancelling finished result
  result = await run({ localPresent: true });
  assert.deepEqual(result.calls.slice(0, 3), [['route', '/observations'], ['DELETE', '/api/jobs/job?badData=true'], ['discard', 'job']]);
  //open tab keeps copy but record goes
  result = await run({ localPresent: true, otherTab: true });
  assert.equal(result.remaining.length, 0); assert.match(result.notice, /Close its other tab/);
  //browser only result has no account record
  result = await run({ localPresent: true, serverRecord: false });
  assert.deepEqual(result.calls.slice(0, 2), [['route', '/observations'], ['discard', 'job']]);
  //exotic done but account shows syncing snapshot
  result = await run({ localPresent: true, serverState: 'running' });
  assert.deepEqual(result.calls.slice(0, 4), [['route', '/observations'], ['stop', 'job'], ['DELETE', '/api/jobs/job?badData=true'], ['discard', 'job']]);
  assert.equal(result.remaining.length, 0);
  for (const options of [{ stopError: true }, { otherTab: true }]) {
    result = await run({ localPresent: true, serverState: 'running', ...options });
    assert.deepEqual(result.calls, [['route', '/observations'], ['stop', 'job']]);
    assert.deepEqual(result.shown, [false], 'Its row is shown again');
    assert.equal(result.remaining.length, 1, 'Do not remove either copy before Stop is confirmed');
    assert.match(result.notice, /stopped/);
  }
});

test('Stop terminates a running EXOTIC worker and ignores its late completion without losing the source or checkpoint', async () => {
  const h = browserAdapter(); await h.workspace.mount(h.job, false);
  const snapshot = new Blob(['review and WCS']); h.workspace.snapshots.set(h.job.id, snapshot);
  h.workspace.active = h.job.id; h.job.state = 'running';
  const pending = h.workspace.rpc('reduce', h.job);
  const worker = h.workers[0], reply = worker.pending;
  await h.workspace.cancel(h.job.id);
  await assert.rejects(pending, /stopped/);
  worker.onmessage({ data: { id: reply.id, result: { artifacts: ['late-result'] } } });
  assert.equal(worker.terminated, true); assert.equal(h.job.state, 'cancelled');
  assert.equal(h.workspace.active, null); assert.equal(h.workspace.files.get(h.job.id), h.file);
  assert.equal(h.workspace.snapshots.get(h.job.id), snapshot);
  h.workspace.dispose();
});


test('Stop from another tab acknowledges termination only for the matching account and observation', async () => {
  const channels = new Set();
  class Channel {
    constructor(name) { this.name = name; channels.add(this); }
    postMessage(data) { for (const receiver of channels) if (receiver !== this && receiver.name === this.name) queueMicrotask(() => receiver.onmessage?.({data})); }
    close() { channels.delete(this); }
  }
  const h = browserAdapter({channel: Channel}); await h.workspace.mount(h.job, false);
  h.workspace.listenForStop(); h.workspace.active = h.job.id; h.job.state = 'running';
  assert.equal(await h.requestBrowserStop('other-account', h.job.id), false);
  assert.equal(h.workers[0].terminated, undefined);
  assert.equal(await h.requestBrowserStop('owner', h.job.id), true);
  assert.equal(h.workers[0].terminated, true); assert.equal(h.job.state, 'cancelled');
  h.workspace.dispose(); assert.equal(channels.size, 0);
});

test('an accepted cross-tab Stop waits for durable confirmation instead of reporting a missing tab', async () => {
  const channels = new Set(), timers = new Map(); let serial = 0, finish;
  const gate = new Promise(resolve => { finish = resolve; });
  class Channel {
    constructor(name) { this.name = name; channels.add(this); }
    postMessage(data) { for (const peer of channels) if (peer !== this && peer.name === this.name) queueMicrotask(() => peer.onmessage?.({ data })); }
    close() { channels.delete(this); }
  }
  const h = browserAdapter({ channel: Channel,
    timers: { setTimeout: (callback, delay) => { timers.set(++serial, { callback, delay }); return serial; }, clearTimeout: id => timers.delete(id) },
    networkOverride: async url => { if (url.endsWith('/status')) await gate; } });
  await h.workspace.mount(h.job, false); h.workspace.listenForStop();
  let confirmed = false;
  const stopping = h.requestBrowserStop('owner', h.job.id).then(result => { confirmed = result; });
  await new Promise(setImmediate);
  assert.equal(h.job.state, 'cancelled'); assert.equal(confirmed, false);
  assert.deepEqual([...timers.values()].map(timer => timer.delay), [60_000]);
  finish(); await stopping;
  assert.equal(confirmed, true); assert.equal(timers.size, 0);
  h.workspace.dispose(); assert.equal(channels.size, 0);
});

test('Stop keeps server-owned running jobs on the existing server cancellation endpoint', async () => {
  const source = readFileSync(new URL('../src/components/transit-dashboard.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  const stopObservation = async');
  const body = ts.transpileModule(source.slice(start, source.indexOf('\n  const retryObservation', start)), {}).outputText;
  const job = {id:'job',state:'running',progress:30}; const calls=[];
  const context = {jobActionBusy:false,browserView:false,mutatingJob:{current:null},removingJobs:{current:new Set()},setHiddenJobs(){},jobs:[job],
    browser:{cancelPrefetch:async()=>{},jobs:[],workspace:null,stop(){throw Error('A server run cannot be stopped in the browser');}},
    setJobAction(){},setToast(){},setJobs(){},setDeleteError(){},AbortSignal,apiErrorMessage:error=>error.message,
    fetch:async(url,init)=>{calls.push([url,init.method]);return Response.json({job:{...job,state:'cancelled'}});},
    readApiResponse:response=>response.json(),encodeURIComponent};
  vm.createContext(context);vm.runInContext(body+'\nglobalThis.stop=stopObservation;',context);
  await context.stop(job,false);assert.deepEqual(calls,[['/api/jobs/job/cancel','POST']]);
});

test('the shared image-scale setting is honored by local execution when the FITS header has no scale', async () => {
  const h = browserAdapter();
  h.workspace.rpc = async command => {
    if(command === 'image-scale')return null;
    if(command === 'reduce')return new Promise(()=>{});
    if(command === 'snapshot')return new Uint8Array([1]);
    return {};
  };
  h.workspace.mount=async()=>{};h.workspace.checkpoint=async()=>{};
  h.job.registered=false;
  await h.workspace.run(h.job,{selection:{pixel_scale:1.37}});
  assert.equal(h.job.pixelScale,1.37);assert.equal(h.job.state,'running');
  await h.workspace.cancel(h.job.id);h.workspace.dispose();
});

test('Stop cancels a source transfer before any browser job or science worker exists', async () => {
  const h = browserAdapter();
  h.workspace.jobs.clear();
  const transfer = new AbortController();h.workspace.importing.set(h.job.id,transfer);
  await h.workspace.cancel(h.job.id);
  assert.equal(transfer.signal.aborted,true);assert.equal(h.workers.length,0);
  h.workspace.dispose();
});

test('Stop publishes its later cancelled sequence before acknowledging completion', async () => {
  let release;const gate=new Promise(resolve=>{release=resolve;});let request;
  const h=browserAdapter({networkOverride:async(url,init)=>{
    if(url.endsWith('/status')){request=JSON.parse(init.body);await gate;return Response.json({accepted:true});}
  }});
  await h.workspace.mount(h.job,false);h.workspace.active=h.job.id;h.job.state='running';h.job.sequence=8;
  let acknowledged=false;const stopping=h.workspace.cancel(h.job.id).then(()=>{acknowledged=true;});
  for(let i=0;i<30&&!request;i++)await new Promise(resolve=>setImmediate(resolve));
  assert.equal(h.workers[0].terminated,true);assert.equal(acknowledged,false);
  assert.equal(request.state,'cancelled');assert.equal(request.sequence,9);
  release();await stopping;assert.equal(acknowledged,true);h.workspace.dispose();
});

test('browser EXOTIC starts with a reference warning or without any completed target check', async () => {
 for (const completed of [false, true]) {
  const h = browserAdapter({ targetCheckResult: { state: 'warning', blocking: false, message: 'The target’s core is saturated in this reference frame.' } });
  if (completed) {
    const advisory = await h.workspace.fetch('/api/jobs/job/selection/target-check', { method: 'POST', body: JSON.stringify({ reference_file: 'frame.fits', revision: 'rev', target: [1112, 1209] }) });
    assert.equal((await advisory.json()).state, 'warning');
  }
  const response = await h.workspace.fetch('/api/jobs/job/run', { method: 'POST', body: JSON.stringify({ selection: { reference_frame: 'frame.fits', target: [1112, 1209] } }) });
  assert.equal(response.status, 200);
  assert.equal(h.job.state, 'running');
  assert.equal(h.commands.some(request => request.command === 'reduce'), true);
  assert.equal(h.commands.filter(request => request.command === 'target-check').length, completed ? 1 : 0);
  h.workspace.dispose();
 }
});

test('reopening a checked target or calibrated reference reuses its exact result during other work', async () => {
  const h = browserAdapter();
  const post = (action, body) => h.workspace.fetch('/api/jobs/job/selection/' + action, { method: 'POST', body: JSON.stringify(body) });
  const base = { reference_file: 'frame.fits', revision: 'rev' };
  const target = { ...base, target: [11, 15] }, calibration = { ...base, calibrated: true };
  for (const [action, body] of [['target-check', target], ['calibrate', calibration]]) {
    const first = await post(action, body);
    assert.equal(first.status, 200);
    h.workspace.active = 'job';
    const saved = await post(action, body);
    assert.equal(saved.status, 200);
    assert.deepEqual(await saved.json(), await first.json());
    h.workspace.active = null;
    assert.equal(h.commands.filter(request => request.command === action).length, 1);
  }
  h.workspace.active = 'job';
  for (const body of [{ ...target, revision: 'new' }, { ...target, target: [11, 16] }, { ...target, reference_file: 'other.fits' }]) {
    assert.equal((await post('target-check', body)).status, 409);
  }
  h.workspace.dispose();
});

test('automatic browser target checks wait quietly for ongoing calculations without cancelling them', async () => {
  const h = browserAdapter(); h.workspace.active = 'job';
  const response = await h.workspace.fetch('/api/jobs/job/selection/target-check', { method: 'POST', body: '{}' });
  assert.equal(response.status, 409);
  assert.equal((await response.json()).retry, true);
  assert.equal(h.workers.length, 0);
  assert.equal(h.workspace.active, 'job');
  assert.equal(h.networkCalls.length, 0);
  h.workspace.dispose();
});

test('a storage failure before reduction releases the busy state and keeps the review retryable', async () => {
  const h = browserAdapter();
  let saves = 0;
  h.workspace.save = async () => { if (++saves === 3) throw Error('Storage quota exceeded'); };
  await assert.rejects(h.workspace.run(h.job, { selection: {} }), /quota/);
  assert.equal(h.workspace.active, null);
  assert.equal(h.job.state, 'ready');
  assert.equal(h.commands.some(c => c.command === 'reduce'), false);
  h.workspace.dispose();
});

test('a finished fit survives failed checkpoint storage and can sync without repeating photometry', async () => {
  const h = browserAdapter();
  await h.workspace.run(h.job, { selection: {} });
  h.workspace.save = async () => { throw Error('Storage quota exceeded'); };
  const worker = h.workers.at(-1);
  worker.onmessage({ data: { id: worker.pending.id, result: { metadata: {}, artifacts: [], quality: null } } });
  for (let i = 0; i < 30 && h.workspace.active; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.job.state, 'succeeded'); assert.match(h.job.syncError, /completed.*saving.*retry.*quota/);
  assert.equal(h.workspace.active, null); assert.ok(h.workspace.snapshots.has(h.job.id));
  h.workspace.save = async () => {};
  await h.workspace.syncResults(h.job);
  assert.equal(h.job.synced, true);
  assert.equal(h.commands.filter(c => c.command === 'reduce').length, 1);
  h.workspace.dispose();
});

test('an unreadable worker message releases every pending operation and allows restoration', async () => {
  const h = browserAdapter(); await h.workspace.mount(h.job, false);
  const pending = h.workspace.rpc('reduce', h.job);
  h.workers[0].onmessageerror({});
  await assert.rejects(pending, /response could not be read/);
  assert.equal(h.job.state, 'failed'); assert.equal(h.workspace.worker, null);
  assert.equal(h.workspace.startupTimer, null);
  h.workspace.dispose();
});

test('closing a workspace cancels its transfers and cannot resurrect a scientific worker', async () => {
  const h = browserAdapter();
  const importing = new AbortController(), plate = new AbortController();
  h.workspace.importing.set(h.job.id, importing);
  h.workspace.plateCancellations.set('job/plate:test', new Set([plate]));
  h.workspace.dispose();
  assert.equal(importing.signal.aborted, true);
  assert.equal(plate.signal.aborted, true);
  await assert.rejects(h.workspace.rpc('mount', h.job), /workspace closed/);
  await assert.rejects(h.workspace.importObservation(h.job.id), /workspace closed/);
  assert.equal(h.workers.length, 0);
  assert.equal(h.workspace.files.get(h.job.id), h.file);
});

test('Local review skips stellar spectra and the first fit installs them before execution', async () => {
  const events = [];
  const context = { postMessage() {}, Blob, pythonMock: {
    FS: { mkdirTree() {} }, globals: { set() {} },
    loadPackage(names, options) { assert.equal(options.checkIntegrity, true); events.push(...names); },
    runPython(source) { events.push(source.includes('install_phoenix_transport') ? 'spectra' : 'dispatch'); return '{}'; },
  } };
  vm.runInNewContext(readFileSync(new URL('../services/browser_runner/worker.js', import.meta.url), 'utf8') +
    '\nboot = Promise.resolve(); python = pythonMock; needsPlotting = true; globalThis.runCommand = execute;', context);
  const jobId = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa';
  for (const command of ['review', 'reduce', 'reduce']) await context.runCommand({ id: 1, command, jobId });
  assert.deepEqual(events, ['dispatch', 'bokeh', 'spectra', 'dispatch', 'dispatch']);
});

test("local file reads combine header blocks within one open stream", () => {
  const data = Uint8Array.from({ length: 70_123 }, (_, i) => (i * 17 + (i >> 9)) % 251);
  const file = new Blob([data]);
  const files = new Map([[file, data]]);
  const calls = [];
  let fail = "";
  const streamOps = {
    read(stream, buffer, offset, length, position) {
      assert.equal(this, streamOps);
      calls.push([position, length]);
      if (fail === "original" || fail === "ahead" && length > 4096) throw new DOMException("Disconnected", "NotFoundError");
      if (fail === "short" && length > 4096) return 1;
      const bytes = files.get(stream.node.contents).subarray(position, position + length);
      buffer.set(bytes, offset);
      return bytes.length;
    },
  };
  const context = { Blob, DOMException, Uint8Array, postMessage() {}, fs: {
    filesystems: { WORKERFS: { stream_ops: streamOps } },
    ErrnoError: class extends Error { constructor(errno) { super("io"); this.errno = errno; } },
  } };
  vm.runInNewContext(readFileSync(new URL('../services/browser_runner/worker.js', import.meta.url), 'utf8') +
    '\npython = { FS: fs }; protectSourceReads(); globalThis.failure = () => sourceReadFailure;', context);
  const stream = { node: { contents: file, size: file.size } };
  const check = (stream, position, length = 4096) => {
    const output = new Uint8Array(length + 14).fill(255);
    const expected = files.get(stream.node.contents).subarray(position, position + length);
    assert.equal(streamOps.read(stream, output, 7, length, position), expected.length);
    const complete = new Uint8Array(length + 14).fill(255);
    complete.set(expected, 7);
    assert.deepEqual(output, complete);
  };
  for (const position of [0, 4096, 8192, 12288, 16433, 28672, 4096]) check(stream, position);
  assert.deepEqual(calls, [[0, 32768]]);
  check(stream, 28673);
  check(stream, 65536);
  check(stream, 69632);
  assert.deepEqual(calls.slice(1), [[28673, 12288], [65536, file.size - 65536]]);
  check(stream, file.size);
  check(stream, 0, 0);
  check(stream, 0, 51200);
  assert.deepEqual(calls.slice(-3), [[file.size, 4096], [0, 0], [0, 51200]]);
  check({ node: stream.node }, 0);
  assert.deepEqual(calls.at(-1), [0, 32768]);
  check(stream, 0);
  const replacement = data.slice().reverse();
  stream.node.contents = new Blob([replacement]);
  files.set(stream.node.contents, replacement);
  check(stream, 0);
  for (fail of ["ahead", "short"]) {
    check(stream, 45000);
    assert.deepEqual(calls.slice(-2), [[45000, 12288], [45000, 4096]]);
    assert.equal(context.failure(), undefined);
  }
  fail = "original";
  assert.throws(() => check({ node: stream.node }, 0), error => error.errno === 29);
  assert.match(context.failure(), /NotFoundError: Disconnected/);
});

function browserLoader({ fetch, cache, packages = [] } = {}) {
  const bytes = new Uint8Array([1, 9, 3]);
  return crypto.subtle.digest('SHA-256', bytes).then(hash => {
    const manifest = { indexURL: '/runtime/', packages, pythonSha256: Buffer.from(hash).toString('hex'), pythonBytes:bytes.length };
    let downloads = 0, unpacked, loadedPackages;
    const events = [], scripts = [], installed = {}, globals = new Map();
    const context = { Uint8Array, TextDecoder, URL, Response, AbortController, AbortSignal, crypto, setTimeout, clearTimeout,
      postMessage: event => events.push(event), importScripts() {},
      caches: { open: async () => cache },
      fetch: fetch ?? (async url => { if (url.includes('runtime.json')) return Response.json(manifest); downloads++; return new Response(bytes); }),
      loadPyodide: async () => ({ FS: { mkdirTree() {}, filesystems: { WORKERFS: { stream_ops: { read() {} } } } },
        loadedPackages:installed, loadPackage: async (names, options) => { loadedPackages = names; for (const name of names) { installed[name]='test'; options.messageCallback(); } },
        unpackArchive: data => { unpacked = data; }, globals: { set: (key,value) => globals.set(key,value) }, runPython: code => {
          scripts.push(code);
          if (!globals.get('_preparation_only')) for (const [count,detail] of [[1,'Loading timing tables'],[2,'Starting frame registration']]) globals.get('_startup_progress')(count,detail);
        } }),
    };
    vm.createContext(context);
    vm.runInContext(readFileSync(new URL('../services/browser_runner/worker.js', import.meta.url), 'utf8') + '\nglobalThis.loader = {initialize, download};', context);
    return { ...context.loader, bytes, events, scripts, downloaded: () => downloads, unpacked: () => unpacked, packages: () => loadedPackages };
  });
}

test('Local startup reports completed steps, real loaded packages and decoded archive bytes', async () => {
  const h = await browserLoader({packages:['numpy','astropy']});
  await h.initialize('https://example.test');
  const messages=h.events.filter(event=>event.event==='progress').map(event=>event.message);
  assert.deepEqual(messages.filter(message=>message.startsWith('Preparing Local')).map(message=>Number(message.match(/· (\d+)/)[1])),[0,1,2,3,4,5,6,7,8]);
  assert.deepEqual(messages.filter(message=>message.startsWith('Loading scientific libraries')), [
    'Loading scientific libraries · 0 of 2 packages','Loading scientific libraries · 1 of 2 packages','Loading scientific libraries · 2 of 2 packages']);
  assert.ok(messages.includes('Downloading analysis files · 0 of 3 bytes'));
  assert.ok(messages.includes('Downloading analysis files · 3 of 3 bytes'));
  assert.match(h.scripts[0],/progress=_startup_progress/);
  assert.equal(h.events.some(event=>'completed' in event || 'total' in event),false,'Startup must not overwrite comparison-frame counters');
});

test('download progress counts received chunks rather than compressed Content-Length', async () => {
  const counts=[];
  const h=await browserLoader({fetch:async()=>new Response(new ReadableStream({start(controller){
    controller.enqueue(new Uint8Array([1,2]));controller.enqueue(new Uint8Array([3,4,5]));controller.close();
  }}),{headers:{'Content-Length':'2','Content-Encoding':'br'}})});
  assert.deepEqual(Array.from(await h.download('/asset',1000,loaded=>counts.push(loaded))),[1,2,3,4,5]);
  assert.deepEqual(counts,[0,2,5]);
});

test('a slow science download keeps its first transfer while bytes continue arriving', async () => {
  let requests = 0;
  const h = await browserLoader({fetch: async (_url, {signal}) => {
    requests++;
    let chunks = 0;
    return new Response(new ReadableStream({async pull(stream) {
      await new Promise(resolve => setTimeout(resolve, 12));
      signal.throwIfAborted();
      stream.enqueue(Uint8Array.of(++chunks));
      if (chunks === 12) stream.close();
    }}));
  }});
  assert.equal((await h.download('/asset', 80)).length, 12);
  assert.equal(requests, 1);
});

test('corrupt cached science bytes are replaced before interpreter initialization', async () => {
  let deleted = 0, saved = 0;
  const h = await browserLoader({ cache: { match: async () => new Response('corrupt'), delete: async () => { deleted++; },
    put: async () => { saved++; }, keys: async () => [] } });
  await h.initialize('https://example.test');
  assert.equal(h.downloaded(), 1); assert.equal(deleted, 1); assert.equal(saved, 1);
  assert.deepEqual(h.unpacked(), h.bytes);
});

test('monochrome workers keep only calibration libraries and review defers EXOTIC plotting', async () => {
  const packages=['numpy','scipy','astropy','pydantic','pyyaml','requests','ssl','matplotlib','pandas','pillow','bokeh','scikit-image'];
  const monochrome=await browserLoader({packages}); await monochrome.initialize('https://example.test',true,false);
  assert.deepEqual(Array.from(monochrome.packages()),[...packages.slice(0,7),'python-dateutil']);
  for(const [preparation,color] of [[true,true],[false,false]]) {
    const h=await browserLoader({packages}); await h.initialize('https://example.test',preparation,color);
    assert.deepEqual(Array.from(h.packages()),packages.filter(name=>name!=='bokeh'));
  }
});

test('disabled or failing Cache Storage does not prevent a verified science download', async () => {
  const fail = async () => { throw Error('Cache unavailable'); };
  const h = await browserLoader({ cache: { match: fail, delete: fail, put: fail, keys: fail } });
  await h.initialize('https://example.test');
  assert.equal(h.downloaded(), 1); assert.deepEqual(h.unpacked(), h.bytes);
});

test('science downloads retry temporary failures but reject missing assets and stalled response bodies', async () => {
  let calls = 0;
  const h = await browserLoader({ fetch: async () => { if (++calls === 1) return new Response('temporary', { status: 503 }); return new Response('valid'); } });
  assert.equal(new TextDecoder().decode(await h.download('/asset')), 'valid'); assert.equal(calls, 2);
  calls = 0;
  const missing = await browserLoader({ fetch: async () => { calls++; return new Response('missing', { status: 404 }); } });
  await assert.rejects(missing.download('/asset'), /Scientific files unavailable\. Reload this page\./); assert.equal(calls, 1);
  calls = 0;
  const stalled = await browserLoader({ fetch: async (_url, { signal }) => {
    calls++;
    return { ok: true, arrayBuffer: () => new Promise((_, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), { once: true });
    }) };
  } });
  await assert.rejects(stalled.download('/asset', 5), /timed out waiting for data/); assert.equal(calls, 2);
});

test('a burst of progress lines updates the run at once but refreshes the page once, then once more', async () => {
  const scheduled = new Map(); let next = 0;
  const timers = { setTimeout: (callback, delay) => { scheduled.set(++next, { callback, delay }); return next; },
    clearTimeout: id => scheduled.delete(id) };
  const h = browserAdapter({ timers, holdMount: true });
  void h.workspace.mount(h.job, false).catch(() => {});
  h.workspace.active = h.job.id;
  let refreshes = 0; h.workspace.onChange = () => { refreshes++; };
  for (let line = 1; line <= 40; line++) h.workers[0].onmessage({ data: { event: "progress", message: `Measuring frame ${line}`, progress: 30, log: `line ${line}` } });
  assert.equal(h.job.message, 'Measuring frame 40', 'Every line reaches the saved state');
  assert.match(h.job.logTail, /line 1\n[^]*line 40\n$/);
  assert.equal(refreshes, 1, 'Forty lines in one instant refresh the page once');
  const pending = [...scheduled.values()].filter(timer => timer.delay <= 250);
  assert.equal(pending.length, 1, 'One trailing refresh shows the last line');
  pending[0].callback();
  assert.equal(refreshes, 2);
  h.workspace.dispose();
});

test('a delayed hidden-tab timer cannot block later registration updates',async()=>{
  const scheduled=new Map();let serial=0;
  const h=browserAdapter({holdMount:true,timers:{
    setTimeout:(fn,ms)=>{scheduled.set(++serial,{fn,ms});return serial;},clearTimeout:id=>scheduled.delete(id)}});
  void h.workspace.mount(h.job,false).catch(()=>{});
  h.workspace.active=h.job.id;
  const updates=[];h.workspace.onChange=()=>updates.push(h.job.message);
  const frame=n=>h.workers[0].onmessage({data:{event:"progress", message:`Registered ${n} of 10 frames`}});
  frame(1);frame(2);
  const pending=h.workspace.progressNotice;
  assert.ok(scheduled.has(pending));
  h.workspace.progressNotified-=10000;
  frame(3);
  assert.deepEqual(updates,['Registered 1 of 10 frames','Registered 3 of 10 frames']);
  assert.equal(scheduled.has(pending),false);
  h.workspace.dispose();
});

test('a stalled startup is terminated, while a ready worker has no startup deadline during fitting', async () => {
  const scheduled = new Map(); let next = 0;
  const timers = { setTimeout: (callback, delay) => { scheduled.set(++next, { callback, delay }); return next; },
    clearTimeout: id => scheduled.delete(id) };
  const h = browserAdapter({ timers, holdMount: true });
  const opening = h.workspace.mount(h.job, false);
  assert.equal([...scheduled.values()][0].delay, 180_000);
  const initial = [...scheduled.keys()][0];
  h.workers[0].onmessage({data:{event:"progress",message:"Loading scientific libraries · 2 of 8 packages"}});
  const advanced = [...scheduled.keys()][0];
  assert.notEqual(advanced,initial);
  h.workers[0].onmessage({data:{event:"progress",message:"Loading scientific libraries · 2 of 8 packages"}});
  assert.equal([...scheduled.keys()][0],advanced);
  [...scheduled.values()][0].callback();
  await assert.rejects(opening, /runtime timed out.*Retry/);
  assert.equal(h.job.state, 'failed'); assert.equal(h.workers[0].terminated, true);
  assert.equal(scheduled.size, 0);
  h.workspace.dispose();
  const ready = browserAdapter({ timers });
  await ready.workspace.run(ready.job, { selection: {} });
  assert.equal(scheduled.size, 0); assert.equal(ready.job.state, 'running');
  ready.workspace.dispose();
});

test('an open, idle review loads what EXOTIC needs before Start, once, never during opening or ahead of other work', async () => {
  const scheduled = new Map(); let next = 0;
  const timers = { setTimeout: (callback, delay) => { scheduled.set(++next, { callback, delay }); return next; }, clearTimeout: id => scheduled.delete(id) };
  const idle = () => [...scheduled.entries()].filter(([, timer]) => timer.delay === 4000);
  const h = browserAdapter({ timers });
  const sent = () => h.commands.filter(message => message.command === 'prepare-reduce').length;
  await h.workspace.mount(h.job); await Promise.resolve();
  assert.equal(idle().length, 0, 'Opening an observation schedules nothing');
  //review request schedules load for quiet time
  await h.workspace.fetch(`/api/jobs/${h.job.id}/review`);
  assert.equal(idle().length, 1);
  //interpreter busy so wait and ask again
  h.workspace.active = h.job.id;
  let [id, timer] = idle()[0]; scheduled.delete(id); timer.callback();
  assert.equal(sent(), 0); assert.equal(idle().length, 1);
  h.workspace.active = null;
  [id, timer] = idle()[0]; scheduled.delete(id); timer.callback();
  assert.equal(sent(), 1);
  //later requests skip asking for interpreter again
  await h.workspace.fetch(`/api/jobs/${h.job.id}/review`);
  for (const [key, pending] of idle()) { scheduled.delete(key); pending.callback(); }
  assert.equal(sent(), 1);
  h.workspace.dispose();
});

test('a storage failure after an acknowledged handoff cannot return execution to the browser', async () => {
  const serverJob = { id: 'job', execution: null, state: 'ready' };
  const h = browserAdapter({ networkOverride: async url => url.endsWith('/execution') ? Response.json({ job: serverJob }) : undefined });
  await h.workspace.mount(h.job);
  h.workspace.save = async job => { if (job.serverMode) throw Error('Storage quota exceeded'); };
  assert.deepEqual(await h.workspace.returnToServer(h.job), serverJob);
  assert.equal(h.job.serverMode, true); assert.equal(h.workspace.worker, null);
  assert.match(h.job.syncError, /server accepted.*browser session.*quota/);
  assert.equal(h.workspace.isBusy(h.job.id), false);
  h.workspace.dispose();
});

test('a new browser attempt registers and publishes running status before its fit finishes', async () => {
  const h = browserAdapter();
  const previousAttempt = h.job.attempt;
  await h.workspace.run(h.job, { selection: {} });
  for (let i = 0; i < 30 && !h.networkCalls.some(c => c.url.endsWith('/status')); i++) await new Promise(resolve => setImmediate(resolve));
  assert.notEqual(h.job.attempt, previousAttempt);
  const registration = h.networkCalls.find(c => c.url === '/api/browser/jobs');
  assert.equal(JSON.parse(registration.init.body).attempt, h.job.attempt);
  const status = h.networkCalls.find(c => c.url.endsWith('/status'));
  assert.equal(JSON.parse(status.init.body).state, 'running');
  assert.equal(JSON.parse(status.init.body).attempt, h.job.attempt);
  assert.equal(h.workers.at(-1).pending.command, 'reduce');
  assert.equal(h.job.registered, true);
  h.workspace.dispose();
});

test('a failed fit publishes its outcome as soon as its checkpoint finishes', async () => {
  const h = browserAdapter({ holdSnapshot: true });
  const states = () => h.networkCalls.filter(c => c.url.endsWith('/status')).map(c => JSON.parse(c.init.body).state);
  try {
    const started = h.workspace.run(h.job, { selection: {} });
    for (let i = 0; i < 30 && !h.workers[0]?.snapshotPending; i++) await new Promise(setImmediate);
    const worker = h.workers[0];
    worker.onmessage({ data: { id: worker.snapshotPending.id, result: new Uint8Array([1]) } });
    await started;
    for (let i = 0; i < 30 && h.workspace.syncing.size; i++) await new Promise(setImmediate);
    worker.onmessage({ data: { id: worker.pending.id, error: 'Target lost' } });
    await new Promise(setImmediate);
    assert.deepEqual(states(), ['running']);
    assert.equal(h.workspace.isBusy(h.job.id), true);
    worker.onmessage({ data: { id: worker.snapshotPending.id, result: new Uint8Array([1]) } });
    await new Promise(setImmediate);
    assert.deepEqual(states(), ['running', 'failed']);
    assert.equal(h.workspace.isBusy(h.job.id), false);
  } finally { h.workspace.dispose(); }
});

test('inspection publishes ready before auto release even during a running heartbeat', async () => {
  for (const overlap of [null, 'queued', 'running']) {
    const reports = [];
    let releaseHeartbeat, releaseReady;
    const heartbeat = new Promise(resolve => { releaseHeartbeat = resolve; });
    const ready = new Promise(resolve => { releaseReady = resolve; });
    const h = browserAdapter({ networkOverride: async (url, init) => {
      if (!url.endsWith('/status')) return;
      const body = JSON.parse(init.body);
      reports.push(body);
      await (body.state === 'ready' ? ready : heartbeat);
      return Response.json({ accepted: true });
    } });
    try {
      if (overlap) {
        Object.assign(h.job, {state: overlap, progress: overlap === 'queued' ? 0 : 16});
        void h.workspace.syncStatus(h.job);
        await new Promise(setImmediate);
      }
      await h.workspace.inspect(h.job);
      assert.equal(h.job.state, 'ready');
      releaseHeartbeat();
      await new Promise(setImmediate);
      assert.deepEqual(reports.map(r => r.state), overlap ? [overlap, 'ready'] : ['ready']);
      assert.equal(reports.at(-1).sequence, overlap ? 2 : 1);
      assert.equal(reports.at(-1).progress, 18);
      assert.equal(reports.at(-1).frameCount, 45);
      assert.equal(h.workspace.isBusy(h.job.id), false);
      assert.equal(h.workspace.canRelease(h.job.id), false);
      let notified = false;
      h.workspace.onChange = () => { notified = true; };
      releaseReady();
      await new Promise(setImmediate);
      assert.equal(notified, true);
      assert.equal(h.workspace.canRelease(h.job.id), true);
      assert.equal(h.workspace.heartbeatDue(h.job), false);
    } finally { releaseHeartbeat(); releaseReady(); h.workspace.dispose(); }
  }
});

test('a delayed inspection update cannot revive a cancelled or replaced review', async () => {
  for (const change of [{ state: 'cancelled' }, { attempt: 'next', sequence: 0 }, { state: 'running', progress: 19 }]) {
    const blocked = Promise.withResolvers();
    let reports = 0;
    const h = browserAdapter({ networkOverride: async url => {
      if (!url.endsWith('/status')) return;
      reports++;
      await blocked.promise;
      return Response.json({ accepted: false, sequence: 7 });
    } });
    try {
      Object.assign(h.job, {state: 'running', progress: 16});
      const reporting = h.workspace.syncStatus(h.job);
      await new Promise(setImmediate);
      await h.workspace.inspect(h.job);
      Object.assign(h.job, change);
      blocked.resolve();
      await reporting;
      await new Promise(setImmediate);
      assert.equal(reports, 1);
      if (change.attempt) assert.equal(h.job.sequence, 0);
    } finally { blocked.resolve(); h.workspace.dispose(); }
  }
});

test('a refused review status leaves inspection available for retry without holding the worker', async () => {
  const h = browserAdapter({ networkOverride: async url => url.endsWith('/status')
    ? Response.json({ error: 'Account offline' }, { status: 503 }) : undefined });
  try {
    await h.workspace.inspect(h.job);
    await new Promise(setImmediate);
    assert.equal(h.job.state, 'ready');
    assert.match(h.job.syncError, /offline/i);
    assert.equal(h.workspace.canRelease(h.job.id), true);
    assert.equal(h.workspace.heartbeatDue(h.job), true);
  } finally { h.workspace.dispose(); }
});

test('only acknowledged idle statuses share a minute between browser heartbeats', async () => {
  let tick, now = 0, reply = 503;
  const reports = [];
  const h = browserAdapter({ timers: { setTimeout, clearTimeout, setInterval: callback => { tick = callback; return 1; }, clearInterval() {},
    Date: class extends Date { static now() { return now; } } },
    networkOverride: async (url, init) => {
      if (!url.endsWith('/status')) return;
      reports.push(JSON.parse(init.body));
      if (reply === 503) return Response.json({ error: 'Offline' }, { status: 503 });
      return Response.json({ accepted: reply === 200 });
    } });
  h.useSavedRecords([{ id: h.job.id, userId: 'owner', job: h.job, file: h.file }]);
  await h.workspace.initialize();
  const job = h.workspace.jobs.get(h.job.id);
  const advance = async () => {
    now += 10_000;
    tick();
    for (let i = 0; i < 30 && h.workspace.syncing.size; i++) await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.workspace.syncing.size, 0);
  };
  try {
    await advance();
    reply = 409;
    await advance();
    reply = 200;
    await advance();
    assert.equal(reports.length, 3);
    for (let i = 0; i < 5; i++) await advance();
    assert.equal(reports.length, 3);
    assert.equal(job.sequence, 3);
    await advance();
    assert.equal(reports.length, 4);
    Object.assign(job, { state: 'failed', error: 'Target lost' });
    await advance();
    await advance();
    assert.equal(reports.length, 5);
    job.error = 'Target unavailable';
    await advance();
    job.attempt = 'next';
    await advance();
    assert.equal(reports.at(-2).error, 'Target unavailable');
    assert.equal(reports.at(-1).attempt, 'next');
    job.state = 'running';
    await advance();
    await advance();
    assert.deepEqual(reports.slice(4).map(row => row.state), ['failed', 'failed', 'failed', 'running', 'running']);
  } finally { h.workspace.dispose(); }
});

test('the heartbeat retries an unregistered running attempt after an account outage', async () => {
  let tick, sessions = 0;
  const h = browserAdapter({ timers: { setTimeout, clearTimeout, setInterval: callback => { tick = callback; return 1; }, clearInterval() {} },
    networkOverride: async url => { if (url === '/api/browser/session' && ++sessions === 1) throw Error('Account offline'); } });
  h.job.registered = false;
  h.useSavedRecords([{ id: h.job.id, userId: 'owner', job: h.job, file: h.file }]);
  await h.workspace.initialize();
  const job = h.workspace.jobs.get(h.job.id);
  await h.workspace.run(job, { selection: {} });
  for (let i = 0; i < 30 && h.workspace.syncing.size; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(job.registered, false); assert.match(job.syncError, /offline/);
  tick();
  for (let i = 0; i < 30 && !h.networkCalls.some(c => c.url.endsWith('/status')); i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(job.registered, true);
  assert.equal(JSON.parse(h.networkCalls.find(c => c.url.endsWith('/status')).init.body).state, 'running');
  assert.equal(h.workers.at(-1).pending.command, 'reduce');
  h.workspace.dispose();
});

test('reloading a retired runtime resumes only the selected unfinished inspection from saved originals', async () => {
  const silentStop = { error: 'The browser science worker stopped. Retry to restore the observation.' };
  for (const changes of [{}, silentStop, { progress: 25 }, { artifacts: [{ kind: 'plot', path: 'output/plot.png' }] },
    { serverMode: true }, { originalsReleased: '2026-10-30' }, { error: 'Invalid FITS header' }, { id: 'another-observation' }]) {
    const h = browserAdapter({ timers: { setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {} } });
    h.workspace.observationId = 'job';
    const saved = { ...h.job, progress: 1, state: 'failed', error: 'Scientific files unavailable. Reload this page.', ...changes };
    const directory = { files: ['saved-original-frame'], descriptor: { kind: 'liverpool-directory' } };
    h.useSavedRecords([{ id: saved.id, userId: 'owner', job: saved, directory }]);
    await h.workspace.initialize();
    if (saved.id === 'job') {
      const restored = h.workspace.jobs.get('job');
      const recover = Object.keys(changes).length === 0 || changes === silentStop;
      assert.equal(restored.state, recover ? 'queued' : 'failed');
      assert.equal(restored.pendingInspection, recover ? true : undefined);
      assert.equal(h.workspace.directories.get('job'), directory);
      assert.equal(restored.attempt, saved.attempt);
      let inspections = 0; h.workspace.inspect = async () => { inspections++; };
      h.workspace.startStaged(restored);
      assert.equal(inspections, recover ? 1 : 0);
    } else assert.equal(h.workspace.jobs.has(saved.id), false);
    assert.equal(h.commands.length, 0, 'Opening must never start an EXOTIC reduction');
    h.workspace.dispose();
  }
});


test('Local review matches in an isolated worker, serves frame requests throughout and never uploads a reference', async () => {
  const context = {reference_file:'a.fits', revision:'rev', planet_name:'WASP-12 b'};
  const url = '/api/jobs/job/selection/solve';
  for (const outcome of ['succeeded','idle','abort']) {
    const h = browserAdapter({networkOverride:async (path, init) => path.includes('/solve?') && init.method === 'GET'
      ? Response.json({state:'idle',configured:true}) : undefined});
    const rpc = h.workspace.rpc.bind(h.workspace);
    let adopted = 0;
    h.workspace.rpc = (cmd, job, body) => {
      if (cmd === 'solve-copy') return Promise.resolve({image:new Uint8Array(2880), header:'header'});
      if (cmd === 'solve-adopt') {
        adopted++; assert.equal(body.status_only,true); return Promise.resolve({...body.solution, reference_status_only:true});
      }
      if (cmd === 'solve') return Promise.resolve({...context, state:adopted ? 'succeeded' : 'idle',configured:true});
      return rpc(cmd, job, body);
    };
    await h.workspace.fetch(url + '?' + new URLSearchParams({...context,background:'true'}));
    const early = new AbortController();
    const post = h.workspace.fetch(url,{method:'POST',body:JSON.stringify({...context,background:true}),signal:early.signal});
    for (let i=0; i<30 && !h.workers.some(w=>w.pending?.command==='solve-copy-match'); i++) await new Promise(setImmediate);
    const isolated = h.workers.find(w => w.pending?.command==='solve-copy-match');
    assert.ok(isolated);
    assert.equal(h.workspace.active,null);
    assert.equal((await h.workspace.fetch('/api/jobs/job/frames/1?view=uploaded&resolution=preview')).status,200);
    assert.ok(h.commands.some(c=>c.command==='frame' && c.worker!==h.workers.indexOf(isolated)));
    if (outcome === 'abort') early.abort();
    else isolated.onmessage({data:{id:1,result:{...context,state:outcome,solver:'gaia-pattern'}}});
    const response = await post;
    assert.equal(response.ok,outcome!=='abort');
    assert.equal(adopted,outcome==='succeeded'?1:0);
    assert.equal(isolated.terminated,true);
    assert.equal(h.networkCalls.filter(c=>c.url.includes('/solve?') && c.init.method==='POST').length,0);
    if (outcome === 'succeeded') {
      const checks=h.networkCalls.filter(call=>call.url.includes('/solve?')).length;
      const full=await (await h.workspace.fetch(url+'?'+new URLSearchParams(context))).json();
      assert.equal(full.state,'succeeded');
      assert.equal(full.reference_status_only,undefined);
      assert.equal(h.networkCalls.filter(call=>call.url.includes('/solve?')).length,checks);
      const calibration = { method: 'POST', body: JSON.stringify({ ...context, calibrated: true }) };
      await h.workspace.fetch('/api/jobs/job/selection/calibrate', calibration);
      const previous = h.workspace.rpc;
      const calls = [];
      h.workspace.rpc = (command, ...args) => { calls.push(command); return previous(command, ...args); };
      h.workspace.cache.set('job/selection/suggestions:{}', { state: 'succeeded' });
      h.workspace.cache.set('other/selection/suggestions:{}', { state: 'succeeded' });
      const saved = await h.workspace.fetch('/api/jobs/job/review', { method: 'PATCH',
        body: JSON.stringify({ revision: 'rev', excluded_frames: ['b.fits'] }) });
      assert.ok(saved.ok);
      assert.equal(h.workspace.cache.has('job/selection/suggestions:{}'), false);
      assert.equal(h.workspace.cache.has('other/selection/suggestions:{}'), true);
      assert.deepEqual(await (await h.workspace.fetch(url+'?'+new URLSearchParams(context))).json(), full);
      await h.workspace.fetch('/api/jobs/job/selection/calibrate', calibration);
      assert.deepEqual(calls, ['review','snapshot']);
      assert.equal(h.networkCalls.filter(call=>call.url.includes('/solve?')).length,checks);
    }
    if (outcome === 'idle') {
      const foreground=h.workspace.fetch(url,{method:'POST',body:JSON.stringify(context)});
      await h.waitForSolve();
      assert.equal(h.commands.filter(c=>c.command==='solve-local').length,0);
      h.releaseSolve(); assert.ok((await foreground).ok);
    }
    h.workspace.dispose();
  }
});

test('idle review uses installed assistance after the local match is exhausted and keeps the frame viewer available', async () => {
  const url = '/api/jobs/job/selection/solve';
  const context = { reference_file: 'a.fits', revision: 'rev', planet_name: 'WASP-12 b' };
  const h = browserAdapter({ networkOverride: async (path, init) => path.includes('/solve?') && init.method === 'GET'
    ? Response.json({ state: 'idle', configured: true, astap_configured: true }) : undefined });
  const rpc = h.workspace.rpc.bind(h.workspace);
  h.workspace.rpc = (cmd, job, body) => {
    if (cmd === 'solve-copy') return Promise.resolve({ image: new Uint8Array(2880), header: 'header' });
    if (cmd === 'solve') return Promise.resolve({ ...context, state: 'idle', configured: true });
    return rpc(cmd, job, body);
  };
  await h.workspace.fetch(url + '?' + new URLSearchParams({ ...context, background: 'true' }));
  const early = h.workspace.fetch(url, { method: 'POST', body: JSON.stringify({ ...context, background: true }) });
  for (let i = 0; i < 30 && !h.workers.some(w => w.pending?.command === 'solve-copy-match'); i++) await new Promise(setImmediate);
  h.workers.find(w => w.pending?.command === 'solve-copy-match').onmessage({ data: { id: 1, result: { state: 'idle' } } });
  assert.ok((await early).ok);
  assert.equal(h.networkCalls.filter(c => c.url.includes('/solve?') && c.init.method === 'POST').length, 0);
  const pending = h.workspace.fetch(url, { method: 'POST', body: JSON.stringify({ ...context, background: true, review_idle: true }) });
  await h.waitForSolve();
  assert.equal(h.workspace.active, null);
  assert.equal((await h.workspace.fetch('/api/jobs/job/frames/1?view=uploaded&resolution=preview')).status, 200);
  assert.equal(h.commands.filter(c => c.command === 'solve-copy-match').length, 1);
  assert.equal(h.commands.filter(c => c.command === 'solve-local').length, 0);
  assert.equal(h.networkCalls.filter(c => c.url.includes('/solve?') && c.init.method === 'POST').length, 1);
  h.releaseSolve();
  assert.ok((await pending).ok);
  h.workspace.dispose();
});

test('a previously completed installed solve returned on start is adopted with catalog guides before reuse', async () => {
  const context = { reference_file: 'a.fits', revision: 'rev', planet_name: 'WASP-12 b' };
  const cachedWcs = { ...context, state: 'succeeded', solver: 'astap', wcs_sha256: 'saved' };
  const guides = [{ kind: 'catalog-target', pixel: [42, 24] }];
  const h = browserAdapter({ networkOverride: async (path, init) => path.includes('/solve?')
    ? Response.json(init.method === 'POST' ? cachedWcs : { state: 'idle', configured: true }) : undefined });
  const rpc = h.workspace.rpc.bind(h.workspace);
  let adopted = 0;
  h.workspace.rpc = (command, job, body) => {
    if (command !== 'solve-adopt') return rpc(command, job, body);
    adopted++;
    assert.equal(body.status_only, false);
    assert.equal(body.solution.wcs_sha256, 'saved');
    return Promise.resolve({ ...body.solution, markers: guides });
  };
  const url = '/api/jobs/job/selection/solve';
  const start = await h.workspace.fetch(url, { method: 'POST', body: JSON.stringify({ ...context, solver: 'astap' }) });
  assert.deepEqual((await start.json()).markers, guides);
  const status = await h.workspace.fetch(url + '?' + new URLSearchParams(context));
  assert.deepEqual((await status.json()).markers, guides);
  assert.equal(adopted, 1);
  h.workspace.dispose();
});

test('SOAR Auto verifies cached field matches locally and preserves manual detector choices', async () => {
  const context = { reference_file: 'science/noirlab-' + 'a'.repeat(32) + '.fits.fz', revision: 'rev', planet_name: 'WASP-5 b' };
  const saved = { ...context, state: 'succeeded', solver: 'gaia-pattern', wcs_sha256: 'original', markers: [] };
  const h = browserAdapter({ networkOverride: async path => {
    if (!path.includes('/solve?')) return;
    assert.equal(path.includes('automatic_soi'), false);
    return Response.json(saved);
  } });
  h.job.sourceName = 'NOIRLab-wasp-2008-10-21.zip';
  h.job.telescope = 'SOAR 4.1 m';
  const rpc = h.workspace.rpc.bind(h.workspace);
  const requests = [];
  h.workspace.rpc = (command, job, body) => {
    if (command !== 'solve-adopt') return rpc(command, job, body);
    requests.push(body.automatic_soi);
    assert.equal(body.solution.wcs_sha256, 'original');
    assert.equal(body.automatic_ioo, undefined);
    return Promise.resolve(body.automatic_soi ? { ...saved, automatic_soi: true, soi_validation_version: 1,
      wcs_sha256: 'corrected', superseded_wcs_sha256: 'original', markers: [{kind: 'catalog-target', pixel: [305, 1810]}] } : { ...saved });
  };
  const url = '/api/jobs/job/selection/solve?' + new URLSearchParams(context);
  const manual = () => h.workspace.fetch(url).then(response => response.json());
  const automatic = () => h.workspace.fetch(url + '&automatic_soi=true').then(response => response.json());
  assert.equal((await manual()).wcs_sha256, 'original');
  assert.deepEqual((await automatic()).markers[0].pixel, [305, 1810]);
  assert.equal((await automatic()).wcs_sha256, 'corrected');
  assert.equal((await manual()).wcs_sha256, 'original');
  h.job.telescope = 'CTIO 1.0 m';
  assert.equal((await automatic()).wcs_sha256, 'original');
  h.job.telescope = 'SOAR 4.1 m';
  h.job.sourceName = 'uploaded.zip';
  assert.equal((await automatic()).wcs_sha256, 'original');
  assert.deepEqual(requests, [undefined, true, undefined]);
  h.workspace.dispose();
});

test('Liverpool Auto checks cached ASTAP guides locally and keeps manual guides separate', async () => {
  const context = { reference_file: 'science/frame.fits', revision: 'rev', planet_name: 'TRAPPIST-1 f' };
  const saved = { ...context, state: 'succeeded', solver: 'astap', wcs_sha256: 'original' };
  const h = browserAdapter({ networkOverride: async path => {
    if (!path.includes('/solve?')) return;
    assert.equal(path.includes('automatic_ioo'), false);
    return Response.json(saved);
  } });
  h.job.sourceName = 'Liverpool-night.zip';
  const rpc = h.workspace.rpc.bind(h.workspace);
  const requests = [];
  h.workspace.rpc = (command, job, body) => {
    if (command !== 'solve-adopt') return rpc(command, job, body);
    requests.push(body.automatic_ioo);
    assert.equal(body.solution.wcs_sha256, 'original');
    return Promise.resolve(body.automatic_ioo ? { ...saved, automatic_ioo: true, solver: 'gaia-pattern',
      ioo_validation_version: 1, superseded_target: [1124, 879], wcs_sha256: 'corrected' } : { ...saved });
  };
  const url = '/api/jobs/job/selection/solve?' + new URLSearchParams(context);
  const manual = () => h.workspace.fetch(url).then(response => response.json());
  const automatic = () => h.workspace.fetch(url + '&automatic_ioo=true').then(response => response.json());
  assert.equal((await manual()).wcs_sha256, 'original');
  assert.deepEqual((await automatic()).superseded_target, [1124, 879]);
  assert.equal((await automatic()).wcs_sha256, 'corrected');
  assert.equal((await manual()).wcs_sha256, 'original');
  assert.deepEqual(requests, [undefined, true, undefined]);
  h.workspace.dispose();
});

test('idle automatic LCO header previews defer chart lookup and retain browser recovery after failed assistance', async () => {
  const url = '/api/jobs/job/selection/solve';
  const ref = { reference_file: 'science/coj1m003-fa19-20240202-0001-e91.fits.fz', revision: 'rev', planet_name: 'WASP-1 b' };
  for (const [sourceName, automatic, native, direct] of [
    ['LCO-WASP-1.zip', true, true, true], ['observation.zip', true, true, false],
    ['LCO-WASP-1.zip', false, true, false], ['LCO-WASP-1.zip', true, false, false],
  ]) {
    const h = browserAdapter({ networkOverride: async (path, init) => path.includes('/solve?')
      ? Response.json({ state: init.method === 'GET' ? 'idle' : 'failed', configured: true, astap_configured: native }) : undefined });
    h.job.sourceName = sourceName;
    const rpc = h.workspace.rpc.bind(h.workspace);
    let deferred = false, matched = 0, warm = false;
    h.workspace.rpc = (cmd, job, body) => {
      if (cmd === 'solve') {
        deferred = body.defer_header_guides === true;
        warm = body.warm_comparisons === true;
        return Promise.resolve({ state: 'succeeded', solver: 'header', reference_status_only: deferred });
      }
      if (cmd === 'solve-copy') return Promise.resolve({ image: new Uint8Array(2880), header: 'header' });
      if (cmd === 'solve-local') {
        matched++;
        return Promise.resolve({ state: 'succeeded', solver: 'gaia-pattern' });
      }
      return rpc(cmd, job, body);
    };
    let local = 0;
    h.workspace.matchInWorker = async () => { local++; return { state: 'idle' }; };
    const request = { ...ref, automatic_lco: automatic, warm_comparisons: automatic };
    await h.workspace.fetch(url + '?' + new URLSearchParams(request));
    assert.equal(deferred, direct);
    assert.equal(warm, automatic && sourceName.startsWith("LCO-"));
    const post = extra => h.workspace.fetch(url, { method: 'POST', body: JSON.stringify({ ...request, ...extra }) });
    const early = await (await post({ background: true, review_idle: true })).json();
    assert.equal(local, direct ? 0 : 1);
    const uploads = () => h.networkCalls.filter(call => call.url.includes('/solve?') && call.init.method === 'POST');
    assert.equal(uploads().length, native ? 1 : 0);
    if (direct) {
      assert.equal(early.state, 'failed');
      assert.equal((await (await post({})).json()).solver, 'gaia-pattern');
      assert.equal(matched, 1);
      assert.equal(uploads().length, 1);
    }
    h.workspace.dispose();
  }
});

test('header-only previews use an available installed solver without waiting for browser matching', async () => {
  for (const [solver,native,localMatches] of [['header',true,0],['header',false,1],['gaia-pattern',true,1]]) {
    const h=browserAdapter({networkOverride:async(url,init)=>url.includes('/solve?')&&init.method==='GET'
      ?Response.json({state:'idle',configured:true,astap_configured:native,local_astrometry_configured:false}):undefined});
    const rpc=h.workspace.rpc.bind(h.workspace);
    h.workspace.rpc=(command,job,body)=>command==='solve'?Promise.resolve({state:'succeeded',solver,configured:true}):rpc(command,job,body);
    const context={reference_file:'frame.fits',revision:'rev',planet_name:'HIP 65 A b'};
    const preview=await (await h.workspace.fetch('/api/jobs/job/selection/solve?'+new URLSearchParams(context))).json();
    assert.equal(preview.solver,solver);
    const pending=h.workspace.fetch('/api/jobs/job/selection/solve',{method:'POST',body:JSON.stringify(context)});
    await h.waitForSolve();
    assert.equal(h.commands.filter(c=>c.command==='solve-local').length,localMatches);
    const assisted=h.networkCalls.find(c=>c.url.includes('/solve?')&&c.init.method==='POST');
    assert.equal(assisted.init.headers['Content-Type'],'application/fits');
    assert.equal(h.job.state,'ready');
    h.releaseSolve();assert.equal((await pending).status,200);
    h.workspace.dispose();
  }
});

function releaseHarness() {
  const exports = {}, removed = [], sourcesOnly = [], messages = [], blocked = new Set(), failRemoval = new Set(), records = {}, states = {};
  const key = id => createHash('sha256').update(`owner:${id}`).digest('hex');
  const source = ts.transpileModule(readFileSync(new URL('../services/browser_runner/client.ts', import.meta.url), 'utf8'),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  const store = name => name === 'observations' ? records : states;
  vm.runInNewContext(source + '\nexports.useStorage = (read, open) => { stored = read; database = open; };', { exports, require: name => ({
    '@/lib/jobs': { serializeQuality },
    '@/lib/api-response': { apiErrorMessage: error => String(error.message), readApiResponse: async () => ({}), ApiResponseError },
    '@/lib/browser-reference-image': {}, '@/lib/observation-review-draft': {}, '@/lib/browser-archive-limit': {}, '@/lib/client-log': { reportClientProblem(problem) { (globalThis.clientProblems ??= []).push(problem); }, watchUncaughtProblems() {}, reloadForUpdateOnce() { globalThis.pageReloads = (globalThis.pageReloads ?? 0) + 1; return true; } },
    '@/lib/browser-disk-storage': { browserDiskAvailable: () => true,
      localStorageKey: async (user, job) => createHash('sha256').update(`${user}:${job}`).digest('hex'),
      removeLocalSources: async storageKey => { sourcesOnly.push(storageKey); },
      removeLocalObservation: async storageKey => { if (failRemoval.delete(storageKey)) throw new Error('Storage busy'); removed.push(storageKey); } },
    '@/lib/aavso-receipt': { receiptUrl },
  })[name], BroadcastChannel: class { constructor(name) { this.name = name; } postMessage(data) { messages.push({ channel: this.name, ...data }); } close() {} },
    navigator: { locks: { request: async (name, options, callback) => callback(blocked.has(name) ? null : { name, mode: options.mode }) } },
    indexedDB: {}, crypto: globalThis.crypto, structuredClone, queueMicrotask, setTimeout, clearTimeout, URL, Response, location: { origin: 'https://example.test' } });
  exports.useStorage(async (_mode, operation, name = 'observations') => operation({ get: id => store(name)[id] }), async () => ({ close() {}, transaction() {
    const transaction = { objectStore: name => ({ put: value => { store(name)[value.id] = value; }, delete: id => { delete store(name)[id]; } }) };
    queueMicrotask(() => transaction.oncomplete()); return transaction;
  } }));
  const local = (id, changes = {}) => {
    const job = { id, state: 'succeeded', synced: true, sourceName: 'frames.zip', storageKey: key(id), artifacts: [{ kind: 'plot', path: 'output/plot.png' }], ...changes };
    records[id] = { id, userId: 'owner', job, directory: { key: key(id), files: [] }, snapshot: 'snapshot' };
    states[id] = { id, userId: 'owner', job, snapshot: 'snapshot' };
  };
  return { release: exports.releaseSubmittedOriginals, removed, sourcesOnly, messages, blocked, failRemoval, records, states, key, local };
}

test('a finished result the account holds keeps no local files, submitted or not; reports, unfinished and open observations are spared', async () => {
  const h = releaseHarness();
  for (const id of ['submitted', 'uncertain', 'foreign', 'open', 'busy']) h.local(id);
  h.local('report', { sourceName: 'report.txt' }); h.local('local-ready', { state: 'ready' }); h.local('server', { serverMode: true, state: 'ready' });
  h.states['download:owner:submitted'] = { id: 'download:owner:submitted' };
  h.blocked.add('exoplanet-browser:owner:open'); h.failRemoval.add(h.key('busy'));
  const confirmed = id => ({ id, state: 'succeeded', submission: { state: 'submitted', receiptUrl: 'https://apps.aavso.org/exosite/g/123/' } });
  const jobs = [confirmed('submitted'), { id: 'uncertain', state: 'succeeded', submission: { state: 'uncertain' } },
    { id: 'foreign', state: 'succeeded', submission: { state: 'submitted', receiptUrl: 'https://example.com/exosite/g/123/' } },
    confirmed('report'), confirmed('local-ready'), confirmed('server'), confirmed('open'), confirmed('busy'), confirmed('server-only')];
  await h.release('owner', jobs);
  assert.deepEqual(h.removed.sort(), [h.key('submitted'), h.key('server'), h.key('uncertain'), h.key('foreign')].sort());
  const saved = h.records.submitted;
  assert.equal(saved.directory, undefined); assert.equal(saved.snapshot, 'snapshot');
  assert.ok(Date.parse(saved.job.originalsReleased)); assert.deepEqual(saved.job.artifacts, [{ kind: 'plot', path: 'output/plot.png' }]);
  assert.equal(saved.job.accountResults, true, 'Results are read from the account once the local files are gone');
  assert.equal(h.records.server.job.accountResults, undefined); assert.deepEqual(h.sourcesOnly, []);
  assert.equal(h.states.submitted.job.originalsReleased, saved.job.originalsReleased); assert.equal(h.states.submitted.snapshot, 'snapshot');
  assert.equal(h.states['download:owner:submitted'], undefined, 'An unfinished frame transfer is released with its originals');
  for (const id of ['report', 'local-ready', 'open']) {
    assert.ok(h.records[id].directory, id); assert.equal(h.states[id].job.originalsReleased, undefined, id);
  }
  assert.ok(h.states.busy.job.originalsReleased, 'The reference is released before its files');
  assert.deepEqual(h.messages.map(message => message.id).sort(), ['foreign', 'server', 'submitted', 'uncertain']);
  assert.ok(h.messages.every(message => message.channel === 'exoplanet-browser-control:owner' && message.type === 'changed'));
  //retry closed tab or busy file system
  h.blocked.clear(); h.removed.length = 0;
  await h.release('owner', jobs);
  assert.deepEqual(h.removed.sort(), [h.key('open'), h.key('busy')].sort());
  h.removed.length = 0; await h.release('owner', jobs);
  assert.deepEqual(h.removed, []);
});

test('a night checked while queued is still released once it finishes in the same tab', async () => {
  const h = releaseHarness();
  h.local('queued', { state: 'ready', synced: false });
  await h.release('owner', [{ id: 'queued', state: 'ready' }]);
  assert.deepEqual(h.removed, [], 'Frames of a night still to run stay');
  Object.assign(h.records.queued.job, { state: 'succeeded', synced: true });
  await h.release('owner', [{ id: 'queued', state: 'succeeded', execution: { kind: 'local' } }]);
  assert.deepEqual(h.removed, [h.key('queued')]);
});

function sweepHarness({ account, owner = 'owner', now = Date.now() }) {
  const exports = {}, removed = [], messages = [], blocked = new Set(), records = {}, states = {}, deletedCaches = [];
  const key = id => createHash('sha256').update(`owner:${id}`).digest('hex');
  const source = ts.transpileModule(readFileSync(new URL('../services/browser_runner/client.ts', import.meta.url), 'utf8'),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  const store = name => name === 'observations' ? records : states;
  const objectStore = name => ({ get: id => store(name)[id], getAll: () => Object.values(store(name)),
    put: value => { store(name)[value.id] = value; }, delete: id => { delete store(name)[id]; } });
  vm.runInNewContext(source + '\nexports.useStorage = (read, open) => { stored = read; database = open; };', { exports, require: name => ({
    '@/lib/jobs': { serializeQuality },
    '@/lib/api-response': { apiErrorMessage: error => String(error.message), readApiResponse: async () => ({}), ApiResponseError },
    '@/lib/browser-reference-image': {}, '@/lib/observation-review-draft': {}, '@/lib/browser-archive-limit': {},
    '@/lib/client-log': { reportClientProblem() {}, watchUncaughtProblems() {}, reloadForUpdateOnce() { return false; } },
    '@/lib/browser-disk-storage': { browserDiskAvailable: () => true, localFolderNewest: async () => 0,
      localStorageKey: async (user, job) => createHash('sha256').update(`${user}:${job}`).digest('hex'),
      removeLocalSources: async () => {}, removeLocalObservation: async storageKey => { removed.push(storageKey); },
      removeUnreferencedObservations: async () => [] },
    '@/lib/browser-storage-plan': storagePlan, '@/lib/frame-preview-storage': { purgeFramePreviews: async () => {} },
    '@/lib/aavso-receipt': { receiptUrl },
  })[name], BroadcastChannel: class { constructor(name) { this.name = name; } postMessage(data) { messages.push({ channel: this.name, ...data }); } close() {} },
    navigator: { locks: { request: async (name, options, callback) => callback(blocked.has(name) ? null : { name, mode: options.mode }) },
      storage: { estimate: async () => ({ usage: 1e9, quota: 1e11 }) } },
    caches: { keys: async () => ['exoplanet-science-v1', 'exoplanet-science-v2', 'exoplanet-asteroid-fields-v1', 'other-site'], delete: async name => { deletedCaches.push(name); return true; } },
    fetch: async url => { assert.equal(url, '/api/jobs?snapshot=1'); return Response.json({ owner: account.owner ?? owner, jobs: account.jobs }); },
    AbortSignal, Blob, indexedDB: {}, crypto: globalThis.crypto, structuredClone, queueMicrotask, setTimeout, clearTimeout, URL, Response, location: { origin: 'https://example.test' } });
  exports.useStorage(async (_mode, operation, name = 'observations') => operation(objectStore(name)), async () => ({ close() {}, transaction() {
    const transaction = { objectStore };
    queueMicrotask(() => transaction.oncomplete()); return transaction;
  } }));
  const local = (id, changes = {}, user = owner) => {
    const job = { id, state: 'ready', registered: true, sourceName: 'frames.zip', storageKey: key(id), updatedAt: new Date(now - 60_000).toISOString(), ...changes };
    records[id] = { id, userId: user, job, directory: { key: key(id), files: [] }, snapshot: 'snapshot' };
    states[id] = { id, userId: user, job, snapshot: 'snapshot' };
  };
  return { sweep: exports.sweepBrowserStorage, removed, messages, blocked, records, states, key, local, deletedCaches };
}

test('the storage sweep clears deleted, ended, moved and long idle copies but never unsaved results or open observations', async () => {
  const now = Date.now(), ago = minutes => new Date(now - minutes * 60_000).toISOString();
  const h = sweepHarness({ now, account: { jobs: [
    { id: 'failed', state: 'failed' }, { id: 'elsewhere', state: 'succeeded' }, { id: 'waiting', state: 'ready' }, { id: 'unsaved', state: 'succeeded' },
    { id: 'open', state: 'failed' }, { id: 'held', state: 'succeeded' }, { id: 'retry', state: 'failed' }] } });
  h.local('gone', { updatedAt: ago(20) });
  h.local('failed', { state: 'failed', updatedAt: ago(120) });
  h.local('elsewhere', { state: 'queued', updatedAt: ago(20) });
  h.local('waiting', { updatedAt: ago(1) });
  h.local('unsaved', { state: 'succeeded', synced: false, updatedAt: ago(500) });
  h.local('open', { state: 'failed', updatedAt: ago(120) });
  h.local('held', { state: 'succeeded', synced: true, accountResults: true });
  h.local('retry', { state: 'failed', updatedAt: ago(120) });
  h.local('theirs', { state: 'failed', updatedAt: ago(120) }, 'someone');
  h.local('theirs-old', { state: 'running', updatedAt: ago(400) }, 'someone');
  h.states['download:owner:orphan'] = { id: 'download:owner:orphan', userId: 'owner', key: h.key('orphan'), updatedAt: now - 20 * 60_000, files: [] };
  h.states['download:owner:waiting'] = { id: 'download:owner:waiting', userId: 'owner', key: h.key('waiting'), updatedAt: now - 20 * 60_000, files: [] };
  h.states['download:owner:failed'] = { id: 'download:owner:failed', userId: 'owner', key: h.key('failed'), updatedAt: now - 20 * 60_000, files: [] };
  h.blocked.add('exoplanet-browser:owner:open');
  const report = await h.sweep('owner', new Set(['retry']));
  assert.deepEqual(Object.keys(h.records).sort(), ['held', 'open', 'retry', 'theirs', 'unsaved', 'waiting']);
  assert.deepEqual(Object.keys(h.states).sort(), ['download:owner:waiting', 'held', 'open', 'retry', 'theirs', 'unsaved', 'waiting']);
  for (const id of ['gone', 'failed', 'elsewhere', 'orphan']) assert.ok(h.removed.includes(h.key(id)), id);
  for (const id of ['waiting', 'unsaved', 'open', 'retry']) assert.ok(!h.removed.includes(h.key(id)), id);
  assert.ok(h.removed.includes(h.key('held')), 'An account-held result keeps no files');
  assert.equal(h.records.held.snapshot, undefined, 'An account-held result keeps no snapshot');
  assert.equal(h.states.held.snapshot, undefined);
  assert.equal(h.records.waiting.snapshot, 'snapshot');
  assert.deepEqual([...report.forgotten].map(entry => entry.split(' ')[0]).sort(), ['elsewher', 'failed', 'gone', 'theirs-o']);
  assert.equal(report.slimmed, 1); assert.equal(report.downloads, 1);
  assert.deepEqual([...h.deletedCaches].sort(), ['exoplanet-asteroid-fields-v1', 'exoplanet-science-v1']);
  assert.ok(h.messages.some(message => message.id === 'gone' && message.channel === 'exoplanet-browser-control:owner'));
});

test('the storage sweep forgets nothing as deleted when the account list belongs to someone else', async () => {
  const now = Date.now();
  const h = sweepHarness({ now, account: { owner: 'intruder', jobs: [] } });
  h.local('mine', { updatedAt: new Date(now - 20 * 60_000).toISOString() });
  await h.sweep('owner');
  assert.ok(h.records.mine); assert.deepEqual(h.removed, []);
});

test('an observation moved to the server leaves no copy in this browser, while one still owned by a browser is untouched', async () => {
  const h = releaseHarness();
  h.local('moved', { serverMode: true, state: 'ready' }); h.local('reviewing', { state: 'ready', synced: false });
  h.local('owned', { serverMode: true, state: 'ready' });
  await h.release('owner', [{ id: 'moved', state: 'ready', execution: null }, { id: 'reviewing', state: 'ready', execution: null },
    { id: 'owned', state: 'ready', execution: { kind: 'local', runtime: 'browser' } }]);
  assert.deepEqual(h.removed, [h.key('moved')]); assert.deepEqual(h.sourcesOnly, []);
  assert.ok(h.records.reviewing.directory); assert.ok(h.records.owned.directory);
});

test('a submitted result still uploading keeps its working files until the account has it', async () => {
  const h = releaseHarness();
  h.local('uploading', { synced: false });
  const jobs = [{ id: 'uploading', state: 'succeeded', submission: { state: 'submitted', receiptUrl: 'https://apps.aavso.org/exosite/g/123/' } }];
  await h.release('owner', jobs);
  assert.deepEqual(h.removed, []); assert.deepEqual(h.sourcesOnly, [h.key('uploading')]);
  assert.ok(h.states.uploading.job.originalsReleased); assert.equal(h.states.uploading.job.accountResults, undefined);
  Object.assign(h.states.uploading.job, { synced: true });
  await h.release('owner', jobs);
  assert.deepEqual(h.removed, [h.key('uploading')]); assert.equal(h.states.uploading.job.accountResults, true);
});

test('a released browser result opens its saved outputs without original frames and explains frame review', async () => {
  const h = browserAdapter();
  Object.assign(h.job, { state: 'succeeded', storageKey: 'b'.repeat(64), originalsReleased: '2026-10-25T00:00:00.000Z', artifacts: [{ kind: 'plot', path: 'output/plot.png' }] });
  h.workspace.files.delete(h.job.id);
  assert.equal((await h.workspace.fetch('/api/jobs/job/artifacts/output/plot.png')).status, 200);
  const mount = h.commands.find(command => command.command === 'mount');
  assert.equal(mount.resultsOnly, true); assert.equal(mount.storageKey, 'b'.repeat(64));
  assert.equal(mount.file, undefined); assert.equal(mount.directoryFiles, undefined);
  for (const path of ['/api/jobs/job/frames/0', '/api/jobs/job/chart?planet_name=b', '/api/jobs/job/selection/solve', '/api/jobs/job/retry']) {
    const response = await h.workspace.fetch(path, path.endsWith('retry') ? { method: 'POST' } : undefined);
    assert.equal(response.status, 410, path); assert.match((await response.json()).error, /saved to your account, so its original frames were removed/);
  }
  assert.equal((await h.workspace.fetch('/api/jobs/job/review')).status, 200);
  await assert.rejects(h.workspace.mount(h.job, true), /original frames were removed/);
  assert.equal(h.commands.filter(command => command.command === 'mount').length, 1);
  h.workspace.dispose();
});

test('the browser worker mounts released results from disk storage without original inputs', async () => {
  const posted = [], mounts = [], checkpoints = [];
  const python = { FS: { mkdirTree() {}, unmount() {}, mount: (...args) => mounts.push(args), writeFile() {}, analyzePath: () => ({ exists: true }),
    filesystems: { WORKERFS: {} } }, runPython() { throw new Error('Released results need no checksum'); }, globals: { set() {} } };
  const scope = { postMessage: value => posted.push(value) };
  const source = readFileSync(new URL('../services/browser_runner/worker.js', import.meta.url), 'utf8');
  vm.runInNewContext(source + '\nglobalThis.testExecute = execute; globalThis.testDisk = (store, root) => { python = testPython; boot = Promise.resolve(); initialized = true; diskStore = store; diskRoot = root; };',
    Object.assign(scope, { testPython: python }));
  const jobId = '00000000-0000-4000-8000-000000000001', root = `/observations/${jobId}`;
  scope.testDisk({ checkpoint: () => checkpoints.push(true) }, root);
  await scope.testExecute({ id: 1, command: 'mount', jobId, storageKey: 'b'.repeat(64), resultsOnly: true });
  assert.equal(JSON.stringify(posted.filter(message => !message.event)), JSON.stringify([{ id: 1, result: true }]));
  assert.ok(posted.some(message => message.event === 'progress' && /saved files/.test(message.message)), 'Opening names what it is doing');
  assert.equal(mounts.length, 0); assert.equal(checkpoints.length, 1);
  scope.testDisk(null, null);
  await assert.rejects(scope.testExecute({ id: 2, command: 'mount', jobId, resultsOnly: true }), /Saved browser results need local disk storage/);
});


test('Local suggested-star frame progress reaches the same polled counters as Server',async()=>{
  const h=browserAdapter();
  const options={method:'POST',body:JSON.stringify({reference_file:'frame.fits',revision:'rev',planet_name:'Planet b',target:[2,2],filter_name:'V',calibrated:false,method:'hybrid'})};
  await h.workspace.fetch('/api/jobs/job/selection/suggestions',options);
  for(const completed of [0,12,45]){
    h.workers[0].onmessage({data:{event:true,completed,total:45,message:`Checking suggested stars: frame ${completed} of 45…`}});
    const status=await (await h.workspace.fetch('/api/jobs/job/selection/suggestions?status=true',options)).json();
    assert.equal(status.completed_frames,completed);assert.equal(status.total_frames,45);assert.equal(status.state,'solving');
  }
  h.workspace.dispose();
});

test('Local diagnostics reuse the saved suggestion measurements without launching another scan',async()=>{
  const saved={state:'succeeded',source:'suggestions',completed_frames:45,total_frames:45,stars:[]};
  const h=browserAdapter({diagnosticsStatus:saved});
  const options={method:'POST',body:JSON.stringify({reference_file:'frame.fits',revision:'rev',target:[2,2],comparisons:[[4,4]],excluded_frames:[]})};
  const status=await (await h.workspace.fetch('/api/jobs/job/diagnostics?status=true',options)).json();
  assert.equal(status.source,'suggestions');assert.equal(status.completed_frames,45);
  await h.workspace.fetch('/api/jobs/job/diagnostics',options);
  assert.equal(h.commands.filter(command=>command.command==='diagnostics').length,0);
  assert.equal(h.commands.filter(command=>command.command==='diagnostics-status').length,1);
  h.workspace.dispose();
});

function storageWaits() {
  const exports={},scheduled=new Map();let serial=0,clock=()=>0;
  const open={};
  const source=ts.transpileModule(readFileSync(new URL('../services/browser_runner/client.ts',import.meta.url),'utf8'),{
    compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022},
  }).outputText;
  vm.runInNewContext(source+'\nexports.testStorage={database,deleteStored,stored};',{
    exports,require:()=>({reportClientProblem(){},watchUncaughtProblems(){}}),indexedDB:{open:()=>open},Date:{now:()=>clock()},
    setTimeout:(callback,delay)=>{scheduled.set(++serial,{callback,delay});return serial;},clearTimeout:id=>scheduled.delete(id),
  });
  const fire=delay=>{const [id,timer]=[...scheduled].find(([,timer])=>timer.delay===delay);scheduled.delete(id);timer.callback();};
  return{...exports.testStorage,open,scheduled,fire,setNow:value=>{clock=value;}};
}

test('blocked browser storage fails clearly and closes a connection that opens after the deadline',async()=>{
  const h=storageWaits();let blocked=0,closed=0,aborted=0;
  const pending=h.database(()=>blocked++);
  h.open.onblocked();assert.equal(blocked,1);
  h.fire(15000);
  await assert.rejects(pending,/storage is blocked.*Close other Exoplanet World tabs/);
  h.open.transaction={abort:()=>aborted++};h.open.onupgradeneeded();assert.equal(aborted,1);
  h.open.result={close:()=>closed++};h.open.onsuccess();assert.equal(closed,1);
  assert.equal(h.scheduled.size,0);
});

test('stalled browser deletion aborts its transaction and repeats on a fresh connection',async()=>{
  const h=storageWaits();let closed=0,aborted=0,committed=0;const queued=[];
  const transaction={objectStoreNames:['observations','observation-state'],objectStore:name=>({delete:id=>queued.push({name,id})}),
    commit:()=>committed++,abort:()=>{aborted++;transaction.onabort();}};
  h.open.result={close:()=>closed++,transaction:()=>transaction};
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  const pending=h.deleteStored('only-this-job');h.open.onsuccess();await tick();
  assert.equal(queued.length,2);assert.ok(queued.every(item=>item.id==='only-this-job'));
  assert.equal(committed,1,'The transaction finishes without waiting for this tab');
  h.fire(30000);await tick();
  assert.equal(aborted,1);assert.equal(closed,1);
  h.open.onsuccess();await tick();assert.equal(queued.length,4);
  transaction.oncomplete();await pending;assert.equal(closed,1,'A working connection stays open for reuse');assert.equal(h.scheduled.size,0);
});

test('a read or save held up by another tab is asked again, and reported only after every try stalls',async()=>{
  const h=storageWaits();let opened=0;
  const make=()=>{const transaction={objectStore:()=>({get:()=>({result:{id:'a'}}),put:()=>({result:undefined})}),abort:()=>transaction.onabort()};return transaction;};
  let current;h.open.result={close(){},transaction:()=>{opened++;return current=make();}};
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  const read=h.stored('readonly',store=>store.get('a'));h.open.onsuccess();await tick();
  h.fire(30000);await tick();h.open.onsuccess();await tick();
  assert.equal(opened,2);current.oncomplete();assert.deepEqual(await read,{id:'a'});
  const save=h.stored('readwrite',store=>store.put({id:'a'}));h.open.onsuccess();await tick();
  h.fire(30000);await tick();h.open.onsuccess();await tick();
  assert.equal(opened,4);current.oncomplete();await save;
  const stuck=h.stored('readwrite',store=>store.put({id:'a'}));const outcome=assert.rejects(stuck,/storage is busy/);
  for(let attempt=0;attempt<3;attempt++){h.open.onsuccess();await tick();h.fire(30000);await tick();}
  await outcome;assert.equal(opened,7);
});

test('an aborted or internally failed save is asked again on a fresh connection, and a full browser store says so',async()=>{
  const h=storageWaits();let opened=0,closed=0,current;
  h.open.result={close:()=>closed++,transaction:()=>{opened++;return current={objectStore:()=>({put:()=>({result:undefined})}),commit(){},abort(){}};}};
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  const save=h.stored('readwrite',store=>store.put({id:'a'}));h.open.onsuccess();await tick();
  current.onabort();await tick();h.open.onsuccess();await tick();
  current.onerror({target:{error:{name:'UnknownError',message:'Internal error'}}});await tick();h.open.onsuccess();await tick();
  assert.equal(opened,3);assert.equal(closed,2,'Each failed try drops its connection');current.oncomplete();await save;
  const full=h.stored('readwrite',store=>store.put({id:'b'}));const outcome=assert.rejects(full,/Browser storage is full/);
  h.open.onsuccess();await tick();current.onerror({target:{error:{name:'QuotaExceededError'}}});await outcome;
  assert.equal(opened,4,'A full store is not asked again');
  const broken=h.stored('readwrite',store=>store.put({id:'c'}));const failed=assert.rejects(broken,/Could not save browser data/);
  h.open.onsuccess();await tick();current.onerror({target:{error:{name:'DataCloneError'}}});await failed;assert.equal(opened,5);
});

test('a read is never finished early, and a result that cannot be read fails the call instead of hanging',async()=>{
  const h=storageWaits();let committed=0;
  const request={get result(){throw new Error('The request has not finished.');}};
  const transaction={objectStore:()=>({get:()=>request,put:()=>({result:undefined})}),commit:()=>committed++,abort(){}};
  h.open.result={close(){},transaction:()=>transaction};
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  const read=h.stored('readonly',store=>store.get('a'));const failed=assert.rejects(read,/Could not read browser data/);
  h.open.onsuccess();await tick();assert.equal(committed,0);transaction.oncomplete();await failed;
  const save=h.stored('readwrite',store=>store.put({id:'a'}));h.open.onsuccess();await tick();
  assert.equal(committed,1);transaction.oncomplete();await save;
});

test('a storage timer that fires late waits again, because this tab was paused',async()=>{
  const h=storageWaits();let now=1000;
  h.setNow(()=>now);
  const transaction={objectStore:()=>({get:()=>({result:{id:'a'}})}),abort:()=>transaction.onabort()};
  h.open.result={close(){},transaction:()=>transaction};
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  const read=h.stored('readonly',store=>store.get('a'));h.open.onsuccess();await tick();
  now+=90000;h.fire(30000);await tick();
  assert.equal([...h.scheduled.values()].filter(timer=>timer.delay===30000).length,1,'The same transaction is still awaited');
  transaction.oncomplete();assert.deepEqual(await read,{id:'a'});
});

test('removing a failed upload returns to the source picker unless the user has already navigated away', async () => {
  const source = readFileSync(new URL('../src/components/transit-dashboard.tsx', import.meta.url), 'utf8');
  const start = source.indexOf('  const stopObservation = async');
  const body = ts.transpileModule(source.slice(start, source.indexOf('\n  const retryObservation', start)), {}).outputText;
  for (const local of [false, true]) for (const stillHere of [true, false]) {
    const job = { id: 'job', state: 'failed', progress: 18, execution: local ? { kind: 'local', runtime: 'browser' } : null };
    const calls = [];
    const context = {
      jobActionBusy: false, browserView: local, mutatingJob: { current: null }, removingJobs: { current: new Set() }, setHiddenJobs() {}, jobs: [job], AbortSignal,
      browser: { cancelPrefetch: async () => {}, jobs: [], workspace: null },
      fetch: async () => Response.json({ removed: true }), readApiResponse: response => response.json(),
      clearObservationDrafts() {}, setJobs() {}, changeQueue() {}, setJobAction() {}, setDeleteError() {}, setDeleteCandidate() {}, setToast() {},
      observationPath: id => `/observations/${id}`, window: { location: { pathname: stillHere ? '/observations/job' : '/observations/other' } },
      setCheckoutOpened: open => calls.push(['checkout', open]), router: { replace: path => calls.push(['route', path]) }, replaceInPlace: path => calls.push(['route', path]),
    };
    vm.createContext(context);
    vm.runInContext(body + '\nglobalThis.stop = stopObservation;', context);
    await context.stop(job, true);
    assert.deepEqual(calls, stillHere ? [['checkout', false], ['route', '/observations/new']] : []);
  }
});

test('deletion finishes local cleanup when its account copy is already gone',async()=>{
  const source=readFileSync(new URL('../src/components/transit-dashboard.tsx',import.meta.url),'utf8');
  const start=source.indexOf('  const stopObservation = async');
  const body=ts.transpileModule(source.slice(start,source.indexOf('\n  const retryObservation',start)),{}).outputText;
  const job={id:'job',progress:18,execution:{kind:'local',runtime:'browser'}};
  const calls=[],errors=[];
  const workspace={jobs:new Map([['job',job]]),fetch:async(url,init)=>{calls.push(['local',init.method]);return Response.json({deleted:true});}};
  const context={jobActionBusy:false,browserView:true,mutatingJob:{current:null},removingJobs:{current:new Set()},setHiddenJobs(){},jobs:[job],
    browser:{cancelPrefetch:async()=>{},jobs:[job],workspace,stop:async()=>workspace},AbortSignal,
    fetch:async(url,init)=>{calls.push(['server',init.method]);assert.ok(init.signal);return new Response(null,{status:404});},
    readApiResponse:response=>response.json(),setJobAction(){},setDeleteError:value=>errors.push(value),setToast(){},setJobs(){},
    observationPath:id=>`/observations/${id}`,window:{location:{pathname:'/observations/job'}},
    clearObservationDrafts(){},changeQueue(){},setDeleteCandidate(){},setCheckoutOpened:open=>calls.push(['checkout',open]),router:{replace:path=>calls.push(['route',path])},replaceInPlace:path=>calls.push(['route',path]),
    apiErrorMessage:error=>error.message,encodeURIComponent};
  vm.createContext(context);vm.runInContext(body+'\nglobalThis.stop=stopObservation;',context);
  await context.stop(job,true);
  assert.deepEqual(calls,[['checkout',false],['route','/observations/new'],['server','DELETE'],['local','DELETE']]);
  assert.deepEqual(errors,[]);assert.equal(context.mutatingJob.current,null);assert.ok(context.removingJobs.current.has('job'),'A deleted observation is never listed again');
});

test('browser frame preparation is paced by worker messages that hidden tabs do not throttle', async () => {
  const timers = new Map(), posted = [];
  let nextTimer = 0;
  const scope = { postMessage: id => posted.push(id), setTimeout: (run, delay) => { const id = ++nextTimer; timers.set(id, { run, delay }); return id; },
    clearTimeout: id => timers.delete(id) };
  vm.runInNewContext(TICKER_SOURCE, scope);
  scope.onmessage({ data: [1, 20] });
  scope.onmessage({ data: [2, 20] });
  assert.deepEqual([...timers.values()].map(timer => timer.delay), [20, 20]);
  scope.onmessage({ data: [2, -1] });
  for (const { run } of [...timers.values()]) run();
  assert.deepEqual(posted, [1], 'A cancelled tick never fires');

  const workers = [];
  globalThis.Worker = class { constructor(url) { this.url = url; this.messages = []; workers.push(this); } postMessage(message) { this.messages.push(message); } terminate() {} };
  try {
    resetBackgroundTimerForTests();
    const runs = [];
    backgroundTimeout(() => runs.push('first'), 20);
    const cancel = backgroundTimeout(() => runs.push('second'), 20);
    assert.equal(workers.length, 1, 'One worker paces every timeout');
    assert.match(workers[0].url, /^blob:/);
    cancel(); cancel();
    assert.deepEqual(workers[0].messages, [[1, 20], [2, 20], [2, -1]]);
    workers[0].onmessage({ data: 2 }); workers[0].onmessage({ data: 1 }); workers[0].onmessage({ data: 1 });
    assert.deepEqual(runs, ['first'], 'Each timeout runs once and cancellation wins a race');
  } finally { delete globalThis.Worker; resetBackgroundTimerForTests(); }

  //no workers so page timer is used
  const ran = await new Promise(resolve => backgroundTimeout(() => resolve(true), 1));
  assert.equal(ran, true);
});

test('pending timers survive asynchronous worker failure, cancellation and late messages', () => {
  let now = 100, next = 0;
  const workers = [], calls = [], timers = new Map();
  const globals = { setTimeout, clearTimeout, Worker: globalThis.Worker, now: Date.now };
  try {
    resetBackgroundTimerForTests();
    globalThis.Worker = class {
      constructor() { workers.push(this); this.messages = []; }
      postMessage(message) { this.messages.push(message); }
      terminate() { this.stopped = true; }
    };
    Date.now = () => now;
    globalThis.setTimeout = (run, delay) => { timers.set(++next, { run, delay }); return next; };
    globalThis.clearTimeout = id => timers.delete(id);
    backgroundTimeout(() => calls.push(1), 50);
    const cancel = backgroundTimeout(() => calls.push(2), 90);
    backgroundTimeout(() => calls.push(3), 5);
    now += 20;
    const [worker] = workers;
    worker.onerror({});
    worker.onmessageerror({});
    assert.equal(worker.stopped, true);
    assert.deepEqual([...timers.values()].map(t => t.delay), [30, 70, 0]);
    worker.onmessage({ data: worker.messages[0][0] });
    cancel();
    cancel();
    assert.deepEqual(calls, []);
    assert.equal(timers.size, 2);
    for (const { run } of timers.values()) { run(); run(); }
    assert.deepEqual(calls, [1, 3]);
  } finally {
    resetBackgroundTimerForTests();
    if (globals.Worker === undefined) delete globalThis.Worker;
    else globalThis.Worker = globals.Worker;
    globalThis.setTimeout = globals.setTimeout;
    globalThis.clearTimeout = globals.clearTimeout;
    Date.now = globals.now;
  }
});

test('a rejected tick or cancellation does not strand other browser timeouts', async () => {
  const old = globalThis.Worker;
  try {
    for (const cancelFailure of [false, true]) {
      resetBackgroundTimerForTests();
      globalThis.Worker = class {
        postMessage([, delay]) { if (!cancelFailure || delay < 0) throw new Error("worker closed"); }
        terminate() {}
      };
      const calls = [];
      backgroundTimeout(() => calls.push(1), 0);
      const cancel = backgroundTimeout(() => calls.push(2), 0);
      cancel();
      await new Promise(resolve => setTimeout(resolve, 10));
      assert.deepEqual(calls, [1]);
    }
  } finally {
    resetBackgroundTimerForTests();
    if (old === undefined) delete globalThis.Worker;
    else globalThis.Worker = old;
  }
});

function progressChannels() {
  const members=new Set();
  return class {
    constructor(name){this.name=name;members.add(this);}
    postMessage(data){const copy=structuredClone(data);for(const member of members)if(member!==this&&member.name===this.name)setImmediate(()=>member.onmessage?.({data:copy}));}
  };
}

function progressWindowHarness({ active = true, supported = true, deferred = false, denied = false, blocked = false, channels, dark, clock = false, wakeLock } = {}) {
  const pendingEffects=[],slots=[],windows=[];let cursor=0,requests=0,release;
  //manual clock makes idle close deterministic
  const timers=[];let now=0;
  const fakeTimers={setTimeout(callback,ms=0){const timer={callback,at:now+ms};timers.push(timer);return timer;},clearTimeout(timer){const index=timers.indexOf(timer);if(index>=0)timers.splice(index,1);}};
  const activation={isActive:active};
  class Element {
    children=[];style={};id='';textContent='';attributes={};parent=null;
    append(...children){for(const child of children){child.remove();child.parent=this;this.children.push(child);}}
    replaceChildren(...children){for(const child of [...this.children])child.remove();this.append(...children);}
    insertBefore(child,before){child.remove();child.parent=this;this.children.splice(before?this.children.indexOf(before):this.children.length,0,child);}
    remove(){if(this.parent){this.parent.children=this.parent.children.filter(child=>child!==this);this.parent=null;}}
    setAttribute(name,value){this.attributes[name]=value;}
    removeAttribute(name){delete this.attributes[name];}
  }
  const makeWindow=()=>{
    const head=new Element(),body=new Element(),listeners=new Map();
    const find=(node,id)=>node.id===id?node:node.children.map(child=>find(child,id)).find(Boolean);
    const win={closed:false,focused:0,navigator:{wakeLock},document:{head,body,documentElement:new Element(),visibilityState:'visible',addEventListener(){},removeEventListener(){},createElement:()=>new Element(),getElementById:id=>find(body,id)},
      addEventListener:(name,callback)=>listeners.set(name,callback),focus(){this.focused++;},close(){this.closed=true;listeners.get('pagehide')?.();}};
    windows.push(win);return win;
  };
  const picture={requestWindow(options){this.options=options;requests++;if(denied)return Promise.reject(new Error('User activation required'));if(deferred)return new Promise(resolve=>{release=()=>resolve(makeWindow());});return Promise.resolve(makeWindow());}};
  const parentListeners=new Map();let popups=0;
  const scheme={matches:dark,listeners:new Set(),addEventListener(_name,callback){this.listeners.add(callback);},removeEventListener(_name,callback){this.listeners.delete(callback);}};
  const parent={navigator:{wakeLock},document:{visibilityState:'visible',addEventListener(){},removeEventListener(){}},
    ...(supported?{documentPictureInPicture:picture}:{}),...(dark===undefined?{}:{matchMedia:()=>scheme}),open(){popups++;return blocked?null:makeWindow();},
    addEventListener:(name,callback)=>parentListeners.set(name,[...(parentListeners.get(name)??[]),callback]),
    removeEventListener:(name,callback)=>parentListeners.set(name,(parentListeners.get(name)??[]).filter(other=>other!==callback))};
  const exports={};
  const source=ts.transpileModule(readFileSync(new URL('../src/components/keep-running.tsx',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText;
  vm.runInNewContext(source,{exports,Date:{now:()=>Date.now()},navigator:{userActivation:activation},window:parent,...(clock?fakeTimers:{setTimeout,clearTimeout}),...(channels?{BroadcastChannel:channels}:{}),require:name=>name==='react'?{
    useRef(value){const index=cursor++;return slots[index]??(slots[index]={current:value});},
    useSyncExternalStore(_subscribe,snapshot){cursor++;return snapshot();},
    useEffect(callback,deps){const index=cursor++,old=slots[index];if(!old||deps.some((value,i)=>!Object.is(value,old.deps[i])))pendingEffects.push(()=>{old?.cleanup?.();slots[index]={deps,cleanup:callback()};});},
  }:name==='react/jsx-runtime'?{jsx:(type,props)=>({type,props}),jsxs:(type,props)=>({type,props})}:name==='@/lib/reload-holds'?reloadHolds:{}});
  return {api:exports,windows,activation,picture,scheme,popups:()=>popups,leave:()=>(parentListeners.get("pagehide")??[]).forEach(callback=>callback({persisted:false})),unblock:()=>{blocked=false;},unmount:()=>{slots.forEach(slot=>slot?.cleanup?.());},requests:()=>requests,release:()=>release(),allow:()=>{denied=false;},
    async tick(ms){now+=ms;for(const timer of [...timers].sort((a,b)=>a.at-b.at))if(timer.at<=now){timers.splice(timers.indexOf(timer),1);timer.callback();}await new Promise(resolve=>setImmediate(resolve));},
    async renderTasks(tasks){cursor=0;exports.useKeepRunningTasks(tasks);pendingEffects.splice(0).forEach(effect=>effect());await new Promise(resolve=>setImmediate(resolve));},
    async render(activity){cursor=0;const result=exports.useKeepRunning(activity);pendingEffects.splice(0).forEach(effect=>effect());await new Promise(resolve=>setImmediate(resolve));return result;}};
}
const pipActivity=percent=>({title:'Local reduction',message:'Measuring frames',percent});

test('the visible local queue and progress window keep awake only during work',async()=>{
  const locks = new Set();
  const h = progressWindowHarness({wakeLock:{async request(type){
    assert.equal(type, 'screen');
    const lock = {async release(){locks.delete(lock);}};
    locks.add(lock);
    return lock;
  }}});
  await h.renderTasks([{id:'auto-queue', ...pipActivity(10)}]);
  assert.equal(locks.size, 2);
  await h.renderTasks([{id:'auto-queue', ...pipActivity(20)}]);
  assert.equal(locks.size, 2);
  h.windows[0].close();
  assert.equal(locks.size, 1);
  await h.renderTasks([]);
  assert.equal(locks.size, 0);
  await h.renderTasks([{id:'other', runtime:'helper', ...pipActivity(50)}]);
  assert.equal(locks.size, 0);
  h.unmount();
});

test('Local activity automatically opens PiP once when a user gesture permits it',async()=>{
  const h=progressWindowHarness();await h.render(pipActivity(0));assert.equal(h.requests(),1);
  await h.render(pipActivity(25));await h.render(pipActivity(75));assert.equal(h.requests(),1);
  assert.equal(h.windows[0].document.getElementById('message').textContent,'Measuring frames · 75%');
  assert.equal(h.windows[0].document.getElementById('bar').style.width,'75%');
  assert.equal(h.windows[0].focused,0,'Progress must not keep stealing focus');
});

test('closing automatic PiP opts out for that activity while allowing the next Local task',async()=>{
  const h=progressWindowHarness();await h.render(pipActivity(10));h.windows[0].close();
  await h.render(pipActivity(20));await h.render(pipActivity(30));assert.equal(h.requests(),1);
  await h.render(null);await h.render({title:'Another Local task',message:'Starting',percent:0});assert.equal(h.requests(),2);
});

test('an idle progress window closes itself after a short pause without opting out of the next task',async()=>{
  const h=progressWindowHarness({clock:true});await h.render(pipActivity(10));
  assert.equal(reloadHolds.reloadClosesSomething(),true,'An open window holds the self-update reload');
  await h.render(null);assert.equal(h.windows[0].document.getElementById('hint').textContent,'No active tasks.');
  await h.tick(2000);assert.equal(h.windows[0].closed,false,'A pause between consecutive tasks keeps the window');
  await h.render(pipActivity(0));await h.tick(5000);assert.equal(h.windows[0].closed,false,'A new task cancels the idle close');
  await h.render(null);await h.tick(3000);assert.equal(h.windows[0].closed,true);
  assert.equal(reloadHolds.reloadClosesSomething(),false,'A closed window no longer holds it');
  await h.render({title:'Another Local task',message:'Starting',percent:0});assert.equal(h.requests(),2,'Closing an idle window is not a dismissal');
});

test('automatic PiP honours browser activation and keeps the manual fallback',async()=>{
  const h=progressWindowHarness({active:false});await h.render(pipActivity(0));assert.equal(h.requests(),0);
  h.activation.isActive=true;await h.api.openProgressWindow();assert.equal(h.requests(),1);
  const absent=progressWindowHarness({supported:false});const result=await absent.render(pipActivity(0));assert.equal(result.supported,true);assert.equal(absent.popups(),0);
  await absent.api.openProgressWindow();assert.equal(absent.requests(),0);assert.equal(absent.popups(),1);
});

test('a rejected automatic PiP request never interrupts computation or retries on every tick',async()=>{
  const h=progressWindowHarness({denied:true});await h.render(pipActivity(0));await h.render(pipActivity(50));assert.equal(h.requests(),1);
  h.allow();await h.api.openProgressWindow();assert.equal(h.requests(),2);assert.equal(h.windows[0].closed,false);
});

test('concurrent PiP requests share one window and a completed task cannot leave an automatic empty popup',async()=>{
  const h=progressWindowHarness({deferred:true});await h.render(pipActivity(0));
  const first=h.api.openProgressWindow(),second=h.api.openProgressWindow();assert.equal(first,second);assert.equal(h.requests(),1);
  await h.render(null);h.release();await first;
  assert.equal(h.windows[0].closed,true);assert.equal(h.requests(),1);
});

test('regular progress popups handle blocking, reuse, closing and opener navigation',async()=>{
  const h=progressWindowHarness({supported:false,blocked:true});await h.render(pipActivity(10));
  assert.equal(h.popups(),0,'Only a manual gesture opens the fallback');
  await assert.rejects(h.api.openProgressWindow(),/Allow popups/);
  h.unblock();await h.api.openProgressWindow();assert.equal(h.popups(),2);
  await h.api.openProgressWindow();assert.equal(h.popups(),2);assert.equal(h.windows[0].focused,1);
  h.windows[0].close();await h.render(pipActivity(90));assert.equal(h.popups(),2);
  await h.api.openProgressWindow();assert.equal(h.windows[1].document.getElementById('message').textContent,'Measuring frames · 90%');
  h.leave();assert.equal(h.windows[1].closed,true,'Never leave stale progress behind when the main tab closes');
});

test('all concurrent tasks stay visible; removing one leaves the others and cleanup clears progress',async()=>{
  const h=progressWindowHarness();
  const upload={id:'upload',title:'Opening observation',message:'Reading file',percent:null,runtime:'helper'};
  const reduction={id:'reduction',title:'Reduction',message:'Measuring frames',percent:100};
  await h.renderTasks([upload,reduction]);const page=h.windows[0].document;
  assert.equal(page.getElementById('title').textContent,'Opening observation');assert.equal(page.getElementById('title-1').textContent,'Reduction');
  assert.equal(page.getElementById('bar').style.width,'','Unknown progress never pretends to be zero');
  assert.equal(page.getElementById('bar-1').style.width,'100%');assert.equal(page.getElementById('hint').textContent,'Keep the main tab open.');
  await h.renderTasks([upload]);assert.equal(page.getElementById('title-1'),undefined);assert.equal(page.getElementById('hint').textContent,'Local helper');
  h.unmount();assert.equal(page.getElementById('title'),undefined);assert.equal(page.getElementById('hint').textContent,'No active tasks.');
});

test('task registration keeps dismissal through progress ticks and reopens for a new task only',async()=>{
  const h=progressWindowHarness();const task={id:'one',...pipActivity(10)};
  await h.renderTasks([task]);h.windows[0].close();await h.renderTasks([{...task,percent:50}]);assert.equal(h.requests(),1);
  await h.renderTasks([{...task,id:'two'}]);assert.equal(h.requests(),2);
  await h.renderTasks([]);assert.equal(h.windows[1].document.getElementById('hint').textContent,'No active tasks.');
});

test('queue PiP shows the pause and live server frame counts until the import finishes', async () => {
  const { autoProgressTasks } = await import('../src/lib/auto-queue.ts');
  const h = progressWindowHarness();
  const queued = { id: 'night', name: 'HAT-P-1 b', state: 'waiting' };
  const job = { id: queued.id, state: 'running', sourceName: 'LCO-HAT-P-1 b-2023-10-17.zip', message: 'Verifying imported FITS 60 of 104' };
  const progress = { items: [queued, { id: 'other', state: 'waiting' }], jobs: [job], stage: null,
    imports: Array.from({ length: 10 }, () => ({ state: 'waiting' })), updating: true, moving: false };
  const render = () => h.renderTasks(autoProgressTasks(progress));
  await render();
  const page = h.windows[0].document;
  assert.equal(page.getElementById('message').textContent, '12 waiting\nPaused while the site updates');
  assert.equal(page.getElementById('bar').style.width, '0%');
  assert.equal(page.getElementById('title-1').textContent, 'LCO-HAT-P-1 b-2023-10-17');
  const bar = page.getElementById('bar-1');
  assert.equal(bar.style.width, '57.7%');
  assert.equal(page.getElementById('message-1').textContent, 'Verifying imported FITS 60 of 104 · 57.7%');
  progress.updating = false;
  job.message = 'Verifying imported FITS 78 of 104';
  await render();
  assert.equal(page.getElementById('message').textContent, '12 waiting');
  assert.equal(bar.style.width, '75%');
  assert.equal(h.requests(), 1);
  job.state = 'ready';
  await render();
  assert.equal(page.getElementById('title-1'), undefined);
  assert.match(page.getElementById('message').textContent, /Starting the next observation/);
  queued.state = 'working';
  progress.stage = { lanes: [{ id: job.id, message: 'Checking frames', percent: 60 }], imports: {} };
  await render();
  assert.equal(page.getElementById('bar').style.width, '5%');
  assert.match(page.getElementById('message').textContent, /Checking frames/);
  await h.renderTasks([]);
  assert.equal(page.getElementById('title'), undefined);
});

test('queue PiP shows the import hold without duplicating browser work', async () => {
  const { autoProgressTasks } = await import('../src/lib/auto-queue.ts');
  const progress = { items: [], jobs: [], stage: { lanes: [], imports: { note: 'Waiting for storage.' } },
    imports: [{ state: 'waiting' }], updating: false, moving: false };
  assert.match(autoProgressTasks(progress)[0].message, /Next import waits: Waiting for storage/);
  progress.items.push({ id: 'local', state: 'working' });
  progress.jobs.push({ id: 'local', sourceName: 'local.zip', state: 'running', controlledHere: true, attempt: 'first' });
  progress.stage.lanes.push({ id: 'local', message: 'Registered 20 of 50 frames', percent: 40 });
  const tasks = autoProgressTasks(progress);
  assert.equal(tasks.length, 1);
  assert.equal(tasks[0].message, '1 waiting · 1 running');
  assert.equal(tasks[0].percent, 20);
});

test('progress window hides unmeasured phases and recovers without stale widths or bouncing bars',async()=>{
  const h=progressWindowHarness();
  const show=percent=>h.renderTasks([{id:'one',title:'One',message:'Checking frames',percent}]);
  await show(null);
  const page=h.windows[0].document,bar=page.getElementById('bar');
  assert.equal(bar.parent.hidden,true);
  assert.equal(page.getElementById('message').textContent,'Checking frames');
  for (const percent of [0, 45.2, 99.9, 100]) {
    await show(percent);
    assert.equal(bar.parent.hidden,false);
    assert.equal(bar.style.width,`${percent}%`);
    assert.equal(bar.parent.attributes['aria-valuenow'],String(percent));
  }
  for(const percent of [null, -1, 101]){
    await show(percent);
    assert.equal(bar.parent.hidden,true);
    assert.equal(bar.style.width,'');
    assert.equal(bar.parent.attributes['aria-valuenow'],undefined);
  }
});

test('adding and updating a second task preserves the first row and scroll position',async()=>{
  const h=progressWindowHarness();
  const first={id:'one',title:'First fit',message:'Fitting orbit',percent:null};
  const second={id:'two',title:'Second fit',message:'Searching',percent:25};
  await h.renderTasks([first]);const page=h.windows[0].document;
  const bar=page.getElementById('bar'), row=page.getElementById('tasks').children[0];
  assert.ok(h.picture.options.height<=140,'The initial window fits the current task without covering the page');
  await h.renderTasks([first,second]);const otherBar=page.getElementById('bar-1');
  page.getElementById('tasks').scrollTop=40;
  for(let percent=26;percent<=50;percent++)await h.renderTasks([first,{...second,percent}]);
  assert.equal(h.requests(),1);
  assert.equal(page.getElementById('tasks').children[0],row,'Do not rebuild another task on progress ticks');
  assert.equal(page.getElementById('bar'),bar,'The hidden track keeps its existing node');
  assert.equal(page.getElementById('bar-1'),otherBar);
  assert.equal(otherBar.style.width,'50%');assert.equal(page.getElementById('tasks').scrollTop,40);
  await h.renderTasks([{...second,percent:null}]);
  assert.equal(page.getElementById('bar'),otherBar,'Completing one task must retain the other');
  assert.equal(otherBar.style.width,'');
  assert.equal(otherBar.parent.attributes['aria-valuenow'],undefined,'Unknown progress removes stale percentages');
  assert.equal(page.getElementById('title').textContent,'Second fit');
});

const settle=(ms=5)=>new Promise(resolve=>setTimeout(resolve,ms));
//tabs wait for window owner first
const connected=()=>settle(120);
const titles=win=>win.document.getElementById('tasks').children.map(row=>row.children[0].textContent);

test('tabs share one progress window instead of closing each other\'s',async()=>{
  const channels=progressChannels(),a=progressWindowHarness({channels});await connected();
  await a.renderTasks([{id:'a',...pipActivity(10)}]);await settle();
  const b=progressWindowHarness({channels});
  await b.renderTasks([{id:'b',title:'Second reduction',message:'Aligning',percent:5}]);await connected();
  assert.equal(b.requests(),0,'Opening here would close the other tab\'s window');
  assert.deepEqual(titles(a.windows[0]),['Local reduction','Second reduction']);
  assert.equal(a.windows[0].document.getElementById('hint').textContent,"Keep each task's tab open.");
  await b.api.openProgressWindow();assert.equal(b.requests(),0);assert.equal(a.windows[0].focused,1);
  await b.renderTasks([]);await settle();assert.deepEqual(titles(a.windows[0]),['Local reduction']);
});

test('closing the shared window opts out every tab; a closing tab leaves others free to open it',async()=>{
  const channels=progressChannels(),a=progressWindowHarness({channels}),b=progressWindowHarness({channels});await connected();
  await a.renderTasks([{id:'a',...pipActivity(10)}]);await settle();await b.renderTasks([{id:'b',...pipActivity(10)}]);await settle();
  a.windows[0].close();await settle();
  await b.renderTasks([{id:'b',...pipActivity(20)}]);assert.equal(b.requests(),0,'Progress ticks cannot reopen a closed window');
  await b.renderTasks([{id:'b',...pipActivity(20)},{id:'c',...pipActivity(0)}]);assert.equal(b.requests(),1,'A new task may open it');
  await settle();await a.renderTasks([{id:'d',...pipActivity(0)}]);await settle();
  assert.equal(a.requests(),1);assert.deepEqual(titles(b.windows[0]),['Local reduction','Local reduction','Local reduction']);
  b.leave();await settle();assert.equal(b.windows[0].closed,true);
  await a.renderTasks([{id:'d',...pipActivity(5)}]);assert.equal(a.requests(),2,'Another tab may open it after the owner leaves');
  await settle();assert.equal(titles(a.windows[1]).length,1,'A closed tab\'s tasks are removed');
});

test('a tab that vanished without notice cannot block the progress button',async()=>{
  const channels=progressChannels(),b=progressWindowHarness({channels});await connected();
  await b.renderTasks([{id:'b',...pipActivity(10)}]);await settle();b.windows[0].close();await settle();
  new channels('exoplanet-world-progress').postMessage({type:'host',tab:'gone'});await settle();
  await b.api.openProgressWindow();assert.equal(b.requests(),2,'An unanswered request opens the window here');
});

test('the progress window follows the opener\'s colour scheme',async()=>{
  const h=progressWindowHarness({dark:true});await h.render(pipActivity(10));
  const root=h.windows[0].document.documentElement;assert.equal(root.attributes['data-theme'],'dark');
  h.scheme.matches=false;h.scheme.listeners.forEach(listener=>listener());assert.equal(root.attributes['data-theme'],'light');
  h.windows[0].close();assert.equal(h.scheme.listeners.size,0);
});

test('switching during a local download suppresses late inspection and cancellation errors', async () => {
  const exports = {}, states = [], clients = new Map();
  let finish, started = 0, cancellations = 0;
  class Workspace {
    preparationStatus() {}
    jobs = new Map();
    constructor(user, id) { this.user = user; this.observationId = id; clients.set(id, this); }
    async initialize() {}
    isBusy() { return true; }
    async importObservation(id) {
      await new Promise(resolve => { finish = resolve; });
      const job = { id, state: 'queued' }; this.jobs.set(id, job); return job;
    }
    async cancel(id) { cancellations++; finish(); const job = this.jobs.get(id); if (job) job.state = 'cancelled'; }
    startStaged() { started++; }
  }
  const react = {
    useState(initial) { const index = states.length; states.push(initial); return [initial, value => { states[index] = typeof value === 'function' ? value(states[index]) : value; }]; },
    useRef: current => ({ current }), useCallback: callback => callback, useEffect() {},
  };
  const source = ts.transpileModule(readFileSync(new URL('../src/components/browser-observation-workspace.tsx', import.meta.url), 'utf8'),
    { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 } }).outputText;
  vm.runInNewContext(source, { exports, require: name => workspaceStubs[name] ?? (name === '@/lib/reduction-progress' ? { reductionProgress } : name === 'react' ? react
    : name === './keep-running' ? { useKeepRunningTasks() {} }
    : name.includes('services/browser_runner/client') ? { BrowserWorkspace: Workspace }
    : name === '@/lib/api-response' ? { ApiResponseError, apiErrorMessage: error => error.message } : {})});
  const hook = exports.useBrowserWorkspace({ id: 'owner', observerCode: 'TEST' });

  const opening = hook.open('first'); await new Promise(setImmediate);
  const client = await hook.cancelOpening('first'); await opening;
  assert.equal(started, 0, 'A late file commit must never start inspection after switching');
  assert.equal(client.jobs.get('first').state, 'cancelled');
  assert.equal(cancellations, 2);
  assert.equal(states[3], '');
});

const transferDeferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
const transferTick = () => new Promise(resolve => setImmediate(resolve));
function directoryTransferFixture(count = 9, kind = 'lco-directory') {
  const descriptor = { version: 1, kind, source_size: count * 10, files: Array.from({ length: count }, (_, index) => ({ index, path: `science/test-${index}-e91.fits.fz`, bytes: 10, sha256: String(index % 10).repeat(64) })) };
  const source = frame => ({ key: 'key', file: `stored-${frame.index}`, name: archiveProviders.archiveFrameName(frame.path), size: frame.bytes, sha256: frame.sha256 });
  const files = [], saved = [], removed = [], progress = [];
  const controller = new AbortController();
  return { descriptor, source, files, saved, removed, progress, controller, options: {
    descriptor, key: 'key', files, signal: controller.signal, readCached: async () => {},
    download: async frame => source(frame), remove: async file => { removed.push(file.file); },
    checkpoint: async () => { saved.push(structuredClone(files)); },
    onProgress: (completed, total) => { progress.push([completed, total]); },
  } };
}

test('Liverpool IO:O and RISE originals transfer and resume without changing filenames', async () => {
  const h = directoryTransferFixture(4, 'liverpool-directory');
  const names = ['h_e_20201221_117_1_1_1.fits.gz', 'h_e_20201221_117_2_1_1.fits',
    'q_e_20130830_1_1_1_1.fits.gz', 'q_e_20130830_1_2_1_1.fits'];
  h.descriptor.files.forEach((frame, index) => { frame.path = `science/${names[index]}`; });
  await downloadDirectoryFrames(h.options);
  assert.deepEqual(h.files.map(file => file.name), names);
  h.options.download = async () => { throw Error('Verified originals should be reused'); };
  await downloadDirectoryFrames(h.options);
  assert.deepEqual(h.files.map(file => file.name), names);
});

test('original downloads reject unknown providers, cross-provider names and unsafe Liverpool paths', async () => {
  for (const [kind, path] of [
    ['unknown-directory', 'science/test-0-e91.fits.fz'],
    ['liverpool-directory', 'science/test-0-e91.fits.fz'],
    ['lco-directory', 'science/h_e_20201221_117_1_1_1.fits.gz'],
    ...['../h_e_20201221_117_1_1_1.fits.gz', 'science/../h_e_20201221_117_1_1_1.fits.gz',
      'science/h_e_20201221_117_1_1_0.fits.gz', 'science/v_e_20201221_117_1_1_1.fits.gz',
      'science/h_e_20201221_117_1_1_1.fits.gz/extra'].map(path => ['liverpool-directory', path]),
  ]) {
    const h = directoryTransferFixture(1, kind); let downloads = 0;
    h.descriptor.files[0].path = path;
    h.options.download = async () => { downloads++; };
    await assert.rejects(downloadDirectoryFrames(h.options), /original frame manifest/i);
    assert.equal(downloads, 0);
  }
});

test('browser mounting verifies Liverpool metadata with its own provider and preserves original blobs', async () => {
  for (const [provider, name] of [['lco', 'test-0-e91.fits.fz'],
    ['liverpool', 'h_e_20201221_117_1_1_1.fits.gz'], ['liverpool', 'q_e_20130830_1_1_1_1.fits']]) {
    const posted = [], mounts = [], written = new Map(), globals = new Map();
    const checksum = (provider === 'lco' ? 'a' : 'b').repeat(64);
    const blob = new Blob(['original FITS bytes']);
    const python = { FS: { mkdirTree() {}, unmount() {}, mount: (...args) => mounts.push(args),
      writeFile: (path, value) => written.set(path, value), analyzePath: () => ({ exists: true }), filesystems: { WORKERFS: {} } },
      globals: { set: (key, value) => globals.set(key, value) },
      runPython: code => {
        assert.match(code, /provider=_directory_provider/);
        assert.equal(globals.get('_directory_provider'), provider);
        assert.equal(written.get(`${globals.get('_directory_root')}/${provider}-source.json`), 'manifest');
        assert.equal(written.get(`${globals.get('_directory_root')}/dataset/${provider}-provenance.json`), 'provenance');
        return checksum;
      } };
    const scope = { Blob, postMessage: value => posted.push(value), testPython: python, ArchiveProviders: archiveProviders };
    const source = readFileSync(new URL('../services/browser_runner/worker.js', import.meta.url), 'utf8');
    vm.runInNewContext(source + '\nglobalThis.testExecute = execute; globalThis.testDisk = root => { python = testPython; boot = Promise.resolve(); initialized = true; diskStore = { checkpoint() {} }; diskRoot = root; };', scope);
    const jobId = '00000000-0000-4000-8000-000000000001', root = `/observations/${jobId}`;
    scope.testDisk(root);
    const message = { id: 1, command: 'mount', jobId, storageKey: 'c'.repeat(64), expectedSha256: checksum,
      directory: { version: 1, kind: `${provider}-directory`, source_sha256: checksum, manifest_json: 'manifest', provenance_json: 'provenance',
        files: [{ index: 0, path: `science/${name}`, bytes: blob.size }] }, directoryFiles: [blob] };
    await scope.testExecute(message);
    assert.equal(posted.find(message => !message.event).result, true);
    assert.ok(posted.some(message => message.event === 'progress' && /original frames/.test(message.message)));
    assert.equal(mounts[0][1].blobs[0].name, name);
    assert.equal(mounts[0][1].blobs[0].data, blob);
    await assert.rejects(scope.testExecute({ ...message, expectedSha256: 'd'.repeat(64) }), /does not match this observation/);
  }
});

test('mounting tells Python which frames were verified as they were saved, and forgets them for another source', async () => {
  const blobs = [new Blob(['frame one']), new Blob(['frame two'])];
  const files = blobs.map((blob, index) => ({ index, path: `science/test-${index}-e91.fits.fz`, bytes: blob.size, sha256: String(index + 1).repeat(64) }));
  const ran = [], globals = new Map(), posted = [];
  const checksum = 'a'.repeat(64);
  const python = { FS: { mkdirTree() {}, unmount() {}, mount() {}, writeFile() {}, analyzePath: () => ({ exists: true }), filesystems: { WORKERFS: {} } },
    globals: { set: (key, value) => globals.set(key, value) }, runPython: code => { ran.push(code); return checksum; } };
  const scope = { Blob, postMessage: value => posted.push(value), testPython: python, ArchiveProviders: archiveProviders };
  vm.runInNewContext(readFileSync(new URL('../services/browser_runner/worker.js', import.meta.url), 'utf8') + '\nglobalThis.testExecute = execute; globalThis.testDisk = root => { python = testPython; boot = Promise.resolve(); initialized = true; diskStore = { checkpoint() {} }; diskRoot = root; };', scope);
  const root = '/observations/00000000-0000-4000-8000-000000000003';
  scope.testDisk(root);
  //second frame lacks hash so python hashes
  await scope.testExecute({ id: 1, command: 'mount', jobId: root.slice(14), storageKey: 'c'.repeat(64), expectedSha256: checksum,
    directory: { version: 1, kind: 'lco-directory', source_sha256: checksum, manifest_json: 'manifest', provenance_json: 'provenance', files },
    directoryFiles: blobs, directoryHashes: [files[0].sha256, null] });
  assert.match(ran[0], /remember_browser_frames\(json\.loads\(_verified_frames\)\)/);
  assert.deepEqual(JSON.parse(globals.get('_verified_frames')), { [`${root}/dataset/${files[0].path}`]: [files[0].bytes, files[0].sha256] });
  ran.length = 0;
  await scope.testExecute({ id: 2, command: 'mount', jobId: root.slice(14), storageKey: 'c'.repeat(64), resultsOnly: true });
  assert.deepEqual(ran, ['from app.file_integrity import remember_browser_frames\nremember_browser_frames({})']);
  ran.length = 0;
  await scope.testExecute({ id: 3, command: 'mount', jobId: root.slice(14), storageKey: 'c'.repeat(64), resultsOnly: true });
  assert.deepEqual(ran, [], 'nothing to forget twice');
});

test('raw archive originals mount each role folder and place every frame at its path', async () => {
  const names = { science: ['SPECU1.2025-03-04T05-06-30.000.fits.fz', 'SPECU1.2025-03-04T05-07-30.000.fits.fz'],
    bias: ['SPECU1.2025-03-04T01-00-00.000.fits.fz'], darks: ['SPECU1.2025-03-04T01-10-00.000.fits.fz'], flats: ['SPECU1.2025-03-04T01-20-00.000.fits.fz'] };
  const files = Object.entries(names).flatMap(([folder, list]) => list.map(name => `${folder}/${name}`))
    .map((path, index) => ({ index, path, bytes: 3 + index, role: { science: 'science', bias: 'bias', darks: 'dark', flats: 'flat' }[path.split('/')[0]] }));
  const blobs = files.map(frame => new Blob(['x'.repeat(frame.bytes)]));
  const mounts = [], unmounted = [], created = [], written = new Map(), globals = new Map(), posted = [];
  const checksum = 'e'.repeat(64);
  const python = { FS: { mkdirTree: path => created.push(path), unmount: path => unmounted.push(path), mount: (...args) => mounts.push(args),
    writeFile: (path, value) => written.set(path, value), analyzePath: () => ({ exists: true }), filesystems: { WORKERFS: {} } },
    globals: { set: (key, value) => globals.set(key, value) }, runPython: () => { assert.equal(globals.get('_directory_provider'), 'eso'); return checksum; } };
  const scope = { Blob, postMessage: value => posted.push(value), testPython: python, ArchiveProviders: archiveProviders };
  vm.runInNewContext(readFileSync(new URL('../services/browser_runner/worker.js', import.meta.url), 'utf8') + '\nglobalThis.testExecute = execute; globalThis.testDisk = root => { python = testPython; boot = Promise.resolve(); initialized = true; diskStore = { checkpoint() {} }; diskRoot = root; };', scope);
  const root = '/observations/00000000-0000-4000-8000-000000000002';
  scope.testDisk(root);
  const message = { id: 1, command: 'mount', jobId: root.slice(14), storageKey: 'c'.repeat(64), expectedSha256: checksum,
    directory: { version: 1, kind: 'eso-directory', source_sha256: checksum, manifest_json: 'manifest', provenance_json: 'provenance', files }, directoryFiles: blobs };
  await scope.testExecute(message);
  assert.equal(posted.find(item => !item.event).result, true);
  assert.deepEqual(unmounted.sort(), ['bias', 'darks', 'flats', 'science'].map(folder => `${root}/dataset/${folder}`));
  assert.deepEqual(mounts.map(([, , point]) => point).sort(), ['bias', 'darks', 'flats', 'science'].map(folder => `${root}/dataset/${folder}`));
  for (const [, { blobs: mounted }, point] of mounts) {
    const folder = point.split('/').at(-1);
    assert.deepEqual(Array.from(mounted, item => item.name), names[folder]);
    for (const item of mounted) assert.equal(item.data, blobs[files.findIndex(frame => frame.path === `${folder}/${item.name}`)]);
  }
  assert.equal(written.get(`${root}/eso-source.json`), 'manifest');
  assert.equal(written.get(`${root}/dataset/eso-provenance.json`), 'provenance');
  //refuse calibration frames outside provider folders
  for (const [kind, path] of [['eso-directory', 'arcs/SPECU1.2025-03-04T01-00-00.000.fits.fz'], ['lco-directory', 'bias/test-0-e91.fits.fz'],
    ['eso-directory', 'bias/../SPECU1.2025-03-04T01-00-00.000.fits.fz'], ['noirlab-directory', files[2].path]]) {
    mounts.length = 0;
    const changed = files.map((frame, index) => index === 2 ? { ...frame, path } : frame);
    await assert.rejects(scope.testExecute({ ...message, directory: { ...message.directory, kind, files: changed } }), /original frame is unavailable|Invalid disk-backed/);
    assert.equal(mounts.length, 0);
  }
});

test('raw archive transfers verify calibration frames and keep pre-download measurement to calibrated science', async () => {
  const h = directoryTransferFixture(4, 'eso-directory');
  const paths = ['science/SPECU2.2025-03-04T05-06-30.000.fits.fz', 'bias/SPECU2.2025-03-04T01-00-00.000.fits.fz',
    'darks/SPECU2.2025-03-04T01-10-00.000.fits.fz', 'flats/SPECU2.2025-03-04T01-20-00.000.fits.fz'];
  h.descriptor.files.forEach((frame, index) => { frame.path = paths[index]; });
  const ready = [];
  h.options.frameReady = path => ready.push(path);
  await downloadDirectoryFrames(h.options);
  assert.deepEqual(h.files.map(file => file.name), paths.map(path => path.split('/')[1]));
  assert.deepEqual(ready, [], 'Raw frames need their calibrations before measurement');
  h.options.download = async () => { throw Error('Verified originals should be reused'); };
  await downloadDirectoryFrames(h.options);
  const lco = directoryTransferFixture(2);
  lco.options.frameReady = path => ready.push(path);
  await downloadDirectoryFrames(lco.options);
  assert.deepEqual(ready, ['science/test-0-e91.fits.fz', 'science/test-1-e91.fits.fz']);
  for (const [kind, path] of [['eso-directory', 'arcs/SPECU2.2025-03-04T01-00-00.000.fits.fz'], ['eso-directory', 'darks/noirlab-' + 'a'.repeat(32) + '.fits.fz'],
    ['noirlab-directory', 'flats/noirlab-' + 'A'.repeat(32) + '.fits.fz'], ['liverpool-directory', 'bias/h_e_20201221_117_1_1_1.fits.gz']]) {
    const invalid = directoryTransferFixture(1, kind); let downloads = 0;
    invalid.descriptor.files[0].path = path;
    invalid.options.download = async () => { downloads++; };
    await assert.rejects(downloadDirectoryFrames(invalid.options), /original frame manifest/i);
    assert.equal(downloads, 0);
  }
  const noirlab = directoryTransferFixture(1, 'noirlab-directory');
  noirlab.descriptor.files[0].path = 'darks/noirlab-' + '0123456789abcdef'.repeat(2) + '.fits.fz';
  await downloadDirectoryFrames(noirlab.options);
});

test('downloads overlap with a fixed bound and preserve original order despite reversed completion', async () => {
  const h = directoryTransferFixture(), gates = h.descriptor.files.map(transferDeferred), started = [];
  let active = 0, peak = 0;
  h.options.download = async frame => {
    started.push(frame.index); peak = Math.max(peak, ++active);
    await gates[frame.index].promise; active--; return h.source(frame);
  };
  const pending = downloadDirectoryFrames(h.options);
  await transferTick();
  assert.deepEqual(started, [0, 1, 2, 3]);
  assert.equal(peak, ORIGINAL_DOWNLOAD_CONCURRENCY);
  for (let index = 3; index >= 0; index--) { gates[index].resolve(); await transferTick(); }
  for (let index = 8; index >= 4; index--) gates[index].resolve();
  await pending;
  assert.ok(peak <= ORIGINAL_DOWNLOAD_CONCURRENCY);
  assert.deepEqual(h.files, h.descriptor.files.map(h.source));
  assert.deepEqual(h.saved.at(-1), h.files);
  assert.deepEqual(h.progress.map(([n]) => n), Array.from({ length: 10 }, (_, i) => i));
});

test('large LCO transfers favor recent originals while checkpoints retain manifest order', async () => {
  for (const kind of ['lco-directory', 'liverpool-directory']) {
    const h = directoryTransferFixture(24, kind), requested = [];
    if (kind === 'liverpool-directory') {
      for (const frame of h.descriptor.files) frame.path = `science/h_e_20201221_117_${frame.index}_1_1.fits.gz`;
    }
    const original = structuredClone(h.descriptor.files);
    h.files[22] = h.source(original[22]);
    h.options.download = async frame => { requested.push(frame.index); return h.source(frame); };
    await downloadDirectoryFrames(h.options);
    const indices = original.map(frame => frame.index).filter(index => index !== 22);
    assert.deepEqual(requested, kind === 'lco-directory' ? [...indices.slice(0,4), ...indices.slice(4).reverse()] : indices);
    assert.deepEqual(h.descriptor.files, original);
    assert.deepEqual(h.files, original.map(h.source));
    assert.deepEqual(h.saved.at(-1), h.files);
    for (const snapshot of h.saved) snapshot.forEach((file, i) => assert.deepEqual(file, h.source(original[i])));
  }
});

test('resume skips verified saved originals and replaces only missing or mismatched files', async () => {
  const h = directoryTransferFixture(4), requested = [];
  h.files.push(...h.descriptor.files.map(h.source));
  h.files[1].sha256 = 'bad';
  h.options.readCached = async file => { if (file.file === 'stored-2') throw Error('Evicted'); };
  h.options.download = async frame => { requested.push(frame.index); return { ...h.source(frame), file: `replacement-${frame.index}` }; };
  await downloadDirectoryFrames(h.options);
  assert.deepEqual(requested.sort(), [1, 2]);
  assert.equal(h.files[0].file, 'stored-0');
  assert.equal(h.files[3].file, 'stored-3');
  assert.deepEqual(h.removed.sort(), ['stored-1', 'stored-2']);
});

test('first failed download cancels and drains siblings before rejecting, preserving completed originals', async () => {
  const h = directoryTransferFixture(), gates = Array.from({ length: 4 }, transferDeferred), stopped = [], started = [];
  const failure = Error('An original frame failed its integrity check');
  h.options.download = async (frame, signal) => {
    started.push(frame.index);
    if (frame.index === 0) return h.source(frame);
    if (frame.index === 1) { await gates[1].promise; throw failure; }
    await new Promise(resolve => signal.addEventListener('abort', resolve, { once: true }));
    await gates[frame.index % 4].promise;
    stopped.push(frame.index); signal.throwIfAborted();
  };
  const pending = downloadDirectoryFrames(h.options);
  const result = pending.then(() => 'success', error => error);
  await transferTick();
  gates[1].resolve(); await transferTick();
  let settled = false; pending.catch(() => { settled = true; });
  await transferTick(); assert.equal(settled, false);
  gates.forEach(g => g.resolve());
  assert.equal(await result, failure);
  assert.ok(stopped.length > 0);
  assert.equal(h.files[0].file, 'stored-0');
  assert.ok(started.length <= 5);
});

test('cancelling aborts every stream and waits for cleanup before returning', async () => {
  const h = directoryTransferFixture(), stopped = [], cleanup = transferDeferred();
  h.options.download = async (frame, signal) => {
    await new Promise(resolve => signal.addEventListener('abort', resolve, { once: true }));
    await cleanup.promise; stopped.push(frame.index); signal.throwIfAborted();
  };
  const pending = downloadDirectoryFrames(h.options), result = pending.catch(error => error);
  await transferTick(); h.controller.abort(); await transferTick();
  assert.equal(stopped.length, 0);
  cleanup.resolve();
  assert.equal((await result).name, 'AbortError');
  assert.equal(stopped.length, ORIGINAL_DOWNLOAD_CONCURRENCY);
  assert.equal(h.saved.length, 0);
});

test('a frame that fails while the site restarts is tried again instead of ending the transfer', async () => {
  const h = directoryTransferFixture(4); h.options.retryDelays = [0, 0, 0];
  const restart = Object.assign(Error('Could not download this original frame. Service unavailable. Try again shortly.'), { status: 502 });
  const tries = new Map();
  h.options.download = async frame => {
    const n = (tries.get(frame.index) ?? 0) + 1; tries.set(frame.index, n);
    //frame one hits restart then dropped connection
    if (frame.index === 1 && n === 1) throw restart;
    if (frame.index === 1 && n === 2) throw new TypeError('network error');
    return h.source(frame);
  };
  await downloadDirectoryFrames(h.options);
  assert.ok(h.files.every(Boolean));
  assert.equal(tries.get(1), 3);
  assert.equal(passingTransferFailure(Object.assign(Error('busy'), { status: 503 })), true);
  assert.equal(passingTransferFailure(Object.assign(Error('timed out'), { status: 504 })), true);
  //refusal or failed integrity is not passing
  assert.equal(passingTransferFailure(Object.assign(Error('Only an observation waiting for review can move to this browser.'), { status: 409 })), false);
  assert.equal(passingTransferFailure(Error('An original frame failed its integrity check.')), false);
  assert.equal(passingTransferFailure(new DOMException('stopped', 'AbortError')), false);
});

test('a frame refused, or still failing after every pause, ends the transfer', async () => {
  const refused = directoryTransferFixture(2); refused.options.retryDelays = [0, 0];
  const refusal = Object.assign(Error('Only an observation waiting for review can move to this browser.'), { status: 409 });
  let calls = 0;
  refused.options.download = async frame => { calls++; if (frame.index === 0) throw refusal; return refused.source(frame); };
  await assert.rejects(downloadDirectoryFrames(refused.options), error => error === refusal);
  assert.equal(calls <= 2, true);
  const down = directoryTransferFixture(1); down.options.retryDelays = [0, 0];
  const outage = Object.assign(Error('Service unavailable'), { status: 502 });
  let attempts = 0;
  down.options.download = async () => { attempts++; throw outage; };
  await assert.rejects(downloadDirectoryFrames(down.options), error => error === outage);
  assert.equal(attempts, 3);
});

test('checkpoint failures roll back and remove the unsaved file without poisoning sibling checkpoints', async () => {
  const h = directoryTransferFixture(4), failure = Error('Disk full');
  let active = 0, peak = 0, calls = 0;
  h.options.checkpoint = async () => {
    peak = Math.max(peak, ++active); const first = calls++ === 0;
    await transferTick(); active--;
    if (first) throw failure;
    h.saved.push(structuredClone(h.files));
  };
  await assert.rejects(downloadDirectoryFrames(h.options), error => error === failure);
  assert.equal(peak, 1);
  assert.equal(h.files[0], undefined);
  assert.deepEqual(h.removed, ['stored-0']);
  for (const snapshot of h.saved) assert.equal(snapshot[0], undefined);
  assert.ok(h.files.slice(1).every(Boolean));
});

test('invalid manifest members or totals reject before starting any transfers', async () => {
  for (const corrupt of [h => { h.descriptor.files[1].index = 0; }, h => { h.descriptor.files[1].path = h.descriptor.files[0].path; },
    h => { h.descriptor.files[0].sha256 = 'bad'; }, h => { h.descriptor.source_size++; }]) {
    const h = directoryTransferFixture(); let downloads = 0; h.options.download = async () => { downloads++; };
    corrupt(h);
    await assert.rejects(downloadDirectoryFrames(h.options), /Invalid original frame manifest/);
    assert.equal(downloads, 0);
  }
});

const plateRequest = { reference_file: 'frame.fits', revision: 'rev', planet_name: 'WASP-33 b', calibrated: false };
const plateUrl = '/api/jobs/job/selection/solve?' + new URLSearchParams({ ...plateRequest, calibrated: 'false' });
const startPlate = (h, signal) => h.workspace.fetch(plateUrl, { method: 'POST', body: JSON.stringify(plateRequest), signal });
async function waitForLocalPlate(h) {
  for (let i = 0; i < 30; i++) {
    const worker = h.workers.at(-1);
    if (!worker?.terminated && worker?.pending?.command === 'solve-local') return worker;
    await new Promise(setImmediate);
  }
  assert.fail('Local plate solve did not start');
}

test('local plate-solving status streams while WASM is busy, and Stop preserves review and rejects late output', async () => {
  const h = browserAdapter({ holdLocalSolve: true });
  const snapshot = new Blob([new Uint8Array([5, 6, 7])]); h.workspace.snapshots.set('job', snapshot);
  const post = startPlate(h), worker = await waitForLocalPlate(h);
  worker.onmessage({ data: { event: 'progress', message: 'Matching 35 image stars to 42 catalog stars…' } });
  worker.onmessage({ data: { event: 'progress', log: 'Verifying held-out stars' } });
  const live = await (await h.workspace.fetch(plateUrl)).json();
  assert.equal(live.state, 'solving'); assert.equal(live.frame_review_revision, 'rev');
  assert.match(live.progress.at(-1).message, /35 image stars/);
  assert.match(live.solver_log, /held-out stars/); assert.ok(live.started_at && live.last_checked_at);
  const stopped = await (await h.workspace.fetch(plateUrl, { method: 'DELETE' })).json();
  assert.equal(stopped.state, 'cancelled'); assert.equal(worker.terminated, true);
  assert.equal(h.job.state, 'ready'); assert.equal(h.workspace.files.get('job'), h.file);
  assert.equal(h.workspace.snapshots.get('job'), snapshot);
  assert.equal((await post).status, 422);
  worker.onmessage({ data: { id: worker.pending.id, result: { ...plateRequest, state: 'succeeded' } } });
  worker.onmessage({ data: { event: 'progress', log: 'stale message' } });
  assert.equal((await (await h.workspace.fetch(plateUrl)).json()).state, 'cancelled');
  assert.equal(h.networkCalls.filter(call => call.url.includes('/solve?')).length, 0);
  const retry = startPlate(h), replacement = await waitForLocalPlate(h);
  assert.notEqual(replacement, worker);
  const remount = h.commands.find(command => command.worker === 1 && command.command === 'mount');
  assert.equal(remount.snapshot, snapshot);
  replacement.onmessage({ data: { event: 'progress', message: 'Verified solution' } });
  replacement.onmessage({ data: { id: replacement.pending.id, result: { ...plateRequest, frame_review_revision: 'rev', state: 'succeeded', solver: 'gaia-pattern' } } });
  const result = await (await retry).json();
  assert.equal(result.state, 'succeeded'); assert.match(result.progress.at(-1).message, /Verified/);
  assert.equal(h.job.state, 'ready'); h.workspace.dispose();
});

test('aborting a local solve interrupts the worker instead of leaving invisible computation running', async () => {
  const h = browserAdapter({ holdLocalSolve: true }), controller = new AbortController();
  const post = startPlate(h, controller.signal), worker = await waitForLocalPlate(h);
  controller.abort();
  assert.equal((await post).status, 422); assert.equal(worker.terminated, true);
  assert.equal(h.workspace.active, null); assert.equal(h.job.state, 'ready');
  assert.equal((await (await h.workspace.fetch(plateUrl)).json()).state, 'cancelled');
  h.workspace.dispose();
});

const fastPlateTimers = {
  setTimeout(callback, delay) { return delay === 1500 ? queueMicrotask(callback) : setTimeout(callback, delay); },
  clearTimeout,
};

test('a transient readiness failure reuses the sequence once before plate solving', async () => {
  for (const status of [502, 503, 504, 409, 429, 'persistent', 'retry-after']) {
    const bodies = [];
    const h = browserAdapter({ timers: fastPlateTimers, networkOverride: (url, init) => {
      if (url.endsWith('/status')) {
        bodies.push(init.body);
        if (bodies.length === 1 || status === 'persistent') return Response.json({ error: 'Unavailable' }, {
          status: typeof status === 'number' ? status : 503,
          headers: status === 'retry-after' ? { 'Retry-After': '15' } : {},
        });
      }
      if (url.includes('/solve?')) return Response.json({ state: 'queued' });
    } });
    const result = await startPlate(h);
    const recovered = [502, 503, 504].includes(status);
    assert.equal(result.ok, recovered);
    assert.equal(bodies.length, recovered || status === 'persistent' ? 2 : 1);
    assert.equal(new Set(bodies).size, 1);
    assert.equal(h.commands.filter(c => c.command === 'solve-local').length, Number(recovered));
    h.workspace.dispose();
  }
});

test('an unavailable solver reply checks the same request before resending an idle upload', async () => {
  for (const outcome of ['idle', 'accepted', 'different', 'unreachable', 'persistent', 'forced']) {
    const calls = [];
    const h = browserAdapter({ timers: fastPlateTimers, networkOverride: (url, init) => {
      if (!url.includes('/solve?')) return;
      calls.push({ url, init });
      const request = JSON.parse(new URL(url, 'https://example.test').searchParams.get('context'));
      if (init.method === 'GET') {
        if (outcome === 'unreachable') return Response.json({ error: 'Unavailable' }, { status: 503 });
        if (outcome === 'accepted' || outcome === 'different') return Response.json({
          state: 'solving', request_id: outcome === 'accepted' ? request.request_id : 'another',
        });
        return Response.json({ state: 'idle' });
      }
      if (calls.length === 1 || outcome === 'persistent') return Response.json({ error: 'Could not synchronize browser results.' }, { status: 503 });
      return Response.json({ state: 'queued', request_id: request.request_id });
    } });
    const response = await h.workspace.fetch(plateUrl, { method: 'POST', body: JSON.stringify({ ...plateRequest, force: outcome === 'forced' }) });
    assert.equal(response.ok, ['idle', 'accepted'].includes(outcome), outcome);
    const resend = ['idle', 'persistent'].includes(outcome);
    assert.deepEqual(calls.map(c => c.init.method), outcome === 'forced' ? ['POST'] : resend ? ['POST', 'GET', 'POST'] : ['POST', 'GET']);
    assert.equal(new Set(calls.map(c => c.url)).size, 1);
    if (resend) assert.equal(calls[0].init.body, calls[2].init.body);
    if (outcome === 'accepted') assert.equal((await response.json()).state, 'solving');
    h.workspace.dispose();
  }
});

test('stopping during a readiness retry cancels the delay before any image is sent', async () => {
  let waiting = false;
  const h = browserAdapter({ timers: {
    setTimeout(callback, delay) {
      if (delay === 1500) waiting = true;
      return setTimeout(callback, delay);
    }, clearTimeout,
  }, networkOverride: url => url.endsWith('/status') ? Response.json({ error: 'Unavailable' }, { status: 503 }) : undefined });
  const post = startPlate(h);
  for (let i = 0; i < 30 && !waiting; i++) await new Promise(setImmediate);
  assert.equal(waiting, true);
  await h.workspace.fetch(plateUrl, { method: 'DELETE' });
  assert.equal((await post).status, 422);
  assert.equal(h.networkCalls.filter(call => call.url.endsWith('/status')).length, 1);
  assert.equal(h.workers.length, 0);
  h.workspace.dispose();
});

test('Stop during solver preparation prevents a later mount or solve', async () => {
  let releaseStatus;
  const h = browserAdapter({ networkOverride: (url) => url.endsWith('/status') ? new Promise(resolve => { releaseStatus = () => resolve(Response.json({})); }) : undefined });
  const post = startPlate(h);
  for (let i = 0; i < 30 && !releaseStatus; i++) await new Promise(setImmediate);
  assert.ok(releaseStatus);
  assert.equal((await (await h.workspace.fetch(plateUrl)).json()).state, 'queued');
  assert.equal((await (await h.workspace.fetch(plateUrl, { method: 'DELETE' })).json()).state, 'cancelled');
  releaseStatus(); assert.equal((await post).status, 422);
  assert.equal(h.workers.length, 0); assert.equal(h.job.state, 'ready'); h.workspace.dispose();
});

test('Stop bypasses an assisted upload and aborts its request before cancelling the remote solver', async () => {
  const h = browserAdapter({ networkOverride: (url, init) => url.includes('/solve?') && init.method === 'DELETE'
    ? Response.json({ ...plateRequest, frame_review_revision: 'rev', state: 'cancelled' }) : undefined });
  const post = startPlate(h); await h.waitForSolve();
  assert.equal((await (await h.workspace.fetch(plateUrl)).json()).state, 'uploading');
  const stopped = await (await h.workspace.fetch(plateUrl, { method: 'DELETE' })).json();
  assert.equal(stopped.state, 'cancelled');
  const upload = h.networkCalls.find(call => call.url.includes('/solve?') && call.init.method === 'POST');
  assert.equal(upload.init.signal.aborted, true);
  const cancel = h.networkCalls.find(call => call.url.includes('/solve?') && call.init.method === 'DELETE');
  const uploadContext = JSON.parse(new URL(upload.url, 'https://example.test').searchParams.get('context'));
  const cancelContext = JSON.parse(new URL(cancel.url, 'https://example.test').searchParams.get('context'));
  assert.ok(uploadContext.request_id); assert.equal(uploadContext.request_id, cancelContext.request_id);
  assert.equal(h.job.state, 'ready');
  h.releaseSolve(); assert.equal((await post).status, 422);
  assert.equal((await (await h.workspace.fetch(plateUrl)).json()).state, 'cancelled');
  h.workspace.dispose();
});

test('Stop during the reference mount terminates it and permits a clean retry', async () => {
  const h = browserAdapter({ holdMount: true });
  const post = startPlate(h);
  for (let i = 0; i < 30 && !h.workers.at(-1)?.pending; i++) await new Promise(setImmediate);
  const worker = h.workers.at(-1); assert.equal(worker.pending.command, 'mount');
  assert.equal((await (await h.workspace.fetch(plateUrl, { method: 'DELETE' })).json()).state, 'cancelled');
  assert.equal((await post).status, 422); assert.equal(worker.terminated, true);
  assert.equal(h.workspace.mounting, null); assert.equal(h.workspace.mounted, null);
  assert.equal(h.job.state, 'ready'); h.workspace.dispose();
});


function controlBus() {
  const channels = new Set();
  return class Channel {
    constructor(name) { this.name = name; channels.add(this); }
    postMessage(data) {
      for (const peer of channels) if (peer !== this && peer.name === this.name)
        queueMicrotask(() => { if (channels.has(peer)) peer.onmessage?.({data:structuredClone(data)}); });
    }
    close() { channels.delete(this); }
  };
}

test('Use this tab saves idle review state before releasing the owner and retires competing waiters', async () => {
  const channel = controlBus(), owner = browserAdapter({channel}), waiting = browserAdapter({channel}), other = browserAdapter({channel}), queued = browserAdapter({channel});
  for (const h of [owner, waiting, queued]) h.workspace.observationId = 'job';
  other.workspace.observationId = 'another-job';
  owner.workspace.ownsWorkspaceLock = true;
  for (const h of [owner, waiting, other, queued]) h.workspace.listenForStop();
  await owner.workspace.fetch('/api/jobs/job/frames/0');
  const events = [];
  owner.workspace.save = async () => { await new Promise(setImmediate); events.push('saved'); };
  owner.workspace.releaseLocks.push(() => { events.push('released'); waiting.workspace.grantControl(); });
  await waiting.workspace.takeControl();
  assert.deepEqual(events, ['saved','saved','released']);
  assert.equal(owner.workspace.controlTransferred, true); assert.equal(owner.workers[0].terminated, true);
  assert.equal(queued.workspace.controlTransferred, true);
  assert.equal(other.workspace.disposed, false); assert.equal(waiting.workspace.disposed, false);
  assert.equal(owner.workspace.files.get('job'), owner.file);
  assert.deepEqual([...new Uint8Array(await owner.workspace.snapshots.get('job').arrayBuffer())], [1,2,3]);
  assert.equal((await owner.workspace.fetch('/api/jobs/job/run', {method:'POST',body:'{}'})).status, 409);
  for (const h of [owner, waiting, other, queued]) h.workspace.dispose();
});

test('taking control stops an active Local calculation and preserves its saved input and checkpoint', async () => {
  const channel = controlBus(), owner = browserAdapter({channel}), waiting = browserAdapter({channel});
  for (const h of [owner,waiting]) { h.workspace.observationId = 'job'; h.workspace.listenForStop(); }
  owner.workspace.ownsWorkspaceLock = true; owner.workspace.active = 'job'; owner.job.state = 'running';
  const snapshot = new Blob(['saved review']); owner.workspace.snapshots.set('job', snapshot);
  const calculation = owner.workspace.rpc('reduce', owner.job); void calculation.catch(() => {});
  owner.workspace.releaseLocks.push(() => waiting.workspace.grantControl());
  await waiting.workspace.takeControl();
  await assert.rejects(calculation, /stopped/);
  assert.equal(owner.job.state, 'cancelled'); assert.equal(owner.workspace.active, null);
  assert.equal(owner.workspace.snapshots.get('job'), snapshot); assert.equal(owner.workspace.files.get('job'), owner.file);
  assert.equal(owner.workers[0].terminated, true);
  owner.workspace.dispose(); waiting.workspace.dispose();
});

test('unresponsive owners time out with a retryable error and closing a waiter cancels the request', async () => {
  const callbacks = [], channel = controlBus();
  const timers = {setTimeout: callback => {callbacks.push(callback);return callback;}, clearTimeout() {}};
  const h = browserAdapter({channel,timers}); h.workspace.observationId = 'job'; h.workspace.waitingForLock = true;
  h.workspace.listenForStop();
  const request = h.workspace.takeControl(); callbacks[0]();
  await assert.rejects(request, /did not respond/);
  assert.equal(h.workspace.disposed, false); assert.equal(h.workspace.waitingForLock, true);
  const retry = h.workspace.takeControl(); h.workspace.dispose();
  await assert.rejects(retry, /closed/);
});

test('relinquished controllers cannot persist queued stale state after the next tab takes over', async () => {
  const h = browserAdapter();
  let release;
  h.workspace.checkpointing = new Promise(resolve => { release = resolve; });
  const queued = h.originalSave(h.job);
  h.workspace.dispose(); release();
  await queued;
  await h.originalSave(h.job);
});

test('isolated recovery ignores legacy record writes and fences queued writes from a superseded generation', async () => {
  const values=new Map(),storage={getItem:key=>values.get(key)??null,setItem:(key,value)=>values.set(key,value)};
  const h=browserAdapter({storage});h.workspace.observationId='job';h.workspace.generation='job';
  const first='recovered:job:first',second='recovered:job:second';
  values.set('exoplanet-browser-generation:job',first);
  const {currentRecord,encodedRecord,observationStore}=h.persistence;
  const raw={id:'job',job:{id:'job',state:'running'}};
  const recovered={id:first,job:{id:'job',state:'ready',localGeneration:first}};
  assert.equal(currentRecord(raw),undefined);
  assert.equal(currentRecord(recovered).id,'job');
  assert.equal(currentRecord([raw,recovered]).length,1);
  assert.equal(encodedRecord({...recovered,id:'job'}).id,first);
  const writes=[],store=observationStore({get:key=>key,put:record=>{writes.push(record);return record.id;},delete:key=>key});
  assert.equal(store.get('job'),first);assert.equal(store.delete('job'),first);
  assert.equal(store.get('download:owner:job'),'download:owner:job');
  assert.equal(store.put({...recovered,id:'job'}),first);
  values.set('exoplanet-browser-generation:job',second);
  assert.equal(currentRecord(recovered),undefined);
  assert.equal(store.put({...recovered,id:'job'}),first,'A late old-generation write cannot redirect into the new record');
  await h.originalSave(h.job);
  assert.equal(h.workspace.disposed,true);assert.equal(h.workspace.controlTransferred,true);
  assert.equal(writes.length,2);h.workspace.dispose();
});

test('taking over a frozen archive prefetch isolates the new copy before any local observation was saved', async () => {
  const values=new Map(),storage={getItem:key=>values.get(key)??null,setItem:(key,value)=>values.set(key,value)};
  const h=browserAdapter({storage});h.workspace.observationId='33333333-3333-4333-8333-333333333333';
  h.useSavedRecords(undefined);
  await h.workspace.recoverSavedObservation();
  assert.ok(values.get('exoplanet-browser-generation:'+h.workspace.observationId).startsWith('recovered:'+h.workspace.observationId+':'));
  assert.equal(h.workspace.files.get('job'),h.file,'Recovery preserves unrelated original inputs');
  h.workspace.dispose();
});


test('the workspace hook releases idle background workers and replaces relinquished controllers', async () => {
  const exports = {}, states = [], clients = [];
  class Workspace {
    preparationStatus() {}
    jobs = new Map(); waitingForLock = false; controlTransferred = false; message = 'Ready';
    isBusy() { return this.busy; }
    canRelease() { return !this.isBusy() && !this.reporting; }
    constructor(user, id) { this.user = user; this.observationId = id; clients.push(this); }
    async initialize() {}
    async importObservation(id) { const job = {id,state:'ready'}; this.jobs.set(id,job);return job; }
    startStaged() {} dispose() {this.disposed=true;} async takeControl() {this.requested=true;}
  }
  const react = {useState(initial) {const i=states.length;states.push(initial);return [initial,v=>{states[i]=typeof v==='function'?v(states[i]):v;}];},
    useRef:current=>({current}),useCallback:callback=>callback,useEffect(){}};
  const source = ts.transpileModule(readFileSync(new URL('../src/components/browser-observation-workspace.tsx',import.meta.url),'utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText;
  vm.runInNewContext(source,{exports,require:name=>workspaceStubs[name]??(name==='@/lib/reduction-progress'?{reductionProgress}:name==='react'?react:name==='./keep-running'?{useKeepRunningTasks(){}}:
    name.includes('services/browser_runner/client')?{BrowserWorkspace:Workspace}:name==='@/lib/api-response'?{ApiResponseError,apiErrorMessage:e=>e.message}:{})});
  const hook=exports.useBrowserWorkspace({id:'owner',observerCode:'TEST'});
  await hook.open('job');const old=clients[0];old.controlTransferred=true;old.message='Control moved to another tab.';old.onChange();
  assert.equal(states[2],null);assert.equal(states[6],true);
  await hook.takeControl('job');assert.equal(clients.length,2);assert.equal(clients[1].requested,true);
  assert.equal(states[2],clients[1]);assert.equal(states[6],false);
  assert.equal(hook.release('job'), false);
  const background = await hook.acquire('background');
  background.busy = true;
  assert.equal(hook.release('background'), false);
  assert.equal(states[0].find(job => job.id === 'background').controlledHere, true);
  background.busy = false;
  background.reporting = true;
  assert.equal(hook.release('background'), false);
  assert.equal(background.disposed, undefined);
  background.reporting = false;
  assert.equal(hook.release('background'), true);
  assert.equal(background.disposed, true);
  assert.equal(states[0].find(job => job.id === 'background').controlledHere, undefined);
  assert.equal(states[2], clients[1]);
});

test('Use this tab replaces an unresponsive waiting controller with isolated recovery', async () => {
  const exports = {}, states = [], clients = [];
  class Unavailable extends Error {}
  class Workspace {
    preparationStatus() {}
    jobs = new Map(); waitingForLock = true; message = 'Waiting';
    constructor(user,id) {this.observationId=id;clients.push(this);}
    async initialize(options) {
      this.options=options;
      if (!options.forceControl) await new Promise((_,reject)=>{this.close=()=>reject(Error('closed'));});
      this.waitingForLock=false;
    }
    async takeControl() {throw new Unavailable('The other tab did not respond.');}
    dispose() {this.disposed=true;this.close?.();}
    async importObservation(id) {const job={id,state:'ready'};this.jobs.set(id,job);return job;}
    startStaged() {}
  }
  const react={useState(initial){const i=states.length;states.push(initial);return [initial,v=>{states[i]=typeof v==='function'?v(states[i]):v;}];},
    useRef:current=>({current}),useCallback:callback=>callback,useEffect(){}};
  const source=ts.transpileModule(readFileSync(new URL('../src/components/browser-observation-workspace.tsx',import.meta.url),'utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText;
  vm.runInNewContext(source,{exports,require:name=>workspaceStubs[name]??(name==='@/lib/reduction-progress'?{reductionProgress}:name==='react'?react:name==='./keep-running'?{useKeepRunningTasks(){}}:
    name.includes('services/browser_runner/client')?{BrowserWorkspace:Workspace,BrowserControlUnavailable:Unavailable}:name==='@/lib/api-response'?{ApiResponseError,apiErrorMessage:e=>e.message}:{})});
  const hook=exports.useBrowserWorkspace({id:'owner',observerCode:'TEST'});
  await hook.takeControl('job');
  assert.equal(clients.length,2);assert.equal(clients[0].disposed,true);
  assert.equal(clients[1].options.forceControl,true);assert.equal(states[2],clients[1]);assert.equal(states[3],'');
});

test('recovery opens a result completed in the old tab without starting a worker or uploading over it', async () => {
  const result={id:'job',state:'succeeded',artifacts:[{kind:'plot',path:'output/saved.png'}],progress:100};
  const h=browserAdapter({networkOverride:(url)=>url==='/api/browser/jobs'
    ? Response.json({completed:true,attempt:'finished-attempt',job:result})
    : url.includes('/artifacts/') ? new Response(new Blob(['saved plot'],{type:'image/png'})) : undefined});
  h.job.registered=false;h.job.takeControl=true;h.job.attempt='recovery-attempt';
  await assert.rejects(h.workspace.run(h.job,{}),/new observation/);
  assert.equal(h.job.state,'succeeded');assert.equal(h.job.accountResults,true);assert.equal(h.job.synced,true);
  assert.equal(h.job.attempt,'finished-attempt');assert.equal(h.job.takeControl,undefined);
  await h.workspace.loadArtifacts(h.job);
  assert.equal(h.workspace.urls.size,1);assert.equal(h.workers.length,0);
  assert.equal(await (await h.workspace.fetch('/api/jobs/job/artifacts/output/saved.png')).text(),'saved plot');
  await h.workspace.syncResults(h.job);
  assert.equal(h.networkCalls.filter(call=>call.url.endsWith('/results')).length,0);h.workspace.dispose();
});

test('the waiting screen exposes Use this tab and keeps transfer errors retryable', async () => {
  const exports={},slots=[];let cursor=0,calls=0;
  const jsx=(type,props)=>({type,props});
  const react={useState(initial){const i=cursor++;slots[i]??={value:initial};return [slots[i].value,value=>{slots[i].value=value;}];},useEffect(){}};
  const source=ts.transpileModule(readFileSync(new URL('../src/components/browser-observation-workspace.tsx',import.meta.url),'utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText;
  vm.runInNewContext(source,{exports,require:name=>workspaceStubs[name]??(name==='react'?react:name==='react/jsx-runtime'?{jsx,jsxs:jsx}:name==='@/lib/reduction-progress'?{reductionProgress}:name==='@/lib/api-response'?{apiErrorMessage:e=>e.message}:{})});
  const props={workspace:null,waitingForLock:true,openingMessage:'This observation is open in another tab.',onTakeControl:async()=>{calls++;throw Error('The other tab did not respond. Retry.');}};
  const render=()=>{cursor=0;return exports.BrowserObservationWorkspace(props);};
  const nodes=value=>Array.isArray(value)?value.flatMap(nodes):value&&typeof value==='object'?[value,...nodes(value.props?.children)]:[];
  const button=nodes(render()).find(n=>n.type==='button');assert.equal(button.props.children,'Use this tab');button.props.onClick();
  assert.equal(nodes(render()).find(n=>n.type==='button').props.disabled,true);
  await new Promise(setImmediate);
  const tree=nodes(render());assert.equal(calls,1);assert.equal(tree.find(n=>n.type==='button').props.disabled,false);
  assert.match(tree.find(n=>n.props?.role==='alert').props.children,/did not respond/);
});

test('control handoff drains an aborted import before releasing its observation lock', async () => {
  const channel=controlBus(),owner=browserAdapter({channel}),waiting=browserAdapter({channel});
  for(const h of [owner,waiting]){h.workspace.observationId='job';h.workspace.listenForStop();}
  owner.workspace.ownsWorkspaceLock=true;
  let cleaned,aborted=false,released=false;
  const cleanup=new Promise(resolve=>{cleaned=resolve;});
  owner.workspace.importOriginal=async(_id,signal)=>{
    await new Promise(resolve=>signal.addEventListener('abort',()=>{aborted=true;resolve();},{once:true}));
    await cleanup;return owner.job;
  };
  const opening=owner.workspace.importObservation('job');void opening.catch(()=>{});
  owner.workspace.releaseLocks.push(()=>{released=true;waiting.workspace.grantControl();});
  const transfer=waiting.workspace.takeControl();
  for(let i=0;i<20&&!aborted;i++)await new Promise(setImmediate);
  assert.equal(aborted,true);assert.equal(released,false);
  cleaned();await transfer;assert.equal(await opening,owner.job);
  assert.equal(released,true);assert.equal(owner.workspace.files.get('job'),owner.file);
  owner.workspace.dispose();waiting.workspace.dispose();
});


test('taking control during completed-result finalization preserves the finished result', async () => {
  const channel=controlBus(),owner=browserAdapter({channel}),waiting=browserAdapter({channel});
  for(const h of [owner,waiting]){h.workspace.observationId='job';h.workspace.listenForStop();}
  owner.workspace.ownsWorkspaceLock=true;
  await owner.workspace.fetch('/api/jobs/job/frames/0');
  owner.job.state='succeeded';owner.job.artifacts=[{kind:'plot',path:'output/finished.png'}];owner.workspace.active='job';
  owner.workspace.cancel=async()=>{throw Error('A completed result must not be cancelled');};
  owner.workspace.releaseLocks.push(()=>waiting.workspace.grantControl());
  await waiting.workspace.takeControl();
  assert.equal(owner.job.state,'succeeded');assert.equal(owner.job.artifacts[0].path,'output/finished.png');
  assert.ok(owner.workspace.snapshots.get('job'));owner.workspace.dispose();waiting.workspace.dispose();
});


test('taking control during optional preview work keeps the observation ready for review', async () => {
  const channel=controlBus(),owner=browserAdapter({channel}),waiting=browserAdapter({channel});
  for(const h of [owner,waiting]){h.workspace.observationId='job';h.workspace.listenForStop();}
  owner.workspace.ownsWorkspaceLock=true;owner.workspace.active='job';owner.job.registered=true;
  owner.workspace.snapshots.set('job',new Blob(['review checkpoint']));
  owner.workspace.releaseLocks.push(()=>waiting.workspace.grantControl());
  await waiting.workspace.takeControl();
  assert.equal(owner.job.state,'ready');assert.equal(owner.workspace.active,null);
  assert.deepEqual(owner.networkCalls.filter(call=>call.url.endsWith('/status')).map(call=>JSON.parse(call.init.body).state),['ready']);
  assert.equal(await owner.workspace.snapshots.get('job').text(),'review checkpoint');
  owner.workspace.dispose();waiting.workspace.dispose();
});

test('Local preparation reuses its warmed interpreter and inspection without adopting the account before selection', async () => {
  const h = browserAdapter({holdPreparation:true});
  Object.assign(h.job, {preparedOnly:true,registered:false,pendingInspection:true});
  h.workspace.importOriginal = async () => h.job;
  const rpc = h.workspace.rpc.bind(h.workspace);
  h.workspace.rpc = (command, job, ...args) => command === 'review' ? Promise.resolve({revision:'rev'}) : rpc(command,job,...args);
  const warmPreparation = h.workspace.prepareObservation(h.job.id, false);
  assert.deepEqual(h.commands.map(item => item.command), ['warmup']);
  await warmPreparation;
  await h.workspace.prepareObservation(h.job.id, true);
  assert.equal(h.workers.length,1,'Mount must retain the warmed interpreter');
  assert.equal(h.job.state,'ready');
  assert.equal(h.job.preparedOnly,true);
  assert.equal(h.networkCalls.length,0,'Private preparation cannot adopt, register, or publish status');
  assert.equal(h.commands.filter(item => item.command === 'inspect').length,1);
  assert.ok(h.workers[0].preparationPending,'Optional frames may still be preparing when Local opens');
  await h.workspace.syncStatus(h.job); await h.workspace.syncResults(h.job);
  assert.equal(h.networkCalls.length,0);
  await assert.rejects(h.workspace.run(h.job, {}), /Open this observation locally/);
  h.workspace.startStaged(h.job);
  await new Promise(setImmediate);
  assert.equal(h.job.preparedOnly,false);
  assert.ok(h.networkCalls.some(call => call.url === '/api/browser/jobs'));
  assert.equal(h.commands.filter(item => item.command === 'inspect').length,1,'Selecting Local must reuse the inspected review');
  h.workspace.dispose();
});

test('waiting for the Local choice preloads prepared frame images and hands each to frame review once', async () => {
  const h = browserAdapter();
  Object.assign(h.job, {preparedOnly:true,registered:false,pendingInspection:true});
  h.workspace.importOriginal = async () => h.job;
  const frames = [0,1,2].map(i => ({path:`${i}.fits`}));
  const rpc = h.workspace.rpc.bind(h.workspace);
  h.workspace.rpc = (command, job, body, ...args) => command === 'review' ? Promise.resolve({revision:'rev',frames})
    : command === 'preparation-local' ? rpc(command, job, body, ...args).then(status => ({...status,
      frames:Object.fromEntries(frames.slice(0, body.index + 1).map(frame => [frame.path, {view:'calibrated'}]))}))
    : command === 'frame' ? rpc(command, job, body, ...args).then(() => ({file:frames[body.index].path, pixels:{data:'pixels'}}))
    : rpc(command, job, body, ...args);
  await h.workspace.prepareObservation(h.job.id, true);
  const loaded = () => h.commands.filter(item => item.command === 'frame');
  for (let i = 0; i < 300 && loaded().length < 3; i++) await new Promise(resolve => setTimeout(resolve, 10));
  assert.deepEqual(loaded().map(item => [item.index, item.view, item.resolution, item.pixel_encoding]),
    [0,1,2].map(index => [index, 'calibrated', 'preview', 'lossless']));
  assert.equal(h.job.preparedOnly, true);
  assert.equal(h.networkCalls.length, 0, 'Preloading images cannot adopt, register, or publish status');
  h.workspace.startStaged(h.job);
  await new Promise(setImmediate);
  const url = '/api/jobs/job/frames/1?view=calibrated&resolution=preview&pixel_encoding=lossless';
  assert.equal((await (await h.workspace.fetch(url, {priority:'low'})).json()).file, '1.fits');
  assert.equal(loaded().length, 3, 'Frame review must receive the preloaded image without another read');
  await h.workspace.fetch(url, {priority:'low'});
  assert.equal(loaded().length, 4, 'A handed-over image leaves the workspace cache');
  h.workspace.dispose();
});

test('selecting Local exposes staged originals before warmup and optional preparation finish', async () => {
  const h=browserAdapter();
  Object.assign(h.job,{preparedOnly:true,registered:false,pendingInspection:true});
  h.workspace.importOriginal=async()=>h.job;
  const rpc=h.workspace.rpc.bind(h.workspace);
  let releaseWarmup;
  h.workspace.rpc=(command,job,...args)=>command==='warmup' ? new Promise(resolve=>{releaseWarmup=resolve;}) : rpc(command,job,...args);
  const preparing=h.workspace.prepareObservation(h.job.id,true);
  const job=await h.workspace.importObservation(h.job.id);
  assert.equal(job,h.job);
  assert.equal(job.pendingInspection,true,'Opening must resolve while warmup is still held');
  h.workspace.startStaged(job);
  releaseWarmup(); await preparing;
  for(let i=0;i<30&&job.state!=='ready';i++)await new Promise(setImmediate);
  assert.equal(job.preparedOnly,false);assert.equal(job.state,'ready');
  assert.equal(h.commands.filter(item=>item.command==='inspect').length,1);
  h.workspace.dispose();
});

test('opening a staged observation retains startup progress already emitted before selection',async()=>{
  const h=browserAdapter({holdMount:true});
  Object.assign(h.job,{preparedOnly:true,pendingInspection:true});
  const mounting=h.workspace.mount(h.job,false);
  const message='Preparing Local · 1 of 9 steps · Loading Python';
  h.workers[0].onmessage({data:{event:'progress',message}});
  h.workspace.startStaged(h.job);
  assert.equal(h.job.message,message);
  assert.equal(h.job.progress,1,'Startup phases must not advance the overall reduction estimate');
  h.workspace.dispose();await assert.rejects(mounting);
});

test('choosing Server stops private preparation without registering or transferring account ownership', async () => {
  const native = {id:'job',state:'ready',sourceName:'MicroObservatory-test.zip'};
  const h=browserAdapter({holdPreparation:true,networkOverride:async url => url === '/api/jobs/job' ? Response.json({job:native}) : undefined});
  Object.assign(h.job,{preparedOnly:true,registered:false,pendingInspection:true});
  h.workspace.importOriginal=async()=>h.job;
  await h.workspace.prepareObservation(h.job.id,true);
  const result=await h.workspace.returnToServer(h.job);
  assert.deepEqual(result,native);
  assert.equal(h.job.state,'ready');
  assert.equal(h.job.preparedOnly,true);
  assert.equal(h.workers[0].terminated,true);
  assert.deepEqual(h.networkCalls.map(call=>call.url),['/api/jobs/job']);
  h.workspace.dispose();
});

test('idle registration reserves spare work and cancels on incoming frames or foreground work', async () => {
  for (const mode of ['idle','denied','new-frame','foreground','abort','close','dispose','low-cores']) {
    const timers = new Map();
    let claims = 0, releases = 0;
    const h = browserAdapter({
      timers: {
        setTimeout(callback, delay) { timers.set(callback, delay); return callback; },
        clearTimeout(callback) { timers.delete(callback); },
      },
      compute: {
        coresPerObservation: () => mode === 'low-cores' ? 2 : 8,
        claimBackgroundComputation: async () => {
          if (++claims === 2 && mode === 'denied') return null;
          if (claims === 2 && mode === 'foreground') h.workspace.active = h.job.id;
          return () => { releases++; };
        },
      },
    });
    const controller = new AbortController();
    h.workspace.warmInterpreter(h.job.id, false);
    const preparation = h.workspace.prepareDuringDownload(h.job.id, controller.signal);
    const frame = n => preparation.frameReady('science/' + n, { file:h.file, sha256:String(n).repeat(64), key:'a'.repeat(64) });
    frame(1);
    frame(2);
    await h.workspace.downloadFrameWork;
    const archive = h.commands.filter(request => request.command === 'warm-archive-frame');
    assert.deepEqual(archive.map(request => request.alignment), [false, mode !== 'low-cores']);
    if (mode === 'new-frame') { frame(3); await h.workspace.downloadFrameWork; }
    if (mode === 'abort') controller.abort();
    if (mode === 'close') preparation.close();
    if (mode === 'dispose') h.workspace.dispose();
    for (const [callback, delay] of timers) if (delay === 75) callback();
    await h.workspace.downloadFrameWork;
    const expected = mode === 'idle' ? ['2'.repeat(64)] : mode === 'new-frame' ? ['3'.repeat(64)] : [];
    assert.deepEqual(h.commands.filter(request => request.command === 'warm-registration').map(item => item.sha256), expected, mode);
    assert.equal(releases, claims - Number(mode === 'denied'));
    assert.equal(h.workers.length, 1);
    preparation.close();
    if (mode !== 'dispose') h.workspace.dispose();
  }
});

test('registration consumes one idle frame and drops stale or expired pixels', async () => {
  const source = readFileSync(new URL('../services/browser_runner/worker.js', import.meta.url), 'utf8');
  const jobId = '11111111-1111-4111-8111-111111111111', sha256 = 'a'.repeat(64);
  for (const mode of ['idle','busy','expired','wrong-source','wrong-job','failure']) {
    const replies = [], calls = [];
    let timeout;
    const context = vm.createContext({
      Blob, postMessage: value => replies.push(value),
      setTimeout(callback) { timeout = callback; return callback; },
      clearTimeout(callback) { assert.equal(callback, timeout); timeout = undefined; },
      science: {
        FS: { mkdirTree(){}, mount(){}, unmount(){}, filesystems:{WORKERFS:{}} }, globals:{ set(){} },
        runPython(code) {
          if (!code.startsWith('_finish_frame(')) return true;
          calls.push(code);
          if (mode === 'failure') throw Error('unavailable');
          return code === '_finish_frame(True)';
        },
      },
    });
    vm.runInContext(source + '\nboot=Promise.resolve(); initialized=true; diskStore={checkpoint(){}}; python=science; globalThis.rpc=execute;', context);
    await context.rpc({ id:1, jobId, command:'warm-archive-frame', alignment:true, sha256, source:new Blob() });
    assert.equal(calls.length, 0);
    if (mode === 'expired') timeout();
    if (mode === 'busy') await context.rpc({ id:2, jobId, command:'warmup' });
    await context.rpc({ id:3, command:'warm-registration', jobId:mode === 'wrong-job' ? jobId.replace('1','2') : jobId,
      sha256:mode === 'wrong-source' ? 'b'.repeat(64) : sha256 });
    assert.equal(replies.at(-1).result, mode === 'idle', mode);
    assert.equal(timeout, undefined);
    await context.rpc({ id:4, jobId, command:'warm-registration', sha256 });
    assert.equal(replies.at(-1).result, false);
    assert.deepEqual(calls, [mode === 'idle' || mode === 'failure' ? '_finish_frame(True)' : '_finish_frame(False)']);
  }
});

test('only hidden downloads omit playback from warmed frame checks', async () => {
  for (const playback of [undefined, false]) {
    const h = browserAdapter();
    h.workspace.warmInterpreter(h.job.id, playback);
    const preparation = h.workspace.prepareDuringDownload(h.job.id, new AbortController().signal);
    const path = 'science/q_e_20130830_1_5060_1_1.fits.gz';
    preparation.frameReady(path, {file:h.file, sha256:'b'.repeat(64), key:'a'.repeat(64)});
    await h.workspace.downloadFrameWork;
    preparation.close();
    const warmed = h.commands.find(item => item.command === 'warm-archive-frame');
    assert.equal(warmed.path, path);
    assert.equal(warmed.playback, playback);
    assert.equal(warmed.source, h.file);
    h.workspace.dispose();
  }
});

test('idle Auto downloads warm one interpreter and check incoming frames without opening review', async () => {
  for (const promote of [false, true]) {
    const h = browserAdapter();
    h.workspace.jobs.clear();
    let resume, preparing, copies = 0;
    const held = new Promise(resolve => { resume = resolve; });
    h.workspace.prefetchObservation = async id => {
      copies++;
      preparing = h.workspace.prepareDuringDownload(id, new AbortController().signal);
      await held;
      preparing.close();
    };
    h.workspace.importOriginal = async (id, signal, preparedOnly, warm) => {
      if (preparedOnly) {
        assert.equal(warm, false);
        h.workspace.jobs.set(id, h.job);
      }
      return h.job;
    };
    const transfer = h.workspace.prepareObservation(h.job.id, false, promote ? true : "checks-only");
    if (promote) {
      await new Promise(setImmediate);
      assert.equal(h.workers.length, 0);
      void h.workspace.prepareObservation(h.job.id, false, "checks-only");
    }
    await new Promise(setImmediate);
    assert.equal(copies, 1);
    assert.equal(h.workers.length, 1);
    preparing.frameReady('science/one.fits', {file:h.file, sha256:'a'.repeat(64), key:'b'.repeat(64)});
    await h.workspace.downloadFrameWork;
    assert.deepEqual(h.commands.map(entry => entry.command), ['warmup', 'warm-archive-frame']);
    assert.equal(h.commands[1].playback, false);
    resume();
    await transfer;
    await h.workspace.mount(await h.workspace.importObservation(h.job.id, false, "checks-only"), false);
    assert.equal(h.workers.length, 1);
    assert.equal(h.networkCalls.length, 0);
    h.workspace.dispose();
  }
});

test('limited LCO copies cannot open a job, start an interpreter or compete with foreground imports', async () => {
  const h = browserAdapter();
  h.workspace.jobs.clear();
  const copies = [];
  h.workspace.prefetchObservation = async (...args) => { copies.push(args); };
  await h.workspace.prepareObservation(h.job.id, false, 'recent');
  await h.workspace.prepareObservation(h.job.id, true, 'recent');
  h.workspace.importing.set(h.job.id, new AbortController());
  await h.workspace.prepareObservation(h.job.id, false, 'recent');
  h.workspace.importing.clear();
  assert.deepEqual(copies, [[h.job.id, true]]);
  assert.equal(h.workspace.jobs.size, 0);
  assert.equal(h.workers.length, 0);
  assert.equal(h.networkCalls.length, 0);
  h.workspace.dispose();
});

test('failed prefetch releases the idle interpreter without starting a reduction', async () => {
  const h = browserAdapter();
  h.workspace.jobs.clear();
  h.workspace.prefetchObservation = async () => {
    await new Promise(setImmediate);
    throw new Error("archive unavailable");
  };
  await h.workspace.prepareObservation(h.job.id, false, "checks-only");
  assert.deepEqual(h.commands.map(entry => entry.command), ['warmup']);
  assert.equal(h.workers[0].terminated, true);
  assert.equal(h.networkCalls.length, 0);
  h.workspace.dispose();
});

test('a hidden transfer starts one interpreter only when an active lane selects it', async () => {
  for (const warm of [true, 'checks-only']) {
    const h = browserAdapter();
    h.workspace.jobs.delete(h.job.id);
    let release, preparing;
    const held = new Promise(resolve => { release = resolve; });
    h.workspace.importOriginal = async (id, signal, preparedOnly, warm) => {
      if (preparedOnly) {
        assert.equal(warm, false);
        preparing = h.workspace.prepareDuringDownload(id, signal);
        await held;
        preparing.close();
        h.workspace.jobs.set(id, h.job);
      }
      return h.job;
    };
    const transfer = h.workspace.prepareObservation(h.job.id, true, true);
    await new Promise(setImmediate);
    const frame = {file:h.file, sha256:'a'.repeat(64), key:'b'.repeat(64)};
    preparing.frameReady('before.fits', frame);
    assert.equal(h.workers.length, 0);
    const opening = h.workspace.importObservation(h.job.id, false, warm);
    preparing.frameReady('after.fits', frame);
    await h.workspace.downloadFrameWork;
    assert.deepEqual(h.commands.map(item => item.command), ['warmup', 'warm-archive-frame']);
    assert.equal(h.commands[1].path, 'after.fits');
    assert.equal(h.commands[1].playback, warm === true ? undefined : false);
    release();
    await transfer;
    await h.workspace.mount(await opening, false);
    assert.equal(h.workers.length, 1);
    assert.equal(h.networkCalls.length, 0);
    h.workspace.dispose();
  }
});

test('stopping Local during a promoted transfer releases its worker without reopening', async () => {
  for (const started of [false, true]) {
    const h = browserAdapter();
    h.workspace.jobs.delete(h.job.id);
    let imports = 0;
    h.workspace.importOriginal = async (_id, signal) => {
      if (++imports > Number(started)) throw new Error('unexpected import');
      await new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason), {once:true}));
    };
    const transfer = h.workspace.prepareObservation(h.job.id, true, true);
    if (started) await new Promise(setImmediate);
    const opening = h.workspace.importObservation(h.job.id);
    const stopped = assert.rejects(opening, /Opening stopped/);
    await h.workspace.cancel(h.job.id);
    await Promise.all([transfer, stopped]);
    assert.equal(imports, Number(started));
    assert.equal(h.workers[0].terminated, true);
    assert.equal(h.networkCalls.length, 0);
    h.workspace.dispose();
  }
});

test('Local starts during an accepted zip body and releases workers on transfer failure', async () => {
  for (const accepted of [true, false]) {
    const id = crypto.randomUUID();
    let fail;
    const h = browserAdapter({ disk: { browserStorageBudget }, networkOverride: async url => {
      if (!url.includes('/browser-source')) return;
      return new Response(new ReadableStream({start(controller) { fail = () => controller.error(new Error('lost connection')); }}),
        { headers: { 'x-observation-name': 'MicroObservatory-test.zip', 'x-observation-size': '32',
          ...(accepted ? { 'x-browser-source-receipt': 'accepted' } : {}) } });
    } });
    h.useSavedRecords([]);
    const opening = h.workspace.importObservation(id);
    const failed = assert.rejects(opening, accepted ? /lost connection/ : /could not be verified/);
    await new Promise(setImmediate);
    assert.equal(h.workers.length, accepted ? 1 : 0);
    if (accepted) {
      assert.deepEqual(h.commands.map(item => item.command), ['warmup']);
      fail();
    }
    await failed;
    if (accepted) assert.equal(h.workers[0].terminated, true);
    assert.equal(h.workspace.jobs.has(id), false);
    h.workspace.dispose();
  }
});

test('the science worker acknowledges warmup without mounting or dispatching Python work',async()=>{
  const replies=[],context=vm.createContext({postMessage:reply=>replies.push(reply)});
  const source=readFileSync(new URL('../services/browser_runner/worker.js',import.meta.url),'utf8');
  vm.runInContext(source+'\nboot=Promise.resolve();initialized=true;',context);
  context.onmessage({data:{id:7,command:'warmup',jobId:'11111111-1111-4111-8111-111111111111'}});
  await new Promise(setImmediate);
  assert.equal(replies.length,1); assert.equal(replies[0].id,7);assert.equal(replies[0].result,true);
});

test('prepared originals renew an expired adoption receipt with metadata and reject a changed account input',async()=>{
  for(const changed of [false,true]) {
    const h=browserAdapter({networkOverride:async url=>url.includes('/browser-source?') ? Response.json({cached:true},{headers:{
      'x-browser-source-receipt':'renewed-receipt','x-browser-source-sha256':(changed?'b':'a').repeat(64),'x-observation-size':'14',
    }}):undefined});
    Object.assign(h.job,{registered:false,preparedAt:Date.now()-25*60*60_000,sourceSize:14,adoptReceipt:'expired-receipt'});
    if(changed)await assert.rejects(h.workspace.register(h.job),/account input changed/);
    else {
      await h.workspace.register(h.job);
      const adoption=h.networkCalls.find(call=>call.url==='/api/browser/jobs');
      assert.equal(JSON.parse(adoption.init.body).adoptReceipt,'renewed-receipt');
      assert.equal(h.job.preparedAt,undefined);
      Object.assign(h.job,{registered:false,previousAttempt:h.job.attempt,attempt:'new-attempt'});
      await h.workspace.register(h.job);
      assert.equal(h.networkCalls.filter(call=>call.url.includes('/browser-source?')).length,1);
    }
    assert.equal(h.networkCalls[0].url,'/api/jobs/job/browser-source?disk=true&metadata=true');
    assert.equal(h.commands.length,0);
    h.workspace.dispose();
  }
});

test('rejoining an expired browser transfer renews only identical inputs once', async () => {
  const expired = 'The observation changed or its browser transfer expired. Open it again from Observations.';
  for (const mode of ['same', 'changed', 'other', 'repeat', 'moved', 'rename']) {
    let posts = 0, checks = 0;
    const h = browserAdapter({ networkOverride: async (url, init) => {
      if (url === '/api/browser/jobs') {
        posts++;
        if (posts === 1 || mode === 'repeat') return Response.json({
          error: mode === 'other' ? 'This observation belongs to another execution.' : expired,
        }, { status: 409 });
        assert.equal(JSON.parse(init.body).adoptReceipt, 'renewed');
        return Response.json({});
      }
      if (url.endsWith('/browser-source?disk=true&metadata=true')) {
        checks++;
        if (mode === 'moved') h.job.attempt = 'different';
        return Response.json({ cached: true }, { headers: {
          'x-browser-source-receipt': 'renewed', 'x-observation-name': encodeURIComponent(mode === 'rename' ? 'other.zip' : h.job.sourceName),
          'x-browser-source-sha256': (mode === 'changed' ? 'b' : 'a').repeat(64), 'x-observation-size': String(h.job.sourceSize),
        } });
      }
    } });
    Object.assign(h.job, { registered: false, adoptReceipt: 'expired' });
    const result = h.workspace.register(h.job);
    assert.equal(h.workspace.register(h.job), result);
    if (mode === 'same') await result;
    else await assert.rejects(result, /changed|another execution|another tab/);
    assert.equal(h.job.registered, mode === 'same');
    assert.equal(posts, ['same', 'repeat'].includes(mode) ? 2 : 1);
    assert.equal(checks, mode === 'other' ? 0 : 1);
    h.workspace.dispose();
  }
});

test('saving a completed run from an older tab renews the receipt and uploads its existing result once', async () => {
  const h = browserAdapter({networkOverride: async url => url.endsWith('?disk=true&metadata=true')
    ? Response.json({cached:true}, {headers:{
      'x-browser-source-receipt':'new-proof', 'x-browser-source-sha256':'a'.repeat(64), 'x-observation-size':'14',
    }}) : undefined});
  Object.assign(h.job, {registered:false, state:'succeeded', progress:100, previousAttempt:'review',
    preparedAt:Date.now()-25*60*60_000, adoptReceipt:'old-proof'});
  await h.workspace.syncResults(h.job);
  await h.workspace.syncResults(h.job);
  assert.equal(h.job.synced,true);
  assert.equal(h.job.syncError,'');
  const registrations = h.networkCalls.filter(call => call.url === '/api/browser/jobs');
  assert.equal(registrations.length,1);
  assert.equal(JSON.parse(registrations[0].init.body).previousAttempt,'review');
  assert.equal(JSON.parse(registrations[0].init.body).adoptReceipt,'new-proof');
  const uploads = h.networkCalls.filter(call => call.url === '/api/browser/jobs/job/results');
  assert.equal(uploads.length,1);
  assert.equal(uploads[0].init.headers['x-local-attempt'],h.job.attempt);
  assert.equal(h.commands.filter(call => call.command === 'bundle').length,1);
  assert.equal(h.commands.some(call => call.command === 'reduce' || call.command === 'inspect'),false);
  h.workspace.dispose();
});

test('private prepared jobs stay out of the visible account workspace until Local is selected',async()=>{
  const states=[],exports={},clients=new Map();
  class Workspace {
    jobs=new Map();
    constructor(user,id){this.user=user;this.observationId=id;clients.set(id,this);}
    async initialize(){}
    preparationStatus(id){return this.jobs.get(id)?.preparedOnly?'ready':undefined;}
    async prepareObservation(id){this.jobs.set(id,{id,preparedOnly:true,state:'ready'});this.onChange();}
    async importObservation(id,preparedOnly,warm){this.warm=warm;return this.jobs.get(id);}
    startStaged(job){job.preparedOnly=false;}
  }
  const react={useState(initial){const index=states.length;states.push(initial);return[initial,value=>{states[index]=typeof value==='function'?value(states[index]):value;}];},
    useRef:current=>({current}),useCallback:callback=>callback,useEffect(){}};
  const source=ts.transpileModule(readFileSync(new URL('../src/components/browser-observation-workspace.tsx',import.meta.url),'utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText;
  vm.runInNewContext(source,{exports,require:name=>name==='@/lib/reduction-progress'?{reductionProgress}:name==='react'?react:name==='./keep-running'?{useKeepRunningTasks(){}}:
    name.includes('services/browser_runner/client')?{BrowserWorkspace:Workspace}:name==='@/lib/api-response'?{ApiResponseError,apiErrorMessage:error=>error.message}:{}});
  const hook=exports.useBrowserWorkspace({id:'owner',observerCode:'TEST'});
  await hook.prepare('job',true);
  assert.equal(states[0].length,0);assert.equal(states[7].job,'ready');
  await hook.open('job');
  assert.equal(states[0].length,1);assert.equal(states[0][0].preparedOnly,false);
  assert.equal(states[2],clients.get('job'));
  assert.equal(clients.get('job').warm,true);
  await hook.prepare('hidden',true);
  await hook.acquire('hidden');
  assert.equal(clients.get('hidden').warm,'checks-only');
  assert.equal(states[2],clients.get('job'));
});

test('Local source copies report actual streamed bytes while preserving checksum verification and failed-copy cleanup',async t=>{
  const previous=Object.getOwnPropertyDescriptor(globalThis,'navigator');
  const received=[],removed=[],chunks=[];
  const directory={async getDirectoryHandle(){return directory;},async getFileHandle(){return {
    async createWritable(){return new WritableStream({write(chunk){chunks.push(chunk);}});},
    async getFile(){return new File(chunks,'original.zip');},
  };},async removeEntry(name){removed.push(name);}};
  Object.defineProperty(globalThis,'navigator',{configurable:true,value:{storage:{getDirectory:async()=>directory}}});
  t.after(()=>{if(previous)Object.defineProperty(globalThis,'navigator',previous);else delete globalThis.navigator;});
  const bytes=new Uint8Array([1,2,3,4,5,6]),digest=createHash('sha256').update(bytes).digest('hex');
  const stream=()=>new ReadableStream({start(controller){controller.enqueue(bytes.slice(0,2));controller.enqueue(bytes.slice(2,5));controller.enqueue(bytes.slice(5));controller.close();}});
  const source=await writeLocalSource('a'.repeat(64),'original.zip',stream(),6,undefined,digest,true,value=>received.push(value));
  assert.deepEqual(received,[2,5,6]);assert.equal(source.size,6);assert.equal(source.sha256,digest);
  assert.deepEqual(removed,[]);
  await assert.rejects(writeLocalSource('a'.repeat(64),'original.zip',stream(),6,undefined,'b'.repeat(64)),/integrity check/);
  assert.equal(removed.length,1);
});

test('verified frame copies group small packets, retain byte order and discard aborted tails', async t => {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const writes = [], removed = [];
  const directory = {
    async getDirectoryHandle() { return directory; },
    async getFileHandle() { return {
      async createWritable() { return new WritableStream({write(bytes) { writes.push(bytes); }}); },
      async getFile() { return new File(writes, 'frame.fits'); },
    }; },
    async removeEntry(name) { removed.push(name); },
  };
  Object.defineProperty(globalThis, 'navigator', {configurable:true, value:{storage:{getDirectory:async () => directory}}});
  t.after(() => { if (previous) Object.defineProperty(globalThis, 'navigator', previous); else delete globalThis.navigator; });
  const packets = Array.from({length:301}, (_, i) => new Uint8Array(1536).fill(i));
  packets.push(new Uint8Array(300_000).fill(71), new Uint8Array(0), new Uint8Array([5, 6, 7]));
  const input = Buffer.concat(packets);
  const hash = createHash('sha256').update(input).digest('hex');
  const stream = () => new ReadableStream({start(controller) {
    for (const chunk of packets) controller.enqueue(chunk);
    controller.close();
  }});
  const received = [], key = 'c'.repeat(64);
  const file = await writeLocalSource(key, 'frame.fits', stream(), input.length, undefined, hash, true,
    bytes => received.push(bytes));
  assert.equal(file.sha256, hash);
  assert.equal(file.size, input.length);
  assert.equal(received.length, packets.length);
  assert.equal(received.at(-1), input.length);
  assert.ok(writes.length <= 5);
  assert.deepEqual(Buffer.concat(writes), input);
  assert.deepEqual(removed, []);
  writes.length = 0;
  const stop = new AbortController();
  await assert.rejects(writeLocalSource(key, 'frame.fits', stream(), input.length, stop.signal, hash, true,
    () => stop.abort()), {name:'AbortError'});
  assert.equal(removed.length, 1);
  assert.equal(writes.length, 0);
});

test("frame transfer progress is one count of finished frames", () => {
  assert.equal(frameTransferReport(210, 246), "Downloading frames 210 of 246");
  assert.deepEqual(JSON.parse(JSON.stringify(reductionProgress(frameTransferReport(210, 246)))), { label: "Original frame transfer", percent: 85.4 });
});

test('browser archive release transfers the workspace and waits for recovery confirmation', async () => {
  for (const restore of ['archive', 'upload']) {
    const h = browserAdapter({ networkOverride: async (url, init) => {
      if (!url.endsWith('/inputs')) return;
      const body = JSON.parse(init.body);
      assert.equal(body.action, 'offload');
      assert.equal(body.attempt, h.job.attempt);
      assert.deepEqual(body.workspace.solutions, [{ wcs_header: 'solved WCS' }]);
      return Response.json({ job: { id: 'job', state: 'ready', inputs: { expired: true, restore } } });
    } });
    h.job.sourceName = 'LCO-night.zip';
    let discarded = false;
    h.workspace.fetch = async (url, init) => {
      assert.equal(init.method, 'DELETE');
      assert.equal(h.job.serverMode, true);
      discarded = true;
      return Response.json({ deleted: true });
    };
    if (restore === 'archive') await h.workspace.returnToServer(h.job, true);
    else await assert.rejects(h.workspace.returnToServer(h.job, true), /recovery/);
    assert.equal(discarded, restore === 'archive');
    assert.ok(!h.networkCalls.some(call => call.url.endsWith('/execution/source')));
    h.workspace.dispose();
  }
});
