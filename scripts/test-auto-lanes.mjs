import test from "node:test";
import assert from "node:assert/strict";
import { AUTO_LANES_LIMIT, autoAlone, autoCapacity, autoReady, autoWeight, currentAutoItem, currentAutoItems, updateAutoItem } from "../src/lib/auto-queue.ts";

const item = (id, changes = {}) => ({ id, name: `${id}.zip`, addedAt: 1, state: "waiting", execution: "browser", ...changes });
const ids = items => items.map(entry => entry.id);
const MB = 1048576;

test("a browser works on one observation for each core it can spare, and fewer when it reports little memory", () => {
  assert.deepEqual(autoCapacity(8, 8), { lanes: 6, memory: 4 }, "Eight cores leave two for the page");
  assert.equal(autoCapacity(4, 8).lanes, 2);
  assert.equal(autoCapacity(2, 8).lanes, 1);
  assert.equal(autoCapacity(1, 8).lanes, 1);
  assert.equal(autoCapacity(64, 8).lanes, AUTO_LANES_LIMIT, "Never more than the limit");
  assert.equal(autoCapacity(undefined, undefined).lanes, 1, "An unknown computer is taken for a small one");
  assert.equal(autoCapacity(8, 4).memory, 2);
  assert.equal(autoCapacity(8, 2).memory, 0.75);
  assert.equal(autoCapacity(8, undefined).memory, 2, "Safari and Firefox report no memory");
});

test("an observation's share of memory follows the size of its frames", () => {
  // MicroObservatory: 650 x 500 pixels, stored whole.
  assert.equal(autoWeight({ sourceName: "MicroObservatory-HAT-P-32.zip", sourceSize: 50 * MB, frameCount: 78 }), 0.6);
  // Liverpool: 2048 x 2056 pixels, compressed.
  assert.equal(autoWeight({ sourceName: "Liverpool-WASP-12.zip", sourceSize: 626 * MB, frameCount: 135 }), 1.2);
  // LCO: 4096 x 4096 pixels, compressed.
  assert.equal(autoWeight({ sourceName: "LCO-TOI-1.zip", sourceSize: 1956 * MB, frameCount: 122 }), 2.5);
  // ESO SPECULOOS: 2048 x 2088 pixels; NOIRLab cutouts: smaller. Both compressed losslessly like LCO and Liverpool.
  assert.equal(autoWeight({ sourceName: "ESO-WASP-18.zip", sourceSize: 900 * MB, frameCount: 200 }), 1.2);
  assert.equal(autoWeight({ sourceName: "NOIRLab-WASP-18.zip", sourceSize: 100 * MB, frameCount: 100 }), 0.6);
  assert.equal(autoWeight({ sourceName: "NOIRLab-WASP-18.zip", sourceSize: 3000 * MB, frameCount: 300 }), 2.5);
  // An uploaded ZIP may pack its frames tighter, so the same bytes count for more pixels.
  assert.equal(autoWeight({ sourceName: "night.zip", sourceSize: 22 * MB, frameCount: 92 }), 0.6);
  assert.equal(autoWeight({ sourceName: "night.zip", sourceSize: 400 * MB, frameCount: 100 }), 2.5);
  for (const unknown of [undefined, {}, { sourceName: "night.zip", sourceSize: 0, frameCount: 10 }, { sourceName: "night.zip", sourceSize: 10 * MB, frameCount: null }]) {
    assert.equal(autoWeight(unknown), 1.2, "An unknown size counts as mid-sized");
  }
});

test("the queue fills its lanes oldest first and keeps the ones it has started", () => {
  const capacity = { lanes: 3, memory: 100 };
  let items = ["a", "b", "c", "d", "e"].map(id => item(id));
  assert.deepEqual(ids(currentAutoItems(items, undefined, capacity)), ["a", "b", "c"]);
  items = ["a", "b", "c"].reduce((list, id) => updateAutoItem(list, id, { state: "working" }), items);
  assert.deepEqual(ids(currentAutoItems(items, undefined, capacity)), ["a", "b", "c"]);
  // One finishes: the next waiting one takes its lane, and the started ones stay.
  items = updateAutoItem(items, "b", { state: "done" });
  assert.deepEqual(ids(currentAutoItems(items, undefined, capacity)), ["a", "c", "d"]);
  // Stopped ones hold no lane.
  items = updateAutoItem(updateAutoItem(items, "a", { state: "review" }), "c", { state: "failed" });
  assert.deepEqual(ids(currentAutoItems(items, undefined, capacity)), ["d", "e"]);
  assert.deepEqual(currentAutoItems([], undefined, capacity), []);
});

test("an observation still downloading or open on the page does not hold a lane or those behind it", () => {
  const capacity = { lanes: 2, memory: 100 };
  const items = [item("downloading"), item("open"), item("ready"), item("later")];
  const facts = { downloading: { account: { state: "running", progress: 4 }, stored: false }, open: { stored: true }, ready: { stored: true }, later: { stored: true } };
  const ready = entry => autoReady(entry, facts[entry.id]);
  assert.deepEqual(ids(currentAutoItems(items, ready, capacity)), ["open", "ready"]);
  assert.deepEqual(ids(currentAutoItems(items, ready, capacity, () => 0, "open")), ["ready", "later"]);
  assert.deepEqual(currentAutoItems([item("downloading")], ready, capacity), []);
});

test("with one lane the queue works on one observation at a time, as before", () => {
  const items = [item("a"), item("b", { state: "working" }), item("c")];
  assert.deepEqual(ids(currentAutoItems(items)), ["b"]);
  assert.equal(currentAutoItem(items).id, "b");
  assert.equal(currentAutoItem([item("a"), item("b")]).id, "a");
  assert.equal(currentAutoItem([item("a", { state: "done" })]), null);
});

test("observations are taken together only while their workers fit in memory", () => {
  const capacity = { lanes: 6, memory: 4 };
  const weights = { small: 0.6, mid: 1.2, large: 2.5 };
  const weight = entry => weights[entry.id.replace(/\d+$/, "")];
  // Six MicroObservatory nights fit; a seventh would not have a lane.
  assert.equal(currentAutoItems(Array.from({ length: 8 }, (_, index) => item(`small${index}`)), undefined, capacity, weight).length, 6);
  // Three mid-sized nights fit in 4 GiB, a fourth does not.
  assert.deepEqual(ids(currentAutoItems(Array.from({ length: 5 }, (_, index) => item(`mid${index}`)), undefined, capacity, weight)), ["mid0", "mid1", "mid2"]);
  // One large night leaves room for two small ones, not for a second large one.
  assert.deepEqual(ids(currentAutoItems([item("large1"), item("large2"), item("small1")], undefined, capacity, weight)), ["large1"]);
  assert.deepEqual(ids(currentAutoItems([item("large1"), item("small1"), item("small2"), item("small3")], undefined, capacity, weight)), ["large1", "small1", "small2"]);
  // The first is always taken, however large, so nothing waits for room that will never come.
  assert.deepEqual(ids(currentAutoItems([item("large1")], undefined, { lanes: 6, memory: 0.75 }, weight)), ["large1"]);
});

test("an observation that does not fit waits its turn and is not passed over by smaller ones behind it", () => {
  const capacity = { lanes: 6, memory: 4 };
  const weight = entry => entry.id.startsWith("large") ? 2.5 : 0.6;
  const items = [item("small1", { state: "working" }), item("small2", { state: "working" }), item("small3", { state: "working" }), item("large1"), item("small4"), item("small5")];
  // 1.8 in use: the large one needs 2.5, and the small ones behind it do not jump ahead.
  assert.deepEqual(ids(currentAutoItems(items, undefined, capacity, weight)), ["small1", "small2", "small3"]);
  // Two finish: the large one fits, and one small one behind it with it.
  const freed = updateAutoItem(updateAutoItem(items, "small1", { state: "done" }), "small2", { state: "done" });
  assert.deepEqual(ids(currentAutoItems(freed, undefined, capacity, weight)), ["small3", "large1", "small4"]);
});

test("the last try of a run that keeps failing, or one that has ended the tab twice, has nothing beside it", () => {
  const capacity = { lanes: 4, memory: 100 };
  assert.equal(autoAlone(item("a")), false);
  // The first failure may be an outage that failed every run in hand: each is run again in its place.
  assert.equal(autoAlone(item("a", { attempts: 1 })), false);
  assert.equal(autoAlone(item("a", { attempts: 2 })), true);
  // A reload interrupts every run in hand, so one interruption says nothing. A second may be the run itself ending the tab.
  assert.equal(autoAlone(item("a", { interruptions: 1 })), false);
  assert.equal(autoAlone(item("a", { interruptions: 2 })), true);
  // A server run uses nothing here.
  assert.equal(autoAlone(item("a", { execution: "server", attempts: 2 })), false);
  assert.deepEqual(ids(currentAutoItems([item("a", { state: "working" }), item("b", { state: "working", attempts: 1 }), item("c")], undefined, capacity)), ["a", "b", "c"]);

  // Waiting behind runs in hand: it starts only once they are done, and holds back those behind it meanwhile.
  const items = [item("a", { state: "working" }), item("last", { attempts: 2 }), item("c"), item("d")];
  assert.deepEqual(ids(currentAutoItems(items, undefined, capacity)), ["a"]);
  const cleared = updateAutoItem(items, "a", { state: "done" });
  assert.deepEqual(ids(currentAutoItems(cleared, undefined, capacity)), ["last"]);
  assert.deepEqual(ids(currentAutoItems(updateAutoItem(cleared, "last", { state: "working" }), undefined, capacity)), ["last"]);
  assert.deepEqual(ids(currentAutoItems(updateAutoItem(cleared, "last", { state: "done" }), undefined, capacity)), ["c", "d"]);

  // Failing while others run, wherever it stands in the queue: the others carry on, nothing new starts, and it
  // runs once they are done.
  for (const during of [
    [item("a", { state: "working" }), item("last", { state: "working", attempts: 2 }), item("c", { state: "working" }), item("d")],
    [item("last", { state: "working", attempts: 2 }), item("a", { state: "working" }), item("c", { state: "working" }), item("d")],
  ]) {
    assert.deepEqual(ids(currentAutoItems(during, undefined, capacity)).sort(), ["a", "c"]);
    const after = updateAutoItem(updateAutoItem(during, "a", { state: "done" }), "c", { state: "done" });
    assert.deepEqual(ids(currentAutoItems(after, undefined, capacity)), ["last"]);
    assert.deepEqual(ids(currentAutoItems(updateAutoItem(after, "last", { state: "done" }), undefined, capacity)), ["d"]);
  }
  // A reload that interrupted three runs for the second time: they are restored one after another.
  const twice = ["a", "b", "c"].map(id => item(id, { state: "working", interruptions: 2 }));
  assert.deepEqual(ids(currentAutoItems(twice, undefined, capacity)), ["a"]);
  assert.deepEqual(ids(currentAutoItems(updateAutoItem(twice, "a", { state: "done" }), undefined, capacity)), ["b"]);
});

test("what has been started stays in hand when it turns out larger than it looked", () => {
  // Three uploads of unknown size were started together. Opened, each is a night of large frames.
  const capacity = { lanes: 6, memory: 4 };
  const items = [item("a", { state: "working" }), item("b", { state: "working" }), item("c", { state: "working" }), item("d")];
  assert.deepEqual(ids(currentAutoItems(items, undefined, capacity, () => 2.5)), ["a", "b", "c"], "Setting one aside would not give its memory back");
  // Nothing new is begun until there is room for it.
  assert.deepEqual(ids(currentAutoItems(updateAutoItem(updateAutoItem(items, "a", { state: "done" }), "b", { state: "done" }), undefined, capacity, () => 2.5)), ["c"]);
  assert.deepEqual(ids(currentAutoItems(items, undefined, { lanes: 2, memory: 100 })), ["a", "b", "c"], "Nor for a lane");
});

test("a server run takes no lane here, and one at a time is sent", () => {
  const capacity = { lanes: 2, memory: 1.2 };
  const weight = () => 0.6;
  const items = [item("server1", { execution: "server" }), item("server2", { execution: "server" }), item("a"), item("b"), item("c")];
  // The second server run waits for the first without holding back the browser runs behind it.
  assert.deepEqual(ids(currentAutoItems(items, undefined, capacity, weight)), ["server1", "a", "b"]);
  assert.deepEqual(ids(currentAutoItems(updateAutoItem(items, "server1", { state: "done" }), undefined, capacity, weight)), ["server2", "a", "b"]);
});

// The account's record of an archive night this browser has not opened: its frame count from the archive
// list, and no size. The size is recorded when the browser registers its copy.
const imported = (sourceName, frameCount = 78) => ({ sourceName, sourceSize: 0, frameCount });
const laptop = autoCapacity(8, 8);

test("an archive night the browser has not opened yet is weighed by its archive", () => {
  assert.equal(autoWeight(imported("MicroObservatory-HAT-P-32-2026-11-02.zip")), 0.6);
  assert.equal(autoWeight(imported("LCO-TOI-1-2026-11-02.zip")), 2.5);
  assert.equal(autoWeight(imported("Liverpool-WASP-12-2026-11-02.zip")), 1.2);
  assert.equal(autoWeight(imported("ESO-WASP-18-2025-03-04.zip")), 1.2);
  assert.equal(autoWeight(imported("NOIRLab-WASP-18-2025-03-04.zip")), 0.6);
  assert.equal(autoWeight(imported("night.zip")), 1.2);
  assert.equal(autoWeight({ sourceName: "MicroObservatory-HAT-P-32-2026-11-02.zip" }), 0.6, "No frame count either");
  // A known size decides, whatever the archive.
  assert.equal(autoWeight({ sourceName: "MicroObservatory-HAT-P-32-2026-11-02.zip", sourceSize: 330 * MB, frameCount: 100 }), 1.2);
  assert.equal(autoWeight({ sourceName: "LCO-TOI-1-2026-11-02.zip", sourceSize: 300 * MB, frameCount: 100 }), 1.2);
});

test("six imported MicroObservatory nights fill six lanes without waiting for each other to be opened", () => {
  const records = Object.fromEntries(Array.from({ length: 8 }, (_, index) => [`night${index}`, imported("MicroObservatory-HAT-P-32-2026-11-02.zip")]));
  const weight = entry => autoWeight(records[entry.id]);
  let items = Object.keys(records).map(id => item(id));
  assert.equal(currentAutoItems(items, undefined, laptop, weight).length, 6);
  // Opening them changes nothing: each registers the size the queue already allowed for.
  for (const id of ["night0", "night1", "night2", "night3", "night4", "night5"]) {
    items = updateAutoItem(items, id, { state: "working" });
    records[id] = { ...records[id], sourceSize: 50 * MB };
  }
  assert.deepEqual(ids(currentAutoItems(items, undefined, laptop, weight)), ["night0", "night1", "night2", "night3", "night4", "night5"]);
  // A browser that reports no memory is allowed half as much: three at a time.
  assert.equal(currentAutoItems(Object.keys(records).map(id => item(id)), undefined, autoCapacity(8, undefined), weight).length, 3);
});

test("imported LCO nights start one at a time, with room left for small ones", () => {
  const records = { lco1: imported("LCO-TOI-1-2026-11-02.zip", 122), lco2: imported("LCO-TOI-1-2026-11-03.zip", 122),
    small1: imported("MicroObservatory-HAT-P-32-2026-11-02.zip"), small2: imported("MicroObservatory-HAT-P-32-2026-11-03.zip"),
    small3: imported("MicroObservatory-HAT-P-32-2026-11-04.zip") };
  const weight = entry => autoWeight(records[entry.id]);
  // Three would be opened together if each counted as mid-sized, then hold 2.5 GiB each against an allowance of 4.
  assert.deepEqual(ids(currentAutoItems([item("lco1"), item("lco2"), item("small1")], undefined, laptop, weight)), ["lco1"]);
  assert.deepEqual(ids(currentAutoItems([item("lco1"), item("small1"), item("small2"), item("small3")], undefined, laptop, weight)), ["lco1", "small1", "small2"]);
  // The size it registers is the size the queue allowed for, so nothing more is started beside it.
  records.lco1 = { ...records.lco1, sourceSize: 1956 * MB };
  assert.deepEqual(ids(currentAutoItems([item("lco1", { state: "working" }), item("lco2"), item("small1")], undefined, laptop, weight)), ["lco1"]);
});

test("imported Liverpool nights are taken three at a time until their sizes are known", () => {
  const records = Object.fromEntries(Array.from({ length: 6 }, (_, index) => [`night${index}`, imported("Liverpool-WASP-12-2026-11-02.zip", 40)]));
  const weight = entry => autoWeight(records[entry.id]);
  let items = Object.keys(records).map(id => item(id));
  assert.deepEqual(ids(currentAutoItems(items, undefined, laptop, weight)), ["night0", "night1", "night2"]);
  // Short binned sequences turn out small, which makes room for more.
  for (const id of ["night0", "night1", "night2"]) {
    items = updateAutoItem(items, id, { state: "working" });
    records[id] = { ...records[id], sourceSize: 14 * MB };
  }
  assert.deepEqual(ids(currentAutoItems(items, undefined, laptop, weight)), ["night0", "night1", "night2", "night3"]);
});
