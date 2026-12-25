import test from "node:test";
import assert from "node:assert/strict";
import { removeUnreferencedObservations } from "../src/lib/browser-disk-storage.ts";

const day = 24 * 60 * 60_000;
const file = (name, lastModified, locked = false) => ({ kind: "file", name,
  getFile: async () => { if (locked) throw new DOMException("In use", "NoModificationAllowedError"); return { lastModified }; } });
const folder = (name, entries, removed) => ({ kind: "directory", name,
  async *values() { yield* entries; },
  getDirectoryHandle: async child => { const found = entries.find(entry => entry.name === child); if (!found) throw new DOMException("Missing", "NotFoundError"); return found; },
  removeEntry: async child => { removed.push(child); } });

test("only idle observation folders that no saved record refers to are removed", async () => {
  const removed = [], key = letter => letter.repeat(64), old = Date.now() - 3 * day;
  const tree = folder("root", [folder("exoplanet-local-v1", [
    folder(key("a"), [folder("sources", [file("frame", old)], removed)], removed),                 //saved observation folder
    folder(key("b"), [folder("sources", [file("frame", old)], removed), folder("filesystem", [file("db", old)], removed)], removed), //left behind folder
    folder(key("c"), [folder("sources", [file("frame", old), file("new", Date.now())], removed)], removed), //written today folder
    folder(key("d"), [folder("filesystem", [file("db", old, true)], removed)], removed),            //open in a worker
    folder(key("e"), [folder("sources", [], removed)], removed),                                     //about to receive files
    folder("notes", [file("x", old)], removed),                                                      //not an observation folder
  ], removed)], removed);
  globalThis.navigator ??= {};
  Object.defineProperty(globalThis.navigator, "storage", { configurable: true, value: { getDirectory: async () => tree } });
  assert.deepEqual(await removeUnreferencedObservations(new Set([key("a")])), [key("b")]);
  assert.deepEqual(removed, [key("b")]);
});

test("a browser with no observation storage has nothing to remove", async () => {
  Object.defineProperty(globalThis.navigator, "storage", { configurable: true,
    value: { getDirectory: async () => ({ getDirectoryHandle: async () => { throw new DOMException("Missing", "NotFoundError"); } }) } });
  assert.deepEqual(await removeUnreferencedObservations(new Set()), []);
});
