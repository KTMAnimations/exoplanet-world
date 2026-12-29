import assert from "node:assert/strict";
import test from "node:test";
import {
  activeTask, checkInventory, checkSky, targetSelection, curveColumns, queryFrom, querySuffix, readCSV, romanPost, romanRead, romanRequest, runActions,
} from "../../lib/roman-client.ts";

function form(values = {}) {
  const fields = new FormData();
  for (const [name, value] of Object.entries(values)) fields.set(name, value);
  return fields;
}

const archive = {
  program: "1420", detector: "WFI18", band: "F146",
  start_utc: "2026-12-01", end_utc: "2026-12-15",
};
const curve = new File([curveColumns + "\ns1,2461375.1,BJD_TDB,F146,1,0.01,45,0\n"], "observations.csv");

test("WFI follow-up checks a saved position and selects exact visits", async t => {
  const origin = { run_id: "run", result_id: "result" };
  const visits = ["0105401002001001003", "0105402002001002003"];
  const datasets = visits.map(visit => "r" + visit + "_0001_wfi06_f146");
  const group = { program: 1054, detector: "WFI06", band: "F146", visits, datasets,
    additional_visits: visits.slice(0, 1), additional_datasets: datasets.slice(0, 1) };
  const requests = [];
  t.mock.method(globalThis, "fetch", async (path, opts) => {
    assert.equal(path, "/api/roman/inventory");
    requests.push(JSON.parse(opts.body));
    return Response.json({ groups: [group] });
  });
  const response = await checkSky(origin, "2026-09-30", new AbortController().signal, () => {});
  assert.deepEqual(requests, [{ background: true, sky_origin: origin, end_utc: "2026-09-30T00:00:00.000Z" }]);
  assert.deepEqual(targetSelection(response.groups[0], "image", "uniform", true, 35), {
    program: 1054, band: "F146", detector: "WFI06", visits: [visits[0]], datasets: [datasets[0]], product: "image", ramp_policy: "uniform", max_exposures: 35,
  });
  const catalog = targetSelection(group, "catalog", "uniform", false, 2000);
  assert.deepEqual(catalog.visits, visits);
  assert.deepEqual(catalog.datasets, datasets);
  assert.equal(Object.hasOwn(catalog, "ramp_policy"), false);
  assert.throws(() => targetSelection(group, "image", "strict", false, 201), /exposure/);
  assert.throws(() => targetSelection({ ...group, program: 5 }, "catalog", "strict", false, 10), /local/);
  assert.throws(() => targetSelection({ ...group, additional_visits: [] }, "image", "strict", true, 10), /visit/);
});

test("commissioning, simulation and benchmark ignore hidden archive selections", async () => {
  const stale = form({ ...archive, watch: "on", visits: "broken", light_curve_csv: curve });
  assert.deepEqual(await romanRequest("commissioning", stale), {
    mode: "commissioning", search: "both", product: "catalog", max_sources: 1000,
    max_exposures: 37, min_period_days: 0.5, max_period_days: 10, min_snr: 7, catalog_checks: false,
  });
  assert.deepEqual(await romanRequest("demo", stale), {
    mode: "demo", seed: 1420, search: "both", min_period_days: 0.5, max_period_days: 10, min_snr: 7,
  });
  assert.deepEqual(await romanRequest("benchmark", form({ include_pixels: "on", seed: "0", trials: "48" })), {
    mode: "benchmark", include_pixels: true, seed: 0, trials: 48,
  });
  assert.equal((await romanRequest("benchmark", stale)).light_curve_csv, await curve.text());
});

test("WFI date bounds remain UTC midnight, end-exclusive and at most two weeks", async () => {
  const req = await romanRequest("archive", form({
    ...archive, watch: "on", ra_deg: "0", dec_deg: "0", product: "image", catalog_checks: "on",
  }));
  assert.equal(req.start_utc, "2026-12-01T00:00:00.000Z");
  assert.equal(req.end_utc, "2026-12-15T00:00:00.000Z");
  assert.equal(req.detector, "WFI18");
  assert.equal(req.ra_deg, 0);
  assert.equal(req.dec_deg, 0);
  assert.equal(req.product, "image");
  assert.equal(req.watch, true);
  assert.equal(req.catalog_checks, true);
  for (const end_utc of ["2026-12-01", "2026-12-16", "2027-02-29", ""]) {
    await assert.rejects(romanRequest("archive", form({ ...archive, end_utc })), /UTC/);
  }
  const calibration = await romanRequest("archive", form({ ...archive, program: "1018", watch: "on" }));
  assert.equal(calibration.watch, undefined);
  assert.equal(calibration.catalog_checks, false);
});

test("visit selection preserves all 19 digits, rejects wrong programs and never sets a watch", async () => {
  const ids = ["0142012345678901234", "0142012345678901235"];
  const options = { ...archive, watch: "on", window: "visits" };
  const req = await romanRequest("archive", form({ ...options, visits: [...ids, ids[1]].join(",\n") }));
  assert.deepEqual(req.visits, ids);
  assert.equal(req.start_utc, undefined);
  assert.equal(req.watch, undefined);
  await assert.rejects(romanRequest("archive", form({ ...options, visits: "123" })), /19-digit/);
  await assert.rejects(romanRequest("archive", form({ ...options, program: "1054", visits: ids[0] })), /01054/);
  const tooMany = Array.from({ length: 101 }, (_, i) => "01420" + String(i).padStart(14, "0"));
  await assert.rejects(romanRequest("archive", form({ ...options, visits: tooMany.join(" ") })), /100/);
});

test("partial sky positions and inverted periods are rejected before starting work", async () => {
  for (const coords of [{ ra_deg: "1" }, { dec_deg: "2" }, { ra_deg: "360", dec_deg: "90" }]) {
    await assert.rejects(romanRequest("archive", form({ ...archive, ...coords })), /ascension|RA/);
  }
  const bad = { min_period_days: "10", max_period_days: "5" };
  await assert.rejects(romanRequest("demo", form(bad)), /maximum period/);
  const lensing = await romanRequest("demo", form({ ...bad, search: "lensing" }));
  assert.equal(lensing.min_period_days, undefined);
  assert.equal(lensing.max_period_days, undefined);
});

test("uploaded text is preserved and bounded before sending", async () => {
  const request = await romanRequest("upload", form({ light_curve_csv: curve, name: " test " }));
  assert.equal(request.name, "test");
  assert.equal(request.light_curve_csv, await curve.text());
  assert.equal(request.max_sources, 1000);
  await assert.rejects(romanRequest("upload", new FormData()), /non-empty CSV/);
  await assert.rejects(readCSV(new File([new Uint8Array([0xff])], "x.csv"), "curve"), /UTF-8/);
  await assert.rejects(readCSV(new File(["binary\0"], "x.csv"), "curve"), /UTF-8/);
  await assert.rejects(readCSV(new File([new Uint8Array(256 * 1024 + 1)], "x.csv"), "sources"), /256 KiB/);
  await assert.rejects(readCSV(new File([new Uint8Array(8 * 1024 * 1024 + 1)], "x.csv"), "curve"), /8 MiB/);
});

test("candidate links preserve filters and revisions without unrelated parameters", () => {
  const query = queryFrom(new URLSearchParams("q=A%2FB%26C&filter=follow_up&offset=50&revision=2&ignored=query"));
  assert.deepEqual(query, { q: "A/B&C", filter: "follow_up", offset: 50, revision: 2 });
  assert.equal(querySuffix(query), "?revision=2&filter=follow_up&q=A%2FB%26C&offset=50");
  assert.equal(querySuffix(queryFrom(new URLSearchParams("filter=__proto__&offset=3&revision=-1"))), "");
  assert.equal(queryFrom(new URLSearchParams({ q: "a".repeat(256) })).q.length, 128);
});

test("controls follow the search lifecycle and archive refresh constraints", () => {
  const archive = { mode: "archive", watch: true };
  assert.deepEqual(runActions({ ...archive, state: "waiting" }), ["pause", "refresh", "stop_watch", "cancel"]);
  assert.deepEqual(runActions({ ...archive, state: "running" }), ["pause", "stop_watch", "cancel"]);
  assert.deepEqual(runActions({ mode: "upload", state: "paused" }), ["resume", "cancel"]);
  assert.deepEqual(runActions({ mode: "demo", state: "failed" }), ["resume"]);
  assert.deepEqual(runActions({ mode: "demo", state: "complete" }), []);
  assert.deepEqual(runActions({ mode: "commissioning", state: "complete" }), ["refresh"]);
});

test("owner reads bypass the cache and preserve actionable errors", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ runs: [] }));
  const signal = new AbortController().signal;
  assert.deepEqual(await romanRead("", signal), { runs: [] });
  assert.deepEqual(fetch.mock.calls[0].arguments, ["/api/roman", { cache: "no-store", signal }]);
  fetch.mock.mockImplementation(async () => Response.json({ error: "Invalid source list." }, { status: 422 }));
  await assert.rejects(romanPost("", { mode: "upload" }), { status: 422, message: "Invalid source list." });
  assert.equal(fetch.mock.calls[1].arguments[1].method, "POST");
  assert.equal(fetch.mock.calls[1].arguments[1].body, '{"mode":"upload"}');
  await assert.rejects(romanPost("", { text: '"'.repeat(5 * 1024 * 1024) }), /10 MiB/);
  assert.equal(fetch.mock.callCount(), 2);
});

test("exploratory ramp handling only applies to image measurements", async () => {
  const image = await romanRequest("archive", form({ ...archive, product: "image", ramp_policy: "partial" }));
  assert.equal(image.ramp_policy, "partial");
  const uniform = await romanRequest("archive", form({ ...archive, product: "image", ramp_policy: "uniform" }));
  assert.equal(uniform.ramp_policy, "uniform");
  const catalog = await romanRequest("commissioning", form({ product: "catalog", ramp_policy: "partial" }));
  assert.equal(catalog.ramp_policy, undefined);
  assert.equal((await romanRequest("commissioning", form({ product: "image" }))).ramp_policy, undefined);
});

test("only pending review jobs keep source polling active", () => {
  assert.equal(activeTask({}), undefined);
  for (const action of ["fit", "catalogs", "calibrate", "historical", "ogle", "refine"]) {
    for (const state of ["queued", "running", "failed", "complete"]) {
      const activity = { action, state };
      assert.equal(activeTask({ activity }), ["queued", "running"].includes(state) ? activity : undefined);
    }
  }
});

test("large inventory checks poll without uploads and allow explicit cancellation", async t => {
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "/api/roman/inventory");
    const body = JSON.parse(options.body);
    requests.push(body);
    if (body.background) return Response.json({ request_id: "token", status: "running", message: "Checking detectors" }, {status: 202});
    if (body.cancel) return Response.json({status: "cancelled"});
    return Response.json({exposures: 35, bytes: 452898378});
  });
  const controller = new AbortController();
  const options = { mode: "archive", sources_csv: "private", light_curve_csv: "also private" };
  await assert.rejects(checkInventory(options, controller.signal, message => {
    assert.equal(message, "Checking detectors");
    controller.abort();
  }), {name: "AbortError"});
  assert.deepEqual(requests, [{ mode: "archive", background: true }, {request_id: "token", cancel: true}]);
  assert.equal(options.sources_csv, "private");
  const messages = [];
  const result = await checkInventory(options, new AbortController().signal, msg => messages.push(msg));
  assert.equal(result.exposures, 35);
  assert.deepEqual(messages, ["Checking detectors"]);
  assert.deepEqual(requests.at(-1), {request_id: "token"});
});
