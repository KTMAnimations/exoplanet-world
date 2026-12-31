import test from "node:test";
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { AUTO_IMPORT_LIMIT, addAutoImport, parseAutoImports } from "../src/lib/auto-queue.ts";
import { correctedQueue } from "../src/lib/noirlab-corrections.ts";
import { pendingCorrections, claimCorrections } from "../src/lib/noirlab-delivery.ts";

const run = { name: "WASP-5", night: "2009-08-05", frames: 501, runId: "combined", query: { target: "WASP-5" } };
const batch = { revision: randomUUID(), deleted: ["gone"], retired: ["short", "long"], imports: [run, run] };

test("combine partials once, retaining other runs and providers", () => {
  let items = [];
  for (const [provider, runId] of [["noirlab", "short"], ["lco", "short"], ["noirlab", "long"], ["noirlab", "other"]])
    items = addAutoImport(items, { ...run, provider, runId });
  const fixed = correctedQueue([{ id: "gone" }, { id: "keep" }], items, batch);
  assert.deepEqual(fixed.queue, [{ id: "keep" }]);
  assert.deepEqual(fixed.imports.slice(0, 2), [items[1], items[3]]);
  assert.deepEqual(parseAutoImports(JSON.stringify(fixed.imports)).map(item => item.key), ["lco:short", "noirlab:other", "noirlab:combined"]);
  assert.deepEqual(fixed.imports[2].query, run.query);
  fixed.imports[2].state = "review";
  assert.deepEqual(correctedQueue(fixed.queue, fixed.imports, batch), fixed);
});

test("never truncate a full queue to fit replacements", () => {
  const items = Array.from({ length: AUTO_IMPORT_LIMIT }, (_, i) => ({ runId: String(i), provider: "lco" }));
  assert.equal(correctedQueue([], items, batch), null);
  assert.equal(items.length, AUTO_IMPORT_LIMIT);
});

test("one browser receives imports, all devices clean up, other accounts unaffected", async t => {
  const dir = await mkdtemp(join(tmpdir(), "noirlab-"));
  const old = process.env.EXOPLANET_WORLD_DATA_ROOT;
  process.env.EXOPLANET_WORLD_DATA_ROOT = dir;
  t.after(async () => {
    if (old === undefined) delete process.env.EXOPLANET_WORLD_DATA_ROOT;
    else process.env.EXOPLANET_WORLD_DATA_ROOT = old;
    await rm(dir, { recursive: true });
  });
  const owner = randomUUID(), second = randomUUID(), devices = [randomUUID(), randomUUID()];
  const archive = join(dir, "account-settings", owner + ".archive");
  await mkdir(archive, { recursive: true });
  await writeFile(join(archive, "noirlab-corrections.json"), JSON.stringify(batch));
  assert.equal(await pendingCorrections(second), undefined);
  assert.equal(await claimCorrections(second, batch.revision, devices[0], false), false);
  assert.equal(await claimCorrections(owner, randomUUID(), devices[0], false), false);
  assert.equal(await claimCorrections(owner, batch.revision, devices[0], true), false);
  const results = await Promise.all(devices.map(device => claimCorrections(owner, batch.revision, device, false)));
  assert.equal(results.filter(Boolean).length, 1);
  const device = devices[results.indexOf(true)];
  assert.equal(await claimCorrections(owner, batch.revision, device, false), true);
  assert.equal(await claimCorrections(owner, batch.revision, devices[results.indexOf(false)], true), false);
  assert.deepEqual(await pendingCorrections(owner), batch);
  assert.equal(await claimCorrections(owner, batch.revision, device, true), true);
  assert.deepEqual(await pendingCorrections(owner), { ...batch, imports: [] });
  assert.equal(await claimCorrections(owner, batch.revision, device, false), false);
});
