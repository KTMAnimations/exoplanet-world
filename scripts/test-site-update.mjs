import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { siteUpdating } from "../src/lib/site-update.ts";

test("the site holds new work only until a deployment's request lapses, and never for one set far ahead", async t => {
  const root = await mkdtemp(join(tmpdir(), "site-update-"));
  process.env.EXOPLANET_WORLD_WORK_ROOT = root;
  t.after(async () => { delete process.env.EXOPLANET_WORLD_WORK_ROOT; await rm(root, { recursive: true, force: true }); });
  assert.equal(await siteUpdating(1_000_000), false, "No request");
  await writeFile(join(root, ".draining"), "1120\n");
  assert.equal(await siteUpdating(1_000_000), true);
  assert.equal(await siteUpdating(1_120_000), false, "A receiver that stopped renewing its request no longer holds work back");
  await writeFile(join(root, ".draining"), String(1000 + 3601));
  assert.equal(await siteUpdating(1_000_000), false);
  await writeFile(join(root, ".draining"), "soon");
  assert.equal(await siteUpdating(1_000_000), false);
});
