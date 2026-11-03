import test from "node:test";
import assert from "node:assert/strict";
import { discoveryInbox } from "../src/lib/discovery-pipeline.ts";

const signal = (rank, changes = {}) => ({ tic: "123", rank, period_days: 3, depth_ppm: 1000, transits: 4,
  status: "review", flux_status: "clear", catalog_status: "checked", reason: "", ...changes });
const survey = signals => ({ entries: [{ job_id: "job-1", sector: 2, signals }] });
const fresh = { flags: [], catalog_assessment: { status: "unmatched", matches: [] } };
const dips = (...items) => ({ items: items.map(id => typeof id === "string" ? { id, decision: null, ...fresh } : { ...fresh, ...id }), total: items.length, has_more: false });

test("one inbox alternates search methods and retains stable signal identities", () => {
  const items = discoveryInbox(survey([signal(1), signal(2), signal(3)]), dips("a", "b"), dips("c"));
  assert.deepEqual(items.map(item => item.key), ["job-1:1", "a", "c", "job-1:2", "b", "job-1:3"]);
  assert.equal(items[0].entry.job_id, "job-1");
  assert.equal(items[2].dip.id, "c");
});

test("saved decisions and unfinished or flagged checks stay out of the new-review queue", () => {
  const items = discoveryInbox(survey([signal(1), signal(2, { review: { disposition: "follow-up" } }),
    signal(3, { review: { disposition: "rejected" } }), signal(4, { catalog_status: "unavailable" }),
    signal(5, { status: "concern" }), signal(6, { review: { disposition: "known" } })]),
    dips("a", { id: "kept", decision: { decision: "keep" } }), dips({ id: "dismissed", decision: { decision: "dismiss" } }));
  assert.deepEqual(items.map(item => item.key), ["job-1:1", "a"]);
});

test("a partial outage preserves available work and duplicate groups appear only once", () => {
  assert.deepEqual(discoveryInbox(null, dips("a", "a"), dips("a", "b")).map(item => item.key), ["a", "b"]);
  assert.deepEqual(discoveryInbox(null, null, null), []);
});

test("previous reports and unchecked catalog coverage cannot enter the new-candidate queue", () => {
  const items = discoveryInbox(survey([signal(1, { catalog_class: "confirmed" }), signal(2, { catalog_class: "unresolved" }), signal(3)]),
    dips({ id: "known", catalog_assessment: { status: "known", matches: [{ name: "KOI-3741.01" }] } },
      { id: "missing", catalog_assessment: undefined }, { id: "failed", catalog_assessment: { status: "incomplete", matches: [] } },
      { id: "alias", flags: ["known-period"] }, "new-around-known-host"), null);
  assert.deepEqual(items.map(item => item.key), ["job-1:3", "new-around-known-host"]);
});

test("available candidates render while another source is still waiting", async () => {
  const { readFileSync } = await import("node:fs");
  const vm = await import("node:vm");
  const ts = (await import("typescript")).default;
  const slots = [], callbacks = [], requests = [];
  let cursor = 0;
  const react = {
    useState(initial) { const i = cursor++; if (!(i in slots)) slots[i] = initial; return [slots[i], value => { slots[i] = typeof value === "function" ? value(slots[i]) : value; }]; },
    useRef(value) { const i = cursor++; return slots[i] ??= { current: value }; },
    useMemo: fn => fn(), useEffect() {}, useCallback(fn) { callbacks.push(fn); return fn; },
  };
  const jsx = (type, props) => ({ type, props });
  const exports = {};
  vm.runInNewContext(ts.transpileModule(readFileSync(new URL("../src/components/discovery-pipeline.tsx", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText, { exports, require: name => ({
    react, "react/jsx-runtime": { jsx, jsxs: jsx },
    "@/lib/discovery-client": { discoveryApi: path => new Promise((resolve, reject) => requests.push({ path, resolve, reject })), discoveryErrorText: error => error.message },
    "@/lib/discovery-pipeline": { discoveryInbox }, "@/lib/review-url": { reviewParam: () => null },
    "@/lib/discovery": { discoveryActivity: () => ({ title: "Queued" }) },
  })[name] ?? { default: {} } });
  const render = () => { cursor = 0; return exports.DiscoveryPipeline({ history: null }); };
  const nodes = node => !node || typeof node !== "object" ? [] : Array.isArray(node) ? node.flatMap(nodes) : [node, ...nodes(node.props?.children)];
  render();
  const loading = callbacks[0]();
  requests[0].resolve({ ...survey([signal(1)]), counts: {}, screened: 1 });
  await new Promise(resolve => setImmediate(resolve));
  let tree = nodes(render());
  assert.equal(tree.find(node => node.type?.name === "Inbox").props.items.length, 1);
  assert.equal(tree.find(node => node.type === "button" && JSON.stringify(node.props.children).includes("Review next")).props.disabled, false);
  requests[1].reject(new Error("Catalog unavailable"));
  requests[2].resolve(dips());
  await loading;
  tree = nodes(render());
  assert.equal(tree.find(node => node.type?.name === "Inbox").props.items.length, 1);
  assert.match(JSON.stringify(tree), /Catalog unavailable/);
});
