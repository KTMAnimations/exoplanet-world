import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import * as submitAll from "../src/lib/submit-all.ts";
import * as fitSnr from "../src/lib/fit-snr.ts";
import * as support from "../src/lib/support.ts";
import * as archiveProviders from "../src/lib/archive-providers.ts";
// Compiled routes and components import the shared archive registry unmocked.
const archiveRegistry = name => /^(?:@\/lib\/|\.\/)archive-providers(?:\.ts)?$/.test(name) ? archiveProviders : undefined;

const { plotsShown, resultsUnsaved, reviewPlots, submittable } = submitAll;

const job = (id, changes = {}) => ({ id, state: "succeeded", observedAt: "2026-11-01", artifacts: [{ kind: "report", sha256: "a" }],
  quality: { radiusRatio: 0.1, radiusRatioUncertainty: 0.01, transitOutsideFrames: false }, submission: null, ...changes });

test("only finished reductions with a report that AAVSO does not hold are offered, oldest night first", () => {
  const jobs = [job("later", { observedAt: "2026-11-20" }), job("earlier", { observedAt: "2026-10-02" }),
    job("retry", { observedAt: "2026-11-05", submission: { state: "failed" } }), job("withdrawn", { observedAt: "2026-11-06", submission: { state: "removed" } }),
    job("sent", { submission: { state: "submitted" } }), job("sending", { submission: { state: "submitting" } }),
    job("unconfirmed", { submission: { state: "uncertain" } }), job("running", { state: "running" }), job("no-report", { artifacts: [{ kind: "plot" }] })];
  assert.deepEqual(submittable(jobs).map(item => item.id), ["earlier", "retry", "withdrawn", "later"]);
});

test("a browser run whose results have not reached the account is not ready to send", () => {
  assert.equal(resultsUnsaved({ id: "local", synced: false }), true);
  assert.equal(resultsUnsaved({ id: "saved", synced: true }), false);
  assert.equal(resultsUnsaved({ id: "read-from-account", synced: false, accountResults: true }), false);
  assert.equal(resultsUnsaved({ id: "account-run" }), false);
});

// The components run against a small stand-in for React: state, refs and effects, with handlers called directly.
function mount(path, name, props, mocks = {}, globals = {}) {
  const slots = [], pending = [];
  let cursor = 0;
  const changed = (old, deps) => !old || !deps || deps.some((value, index) => !Object.is(value, old[index]));
  const react = {
    useState(initial) {
      const index = cursor++;
      slots[index] ??= { value: typeof initial === "function" ? initial() : initial };
      return [slots[index].value, next => { slots[index].value = typeof next === "function" ? next(slots[index].value) : next; }];
    },
    useRef(initial) { const index = cursor++; return slots[index] ??= { current: initial }; },
    useEffectEvent(callback) { const index = cursor++; const slot = slots[index] ??= {}; slot.callback = callback; return (...args) => slot.callback(...args); },
    useEffect(callback, deps) {
      const index = cursor++;
      if (changed(slots[index]?.deps, deps)) pending.push(() => { slots[index]?.cleanup?.(); slots[index] = { deps, cleanup: callback() }; });
    },
  };
  const jsx = (type, properties, key) => ({ type, props: properties, key });
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL(path, import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const modules = { react, "react/jsx-runtime": { jsx, jsxs: jsx, Fragment: "Fragment" },
    "lucide-react": { ArrowUpRight: "ArrowUpRight", Check: "Check", LoaderCircle: "LoaderCircle", Trash2: "Trash2", X: "X" }, ...mocks };
  vm.runInNewContext(source, { exports, require: module => modules[module] ?? archiveRegistry(module) ?? {}, setTimeout, clearTimeout, AbortController, AbortSignal,
    document: { activeElement: null, addEventListener() {}, removeEventListener() {} }, ...globals });
  const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes) : tree && typeof tree === "object" ? [tree, ...nodes(tree.props?.children)] : [];
  const once = () => { cursor = 0; const tree = exports[name](props); pending.splice(0).forEach(effect => effect()); return tree; };
  return {
    nodes,
    /** The tree after state set by handlers and effects has been applied. */
    view(next) { if (next) props = { ...props, ...next }; once(); once(); return nodes(once()); },
  };
}

const text = node => [].concat(node?.props?.children ?? []).flat(Infinity).filter(part => ["string", "number"].includes(typeof part)).join("");
const settle = async () => { for (let turn = 0; turn < 5; turn++) await new Promise(setImmediate); };
const run = (id, changes = {}) => ({ id, state: "succeeded", target: `WASP-${id} b`, sourceName: `${id}.zip`, telescope: "0.4 m", observedAt: "2026-11-01",
  updatedAt: "2026-11-02T03:04:05Z", submission: null, quality: { radiusRatio: 0.1, radiusRatioUncertainty: 0.01, transitOutsideFrames: false },
  artifacts: [{ kind: "report", path: `output/AAVSO_${id}.txt`, name: `AAVSO_${id}.txt`, sha256: id },
    { kind: "plot", path: `output/FinalLightCurve_${id}.png`, name: `FinalLightCurve_${id}.png` },
    { kind: "other", path: `output/Triangle_${id}.png`, name: `Triangle_${id}.png` }], ...changes });

/** The Observations page's Submit all control, with the single-submission pipeline replaced by a recorder. */
function page(initial, globals = {}, extra = {}) {
  let jobs = initial;
  const sent = [], requests = [], deleted = [];
  const pipeline = { busy: false, progress: null, error: "", connectOpen: false,
    // AAVSO accepts each run the pipeline is given, and the page's list shows it.
    submit: async job => {
      sent.push(job.id);
      jobs = jobs.map(item => item.id === job.id ? { ...item, submission: { state: "submitted", attemptedAt: "2026-11-03T00:00:00Z", message: "Submitted." } } : item);
      h.view({ jobs });
    } };
  const h = mount("../src/components/submit-all.tsx", "SubmitAll", { jobs, observerCode: "DOEJ", onUpdated() {}, pipeline,
    // The page removes a deleted run from its list at once.
    onDelete: job => { deleted.push(job.id); jobs = jobs.filter(item => item.id !== job.id); h.view({ jobs }); }, ...extra.props }, {
    "@/lib/submit-all": submitAll, "@/lib/fit-snr": fitSnr, "@/lib/support": support, "@/components/result-plot": { ResultPlot: "ResultPlot" },
    "next/link": { default: "Link" }, "react-dom": { createPortal: (child, target) => ({ type: "Portal", props: { children: child, target } }) }, ...extra.mocks,
  }, { fetch: async (...request) => { requests.push(request); return Response.json({}); }, ...globals });
  const view = () => h.view();
  const button = label => view().find(node => node.type === "button" && text(node).startsWith(label));
  const rows = () => Object.fromEntries(view().filter(node => node.type === "li").map(row => {
    const inside = h.nodes(row);
    return [row.key, { box: inside.find(node => node.type === "input").props, plots: inside.filter(node => node.type === "ResultPlot").map(node => node.props),
      links: inside.filter(node => node.type === "a").map(node => node.props), words: inside.map(text).join(" ") }];
  }));
  /** What each plot's image reported: loaded, or failed. */
  const plots = statuses => {
    for (const [id, row] of Object.entries(rows())) row.plots.forEach((plot, index) => plot.onStatus([].concat(statuses[id] ?? "ready")[index] ?? "ready"));
  };
  /** The page's own copy of a run changes, as when this browser finishes saving it to the account. */
  const update = (id, changes) => { jobs = jobs.map(item => item.id === id ? { ...item, ...changes } : item); h.view({ jobs }); };
  return { sent, requests, deleted, view, button, rows, plots, update, h, setPipeline: next => Object.assign(pipeline, next), dialog: () => view().find(node => node.props?.role === "dialog"),
    open: () => button("Submit all").props.onClick() };
}

test("the review list shows EXOTIC's own light curve and corner plot from the addresses the results page uses", () => {
  const plots = reviewPlots(run("12", { id: "run 12", artifacts: [...run("12").artifacts,
    { kind: "other", path: "output/FinalLightCurve_12_HighRes.png", name: "FinalLightCurve_12_HighRes.png" },
    { kind: "image", path: "output/FOV_12_LinearStretch.png", name: "FOV_12_LinearStretch.png" }] }));
  assert.deepEqual(plots, [
    { key: "lightcurve", label: "Light curve", url: "/api/jobs/run%2012/artifacts/output/FinalLightCurve_12.png?v=2026-11-02T03%3A04%3A05Z" },
    { key: "corner", label: "Corner plot", url: "/api/jobs/run%2012/artifacts/output/Triangle_12.png?v=2026-11-02T03%3A04%3A05Z" }]);
  assert.deepEqual(reviewPlots(run("13", { artifacts: [{ kind: "report", path: "output/AAVSO_13.txt", name: "AAVSO_13.txt" }] })).map(plot => plot.url), [null, null]);
});

test("a run counts as reviewed only while both plots are on screen", () => {
  const job = run("12");
  assert.equal(plotsShown(job, {}), "loading");
  assert.equal(plotsShown(job, { "12:lightcurve": "ready" }), "loading");
  assert.equal(plotsShown(job, { "12:lightcurve": "ready", "12:corner": "ready" }), "ready");
  assert.equal(plotsShown(job, { "12:lightcurve": "ready", "12:corner": "failed" }), "unavailable");
  assert.equal(plotsShown(run("12", { artifacts: job.artifacts.slice(0, 2) }), { "12:lightcurve": "ready" }), "unavailable");
});

test("Submit all opens the review list every time and sends nothing by itself", async () => {
  const p = page([run("a"), run("b", { observedAt: "2026-11-04" })]);
  assert.equal(p.dialog(), undefined);
  for (let press = 0; press < 2; press++) {
    p.open(); await settle();
    const dialog = p.dialog();
    assert.equal(dialog.props["aria-modal"], "true");
    assert.equal(text(p.view().find(node => node.type === "h2")), "Review before submitting");
    const rows = p.rows();
    assert.deepEqual(Object.keys(rows), ["a", "b"]);
    assert.match(rows.b.words, /WASP-b b.*2026-11-04/);
    assert.deepEqual(rows.a.plots.map(plot => [plot.label, plot.target, plot.thumbnail, plot.url]), [
      ["Light curve", "WASP-a b", true, "/api/jobs/a/artifacts/output/FinalLightCurve_a.png?v=2026-11-02T03%3A04%3A05Z"],
      ["Corner plot", "WASP-a b", true, "/api/jobs/a/artifacts/output/Triangle_a.png?v=2026-11-02T03%3A04%3A05Z"]]);
    assert.ok(rows.a.links.some(link => link.href === "/observations/a" && link.target === "_blank"));
    // Every run starts ticked. Nothing can be sent until its plots are on screen.
    assert.deepEqual([rows.a.box.checked, rows.a.box.disabled], [true, false]);
    assert.equal(p.button("Loading plots…").props.disabled, true);
    p.plots({});
    assert.deepEqual(Object.values(p.rows()).map(row => [row.box.checked, row.box.disabled]), [[true, false], [true, false]]);
    assert.equal(p.button("Submit 2 to AAVSO").props.disabled, false);
    // Escape and Cancel both leave without sending.
    if (press) p.button("Cancel").props.onClick(); else dialog.props.onKeyDown({ key: "Escape", stopPropagation() {} });
    await settle();
    assert.equal(p.dialog(), undefined);
  }
  assert.deepEqual(p.sent, []);
  assert.deepEqual(p.requests, []);
  assert.equal(text(p.button("Submit all")), "Submit all (2)");
});

test("a run left unticked can be deleted from the review list with a second press on its trash; a ticked one cannot", async () => {
  // The 3-second timer that turns a pressed trash grey again runs when the test says so. Other timers run as usual.
  const armed = [];
  const timers = { setTimeout: (callback, ms) => ms === 3000 ? armed.push(callback) : setTimeout(callback, ms),
    clearTimeout: id => typeof id === "number" ? void (armed[id - 1] = null) : clearTimeout(id) };
  const expire = () => { const index = armed.findLastIndex(Boolean); assert.ok(index >= 0, "a pressed trash waits to reset"); armed[index](); armed[index] = null; };
  const p = page([run("a"), run("b", { sourceName: "Liverpool-WASP-b-2026-11-04.zip" }), run("c")], timers);
  const red = button => button.props.className.includes("observation-row__remove--armed");
  p.open(); await settle(); p.plots({});
  const trash = () => Object.fromEntries(p.view().filter(node => node.type === "li").map(row => [row.key,
    p.view().filter(node => node.type === "button" && /^Delete /.test(node.props["aria-label"] ?? "")).find(button => button.props["aria-label"] === `Delete ${text({ props: { children: `WASP-${row.key} b` } })}`)]));
  // Every run starts ticked, so nothing offers deletion.
  assert.deepEqual(Object.values(trash()), [undefined, undefined, undefined]);
  p.rows().b.box.onChange(); p.rows().c.box.onChange();
  assert.deepEqual(Object.entries(trash()).map(([id, button]) => [id, Boolean(button)]), [["a", false], ["b", true], ["c", true]]);
  // An archive import's dataset is marked as bad as well, and the button says so.
  assert.equal(trash().b.props.title, "Delete and mark as bad data");
  assert.equal(trash().c.props.title, "Delete");
  assert.equal(red(trash().b), false);
  // The first press deletes nothing: it turns the trash red, with no extra text in the row.
  trash().b.props.onClick();
  assert.deepEqual(p.deleted, []);
  assert.equal(red(trash().b), true);
  assert.equal(trash().b.props.title, "Press again to delete and mark as bad data");
  assert.equal(p.button("Keep"), undefined);
  // Left alone, it goes back to grey and the next press starts over.
  expire();
  assert.equal(red(trash().b), false);
  trash().b.props.onClick();
  assert.deepEqual(p.deleted, []);
  // Pressing another run's trash moves the red to that one.
  trash().c.props.onClick();
  assert.deepEqual([red(trash().b), red(trash().c)], [false, true]);
  assert.equal(trash().c.props.title, "Press again to delete");
  trash().b.props.onClick();
  trash().b.props.onClick();
  assert.deepEqual(p.deleted, ["b"]);
  assert.deepEqual(Object.keys(p.rows()), ["a", "c"]);
  // Ticking a run again takes its delete control away.
  p.rows().c.box.onChange();
  assert.equal(trash().c, undefined);
  assert.equal(p.button("Submit 2 to AAVSO").props.disabled, false);
  // Deleting the last run in the list closes it.
  p.rows().a.box.onChange(); p.rows().c.box.onChange();
  for (const id of ["a", "c"]) { trash()[id].props.onClick(); trash()[id].props.onClick(); }
  await settle();
  assert.deepEqual(p.deleted, ["b", "a", "c"]);
  assert.equal(p.dialog(), undefined);
  assert.deepEqual(p.sent, []);
});

test("only the runs left ticked are sent, through the single-submission pipeline", async () => {
  const p = page([run("a"), run("b"), run("c")]);
  p.open(); p.plots({});
  p.rows().b.box.onChange();
  assert.equal(p.rows().b.box.checked, false);
  assert.equal(p.button("Submit 2 to AAVSO").props.disabled, false);
  p.button("Submit 2 to AAVSO").props.onClick(); await settle();
  assert.deepEqual(p.sent, ["a", "c"]);
  assert.deepEqual(p.requests, []);
  const rows = p.rows();
  assert.match(rows.a.words, /Submitted/); assert.match(rows.c.words, /Submitted/);
  assert.doesNotMatch(rows.b.words, /Submitted|Not sent|Waiting/);
  // The run left out is offered again next time, unchanged.
  p.button("Close").props.onClick();
  assert.equal(text(p.button("Submit all")), "Submit all (1)");
  p.open();
  assert.deepEqual(Object.keys(p.rows()), ["b"]);
});

test("a run whose plots cannot be shown cannot be ticked or sent", async () => {
  const p = page([run("a"), run("failed"), run("missing", { artifacts: run("missing").artifacts.slice(0, 2) })]);
  p.open(); p.plots({ failed: ["ready", "failed"] });
  let rows = p.rows();
  assert.deepEqual([rows.a.box.checked, rows.a.box.disabled], [true, false]);
  for (const id of ["failed", "missing"]) {
    assert.deepEqual([rows[id].box.checked, rows[id].box.disabled], [false, true], id);
    assert.match(rows[id].words, /A plot could not be shown\. Submit this run from its results page\./);
    assert.ok(rows[id].links.some(link => link.href === `/observations/${id}`), id);
  }
  assert.equal(rows.missing.plots.length, 1);
  assert.match(rows.missing.words, /No corner plot in this run/);
  assert.doesNotMatch(rows.a.words, /could not be shown/);
  // A change event that reaches a disabled box still cannot add the run.
  rows.failed.box.onChange(); rows.failed.box.onChange(); rows.missing.box.onChange(); rows.missing.box.onChange();
  p.button("Submit 1 to AAVSO").props.onClick(); await settle();
  assert.deepEqual(p.sent, ["a"]);
});

test("a plot that loads on retry makes its run choosable again", () => {
  const p = page([run("a")]);
  p.open(); p.plots({ a: ["failed", "ready"] });
  assert.deepEqual([p.rows().a.box.checked, p.rows().a.box.disabled], [false, true]);
  assert.equal(p.button("Submit 0 to AAVSO").props.disabled, true);
  p.plots({});
  assert.deepEqual([p.rows().a.box.checked, p.rows().a.box.disabled], [true, false]);
  assert.equal(p.button("Submit 1 to AAVSO").props.disabled, false);
});

test("every saved run starts ticked, a weak fit included, and one not saved to the account cannot be sent", async () => {
  const weak = { radiusRatio: 0.05, radiusRatioUncertainty: 0.03, transitOutsideFrames: false };
  const p = page([run("a"), run("weak", { quality: weak }), run("outside", { quality: { radiusRatio: 0.1, radiusRatioUncertainty: 0.01, transitOutsideFrames: true } }), run("local", { synced: false })]);
  p.open(); p.plots({});
  const rows = p.rows();
  assert.deepEqual([rows.weak.box.checked, rows.weak.box.disabled], [true, false]);
  assert.deepEqual([rows.outside.box.checked, rows.outside.box.disabled], [true, false]);
  // The row still says what is weak about the fit.
  assert.match(rows.outside.words, /Transit not placed in the frames/);
  assert.deepEqual([rows.local.box.checked, rows.local.box.disabled, rows.local.plots.length], [false, true, 0]);
  p.button("Submit 3 to AAVSO").props.onClick(); await settle();
  assert.deepEqual(p.sent.toSorted(), ["a", "outside", "weak"]);
});

test("a run still saving shows that it is saving, and is ticked and sent once its results reach the account", async () => {
  const p = page([run("a"), run("local", { synced: false })]);
  p.open(); p.plots({});
  let rows = p.rows();
  assert.match(rows.local.words, /Saving results to your account/);
  assert.doesNotMatch(rows.local.words, /Open the observation/);
  assert.deepEqual([rows.local.box.checked, rows.local.box.disabled], [false, true]);
  p.update("local", { syncError: "Request timed out" });
  assert.match(p.rows().local.words, /Saving results to your account\. Last try: Request timed out/);
  // The browser saves it by itself. The list notices and ticks it.
  p.update("local", { synced: true, syncError: "" });
  p.plots({});
  rows = p.rows();
  assert.doesNotMatch(rows.local.words, /Saving results/);
  assert.deepEqual([rows.local.box.checked, rows.local.box.disabled], [true, false]);
  p.button("Submit 2 to AAVSO").props.onClick(); await settle();
  assert.deepEqual(p.sent.toSorted(), ["a", "local"]);
});

test("a run unticked by hand stays unticked when another run's save lands", async () => {
  const p = page([run("a"), run("local", { synced: false })]);
  p.open(); p.plots({});
  p.rows().a.box.onChange();
  p.update("local", { synced: true });
  p.plots({});
  const rows = p.rows();
  assert.deepEqual([rows.a.box.checked, rows.local.box.checked], [false, true]);
});

test("a thumbnail is EXOTIC's image, links to the full-size file and reports whether it is on screen", async () => {
  const statuses = [], url = "/api/jobs/a/artifacts/output/Triangle_a.png?v=1";
  const h = mount("../src/components/result-plot.tsx", "ResultPlot", { url, label: "Corner plot", target: "WASP-12 b", thumbnail: true, onStatus: status => statuses.push(status) },
    { "@/lib/execution-context": { useObservationFetch: () => async () => new Response(null, { status: 404 }) } },
    { window: { setTimeout: () => 1, clearTimeout() {} }, URL: { createObjectURL: () => "blob:retry", revokeObjectURL() {} } });
  let tree = h.view();
  const link = tree.find(node => node.type === "a");
  assert.deepEqual([link.props.href, link.props.target, link.props.hidden], [url, "_blank", true]);
  const image = h.nodes(link).find(node => node.type === "img");
  assert.deepEqual([image.props.src, image.props.alt], [url, "EXOTIC corner plot for WASP-12 b"]);
  assert.deepEqual(statuses, ["loading"]);
  image.props.onLoad(); tree = h.view();
  assert.equal(tree.find(node => node.type === "a").props.hidden, false);
  assert.equal(tree.filter(node => node.type === "a").length, 1);
  assert.deepEqual(statuses, ["loading", "ready"]);
  // The image stops decoding and the one automatic re-read finds the file gone.
  image.props.onError(); await settle(); tree = h.view();
  assert.equal(statuses.at(-1), "failed");
  assert.equal(tree.find(node => node.type === "a"), undefined);
  assert.ok(tree.some(node => node.type === "button" && text(node) === "Retry plot"));
});

test("a plot that neither loads nor fails is fetched again directly at high priority", async () => {
  const timers = [], requests = [], url = "/api/jobs/a/artifacts/output/FinalLightCurve_a.png?v=1";
  const h = mount("../src/components/result-plot.tsx", "ResultPlot", { url, label: "Light curve", target: "WASP-12 b", thumbnail: true },
    { "@/lib/execution-context": { useObservationFetch: () => async (address, init) => { requests.push([address, init.priority]); return new Response(new Uint8Array([1])); } } },
    { window: { setTimeout: (callback, delay) => timers.push([callback, delay]), clearTimeout() {} }, URL: { createObjectURL: () => "blob:retry", revokeObjectURL() {} } });
  const image = () => h.nodes(h.view().find(node => node.type === "a")).find(node => node.type === "img");
  // A hidden image starts at the browser's lowest priority, behind frame downloads.
  assert.equal(image().props.fetchPriority, "high");
  // Re-renders while it waits do not restart the wait.
  h.view(); h.view();
  assert.deepEqual(timers.map(([, delay]) => delay), [20_000]);
  timers[0][0](); await settle();
  assert.deepEqual(requests, [[url, "high"]]);
  assert.equal(image().props.src, "blob:retry");
});

test("Submit all keeps sending after leaving Observations, and its button goes back to the page head", async () => {
  const head = { id: "page-head" };
  let release;
  const p = page([run("a"), run("b"), run("c")], {}, { props: { slot: head } });
  // AAVSO holds the first upload until the person has moved to another page.
  const accept = p.setPipeline({}).submit;
  p.setPipeline({ submit: async job => { if (job.id === "a") await new Promise(resolve => { release = resolve; }); return accept(job); } });
  const portal = () => p.view().find(node => node.type === "Portal");
  assert.equal(portal().props.target, head);
  assert.match(text(p.h.nodes(portal()).find(node => node.type === "button")), /^Submit all \(3\)/);
  p.open(); p.plots({});
  p.button("Submit 3 to AAVSO").props.onClick(); await settle();
  // Gallery: the page head is gone. The list closes and nothing is drawn, but the queue is not stopped.
  p.h.view({ slot: null });
  assert.equal(portal(), undefined);
  assert.equal(p.dialog(), undefined);
  release(); await settle(); await settle();
  assert.deepEqual(p.sent, ["a", "b", "c"]);
  // Back on Observations the button is in the page head again, with nothing left to send.
  assert.equal(p.h.view({ slot: head }).find(node => node.type === "Portal"), undefined);
});
