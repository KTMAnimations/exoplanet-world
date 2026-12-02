import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

process.env.EXOPLANET_WORLD_DATA_ROOT = await mkdtemp(join(tmpdir(), "archive-submitted-"));
const { knownSubmittedDatasets, rememberSubmittedDatasets } = await import("../src/lib/archive-flags.ts");
const owner = "11111111-1111-4111-8111-111111111111", other = "22222222-2222-4222-8222-222222222222";
const key = letter => letter.repeat(64);
const record = id => ({ id, target: "WASP-12 b", star: "WASP-12", observedAt: "2026-11-28", observerCode: "TEST", url: `https://apps.aavso.org/exosite/g/${id}/` });

test("a completed AAVSO check is remembered per account and replaced by the next one", async () => {
  assert.equal((await knownSubmittedDatasets(owner)).size, 0);
  await rememberSubmittedDatasets(owner, [[key("a"), [record("20251")]], [key("b"), []]]);
  assert.deepEqual([...(await knownSubmittedDatasets(owner)).keys()], [key("a")]);
  assert.equal((await knownSubmittedDatasets(other)).size, 0, "another account sees nothing");
  const saved = JSON.parse(await readFile(join(process.env.EXOPLANET_WORLD_DATA_ROOT, "account-settings", `${owner}.archive`, "submitted.json"), "utf8"));
  assert.equal(saved[key("a")][0].id, "20251");
  // A withdrawn record disappears at the next completed check; an untouched dataset stays.
  await rememberSubmittedDatasets(owner, [[key("a"), []], [key("c"), [record("20300")]]]);
  assert.deepEqual([...(await knownSubmittedDatasets(owner)).keys()], [key("c")]);
});
