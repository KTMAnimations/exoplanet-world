// Fast storage/integrity tests. Real pinned-WASM imports and complete reduction
// comparisons separately cover the compiler and scientific behavior.
import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtemp, mkdir, writeFile, readFile, readdir, rm, utimes, symlink } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { prepareBytecodeCache, bytecodeRuntimeFingerprint } from "../services/worker/app/exotic_bytecode.mjs";

const hash = bytes => createHash("sha256").update(bytes).digest("hex");
const interpreter = { implementation: "cpython", version: [3, 12, 1], tag: "cpython-312", magic: "cb0d0d0a", optimize: 0 };
const header = interpreter.magic + "03000000" + "12".repeat(8);
const target = source => `/bytecode${source.slice(0, -3)}.cpython-312.pyc`;

async function fixture(t) {
  const root = await mkdtemp(path.join(tmpdir(), "science-bytecode-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const runtime = path.join(root, "runtime"), cache = path.join(root, "cache");
  await mkdir(runtime);
  const sourceFiles = new Map(), compiledFiles = new Map();
  const files = ["/science/app/example.py", "/lib/python3.12/site-packages/late.py"].map((source, i) => {
    const original = Buffer.from(`value = ${i}\n`), compiled = Buffer.concat([Buffer.from(header, "hex"), Buffer.from(`compiled-${i}`)]);
    sourceFiles.set(source, original); compiledFiles.set(source, compiled);
    return { source, sha256: hash(compiled), bytes: compiled.length, sourceSha256: hash(original),
      sourceBytes: original.length, header, photometry: i === 0 };
  });
  const manifest = { pyodide: "0.26.4", packages: ["numpy"], runtimeFiles: { "numpy.whl": "e".repeat(64) }, pythonSha256: "f".repeat(64) };
  const index = { version: 1, interpreter, files, pythonSha256: manifest.pythonSha256, runtimeFingerprint: bytecodeRuntimeFingerprint(manifest) };
  const publish = async () => {
    const data = JSON.stringify(index); manifest.bytecodeSha256 = hash(data);
    await writeFile(path.join(runtime, "bytecode-index.json"), data);
  };
  await publish();
  const fakePython = () => {
    const memory = new Map([...sourceFiles].map(([name, bytes]) => [name, Buffer.from(bytes)]));
    const writes = [];
    const lookup = name => { if (!memory.has(name)) throw Error("Missing MEMFS file"); return memory.get(name); };
    const python = { memory, writes, activated: false, FS: {
      stat: name => ({ size: lookup(name).length }),
      readFile: name => Buffer.from(lookup(name)), mkdirTree: () => {},
      writeFile: (name, bytes) => { writes.push({ name, bytes: Buffer.from(bytes) }); memory.set(name, Buffer.from(bytes)); },
    }, runPython: code => {
      if (code.includes("json.dumps")) return JSON.stringify(interpreter);
      assert.match(code, /sys\.pycache_prefix/); python.activated = true;
    } };
    return python;
  };
  const cacheFile = record => path.join(cache, "bytecode-v1", manifest.bytecodeSha256, record.sha256 + ".pyc");
  const seed = async record => { const file = cacheFile(record); await mkdir(path.dirname(file), { recursive: true }); await writeFile(file, compiledFiles.get(record.source)); };
  return { root, runtime, cache, manifest, index, files, sourceFiles, compiledFiles, publish, fakePython, cacheFile, seed };
}

test("cold imports save exact code; warm reuse verifies source and body and keeps sources", async t => {
  const f = await fixture(t), cold = f.fakePython();
  const cache = await prepareBytecodeCache(cold, f.runtime, f.cache, f.manifest);
  assert.equal(cache.statistics.enabled, true); assert.equal(cache.statistics.restored, 0);
  for (const record of f.files) {
    const auto = Buffer.from(f.compiledFiles.get(record.source)); auto.fill(0, 4, 16); // Normal timestamp header.
    cold.memory.set(target(record.source), auto);
  }
  await cache.save(); await cache.save();
  assert.equal(cache.statistics.stored, 2);
  const warm = f.fakePython(), restored = await prepareBytecodeCache(warm, f.runtime, f.cache, f.manifest);
  assert.equal(restored.statistics.restored, 2);
  assert.equal(warm.writes.length, 2);
  for (const record of f.files) {
    assert.deepEqual(warm.memory.get(target(record.source)), f.compiledFiles.get(record.source));
    assert.deepEqual(warm.memory.get(record.source), f.sourceFiles.get(record.source));
  }
  await restored.save(); assert.equal(restored.statistics.stored, 0);
});

test("a valid source-hash header cannot authorize a corrupted body; source rebuild repairs it", async t => {
  const f = await fixture(t), record = f.files[0]; await f.seed(record);
  const corrupt = Buffer.from(f.compiledFiles.get(record.source)); corrupt[16] ^= 1;
  await writeFile(f.cacheFile(record), corrupt);
  const python = f.fakePython(), cache = await prepareBytecodeCache(python, f.runtime, f.cache, f.manifest, { photometryOnly: true });
  assert.equal(cache.statistics.rejected, 1); assert.equal(python.writes.length, 0);
  python.memory.set(target(record.source), f.compiledFiles.get(record.source));
  await cache.save(); assert.deepEqual(await readFile(f.cacheFile(record)), f.compiledFiles.get(record.source));
});

test("changed source, absent source, and the photometry profile never select unrelated code", async t => {
  const f = await fixture(t); for (const record of f.files) await f.seed(record);
  const changed = f.fakePython(), original = Buffer.from(changed.memory.get(f.files[0].source));
  original[0] ^= 1; changed.memory.set(f.files[0].source, original);
  const result = await prepareBytecodeCache(changed, f.runtime, f.cache, f.manifest);
  assert.equal(result.statistics.restored, 1); assert.equal(changed.memory.has(target(f.files[0].source)), false);
  const worker = f.fakePython(); worker.memory.delete(f.files[1].source);
  const subset = await prepareBytecodeCache(worker, f.runtime, f.cache, f.manifest, { photometryOnly: true });
  assert.equal(subset.statistics.eligible, 1); assert.equal(subset.statistics.restored, 1);
});

test("untrusted index, older manifest, changed dependencies and incompatible compiler use source", async t => {
  const f = await fixture(t);
  const cases = [
    { ...f.manifest, bytecodeSha256: undefined }, { ...f.manifest, bytecodeSha256: "0".repeat(64) },
    { ...f.manifest, pythonSha256: "0".repeat(64) }, { ...f.manifest, packages: ["numpy", "scipy"] },
  ];
  for (const manifest of cases) {
    const python = f.fakePython(), cache = await prepareBytecodeCache(python, f.runtime, f.cache, manifest);
    assert.equal(cache.statistics.enabled, false); assert.equal(python.activated, false); await cache.save();
  }
  f.index.interpreter = { ...interpreter, optimize: 1 }; await f.publish();
  assert.equal((await prepareBytecodeCache(f.fakePython(), f.runtime, f.cache, f.manifest)).statistics.enabled, false);
});

test("unsafe paths, duplicate records, invalid headers and excessive sizes are rejected before imports", async t => {
  const f = await fixture(t), original = structuredClone(f.files[0]);
  for (const change of [{ source: "/science/../escape.py" }, { source: "/observations/input.py" },
    { bytes: 9 * 1024 ** 2 }, { header: interpreter.magic + "01000000" + "12".repeat(8) }]) {
    f.index.files = [{ ...original, ...change }]; await f.publish();
    const python = f.fakePython(), cache = await prepareBytecodeCache(python, f.runtime, f.cache, f.manifest);
    assert.equal(cache.statistics.enabled, false); assert.equal(python.writes.length, 0);
  }
  f.index.files = [original, original]; await f.publish();
  assert.equal((await prepareBytecodeCache(f.fakePython(), f.runtime, f.cache, f.manifest)).statistics.enabled, false);
  const oversized = Buffer.alloc(2 * 1024 ** 2 + 1);
  await writeFile(path.join(f.runtime, "bytecode-index.json"), oversized); f.manifest.bytecodeSha256 = hash(oversized);
  assert.equal((await prepareBytecodeCache(f.fakePython(), f.runtime, f.cache, f.manifest)).statistics.enabled, false);
});

test("truncated cache, optional storage failure and mismatched compilation never fail the operation", async t => {
  const f = await fixture(t), record = f.files[0]; await f.seed(record);
  await writeFile(f.cacheFile(record), Buffer.from("truncated"));
  const python = f.fakePython(), cache = await prepareBytecodeCache(python, f.runtime, f.cache, f.manifest);
  assert.equal(cache.statistics.rejected, 1); assert.equal(python.writes.length, 0);
  const wrong = Buffer.from(f.compiledFiles.get(record.source)); wrong[16] ^= 1;
  python.memory.set(target(record.source), wrong); await cache.save();
  assert.equal(cache.statistics.mismatched, 1); assert.equal(cache.statistics.stored, 0);
  const unavailable = path.join(f.root, "not-a-directory"); await writeFile(unavailable, "occupied");
  const untouched = f.fakePython(), failed = await prepareBytecodeCache(untouched, f.runtime, unavailable, f.manifest);
  assert.equal(failed.statistics.enabled, false); assert.equal(untouched.activated, false); await failed.save();
  const saveFailure = f.fakePython(), saving = await prepareBytecodeCache(saveFailure, f.runtime, f.cache, f.manifest);
  saveFailure.memory.set(target(record.source), f.compiledFiles.get(record.source));
  await rm(path.dirname(f.cacheFile(record)), { recursive: true });
  await saving.save(); assert.ok(saving.statistics.writeFailures > 0);
});

test("concurrent workers publish whole verified files without partial leftovers", async t => {
  const f = await fixture(t), workers = [f.fakePython(), f.fakePython()];
  const caches = await Promise.all(workers.map(python => prepareBytecodeCache(python, f.runtime, f.cache, f.manifest)));
  for (const python of workers) for (const record of f.files) python.memory.set(target(record.source), f.compiledFiles.get(record.source));
  await Promise.all(caches.map(cache => cache.save()));
  for (const record of f.files) assert.deepEqual(await readFile(f.cacheFile(record)), f.compiledFiles.get(record.source));
  assert.equal((await readdir(path.dirname(f.cacheFile(f.files[0])))).some(name => name.endsWith(".partial")), false);
});

test("retention touches only old derived generations and cache directory symlinks are refused", async t => {
  const f = await fixture(t), base = path.join(f.cache, "bytecode-v1"); await mkdir(base, { recursive: true });
  for (const [i, name] of ["1", "2", "3"].entries()) {
    const folder = path.join(base, name.repeat(64)); await mkdir(folder); await utimes(folder, new Date(i * 1000), new Date(i * 1000));
  }
  const observations = path.join(base, "observations"); await mkdir(observations); await writeFile(path.join(observations, "keep"), "saved");
  await symlink(observations, path.join(base, "4".repeat(64)));
  await prepareBytecodeCache(f.fakePython(), f.runtime, f.cache, f.manifest);
  const names = await readdir(base);
  assert.ok(names.includes("3".repeat(64))); assert.ok(!names.includes("1".repeat(64)) && !names.includes("2".repeat(64)));
  assert.equal(await readFile(path.join(observations, "keep"), "utf8"), "saved");
  const other = path.join(f.root, "linked"); await mkdir(other); await symlink(base, path.join(other, "bytecode-v1"));
  const python = f.fakePython(), cache = await prepareBytecodeCache(python, f.runtime, other, f.manifest);
  assert.equal(cache.statistics.enabled, false); assert.equal(python.activated, false);
});

async function nextGeneration(f) {
  const previous = f.manifest.bytecodeSha256;
  f.manifest.pythonSha256 = "a".repeat(64);
  f.index.pythonSha256 = f.manifest.pythonSha256;
  await f.publish();
  assert.notEqual(f.manifest.bytecodeSha256, previous);
  return previous;
}

test("an unrelated release reuses exact code then promotes it into the current generation", async t => {
  const f = await fixture(t); for (const record of f.files) await f.seed(record);
  const previous = await nextGeneration(f), python = f.fakePython();
  const cache = await prepareBytecodeCache(python, f.runtime, f.cache, f.manifest);
  assert.equal(cache.statistics.reused, 2); assert.equal(cache.statistics.restored, 2);
  for (const record of f.files) assert.deepEqual(python.memory.get(target(record.source)), f.compiledFiles.get(record.source));
  await cache.save(); assert.equal(cache.statistics.stored, 2);
  const warm = await prepareBytecodeCache(f.fakePython(), f.runtime, f.cache, f.manifest);
  assert.equal(warm.statistics.restored, 2); assert.equal(warm.statistics.reused, 0);
  assert.deepEqual(new Set(await readdir(path.join(f.cache, "bytecode-v1"))), new Set([previous, f.manifest.bytecodeSha256]));
});

test("previous code never bypasses current source, compiler, index or body verification", async t => {
  const f = await fixture(t); for (const record of f.files) await f.seed(record);
  const previous = await nextGeneration(f), record = f.files[0];
  const previousFile = path.join(f.cache, "bytecode-v1", previous, record.sha256 + ".pyc");
  const corrupt = Buffer.from(f.compiledFiles.get(record.source)); corrupt[16] ^= 1;
  await writeFile(previousFile, corrupt);
  const python = f.fakePython(), cache = await prepareBytecodeCache(python, f.runtime, f.cache, f.manifest);
  assert.equal(cache.statistics.reused, 1); assert.equal(cache.statistics.rejected, 1);
  assert.equal(python.memory.has(target(record.source)), false);
  await writeFile(previousFile, f.compiledFiles.get(record.source));
  const changed = f.fakePython(); changed.memory.set(record.source, Buffer.alloc(record.sourceBytes));
  const mismatch = await prepareBytecodeCache(changed, f.runtime, f.cache, f.manifest);
  assert.equal(mismatch.statistics.reused, 1); assert.equal(changed.memory.has(target(record.source)), false);
  f.index.interpreter = { ...interpreter, magic: "00000000" }; await f.publish();
  const invalid = f.fakePython(), result = await prepareBytecodeCache(invalid, f.runtime, f.cache, f.manifest);
  assert.equal(result.statistics.enabled, false); assert.equal(invalid.writes.length, 0);
});

test("changed module code is compiled anew while unchanged modules remain reusable", async t => {
  const f = await fixture(t); for (const record of f.files) await f.seed(record);
  const record = f.files[0], body = Buffer.concat([Buffer.from(header, "hex"), Buffer.from("new compiled value")]);
  const original = Buffer.from("value = 99\n");
  Object.assign(record, { sha256: hash(body), bytes: body.length, sourceSha256: hash(original), sourceBytes: original.length });
  f.compiledFiles.set(record.source, body); f.sourceFiles.set(record.source, original);
  await nextGeneration(f);
  const python = f.fakePython(), result = await prepareBytecodeCache(python, f.runtime, f.cache, f.manifest);
  assert.equal(result.statistics.reused, 1); assert.equal(python.memory.has(target(record.source)), false);
  python.memory.set(target(record.source), body); await result.save();
  assert.equal(result.statistics.stored, 2); assert.equal(result.statistics.mismatched, 0);
  assert.deepEqual(await readFile(f.cacheFile(record)), body);
});

test("fallback consults only the newest real previous directory and remains optional", async t => {
  const f = await fixture(t); for (const record of f.files) await f.seed(record);
  const previous = await nextGeneration(f), base = path.join(f.cache, "bytecode-v1");
  await utimes(path.join(base, previous), new Date(1), new Date(1));
  const latest = path.join(base, "9".repeat(64)); await mkdir(latest); await utimes(latest, new Date(2000), new Date(2000));
  const unrelated = path.join(f.root, "unrelated"); await mkdir(unrelated); await symlink(unrelated, path.join(base, "8".repeat(64)));
  const result = await prepareBytecodeCache(f.fakePython(), f.runtime, f.cache, f.manifest);
  assert.equal(result.statistics.restored, 0); assert.equal(result.statistics.reused, 0);
  assert.equal((await readdir(base)).includes(previous), false);
});

test("concurrent promotions and a removed previous generation preserve whole verified code", async t => {
  const f = await fixture(t); for (const record of f.files) await f.seed(record);
  const previous = await nextGeneration(f);
  const python = [f.fakePython(), f.fakePython()];
  const caches = await Promise.all(python.map(p => prepareBytecodeCache(p, f.runtime, f.cache, f.manifest)));
  for (const cache of caches) assert.equal(cache.statistics.reused, 2);
  await rm(path.join(f.cache, "bytecode-v1", previous), { recursive: true });
  await Promise.all(caches.map(cache => cache.save()));
  for (const record of f.files) assert.deepEqual(await readFile(f.cacheFile(record)), f.compiledFiles.get(record.source));
  assert.equal((await readdir(path.dirname(f.cacheFile(f.files[0])))).some(name => name.endsWith(".partial")), false);
});

test("a corrupt current body can recover from an independently verified previous copy", async t => {
  const f = await fixture(t); for (const record of f.files) await f.seed(record);
  await nextGeneration(f);
  const record = f.files[0]; await mkdir(path.dirname(f.cacheFile(record)), { recursive: true });
  const corrupt = Buffer.from(f.compiledFiles.get(record.source)); corrupt[16] ^= 1;
  await writeFile(f.cacheFile(record), corrupt);
  const python = f.fakePython(), result = await prepareBytecodeCache(python, f.runtime, f.cache, f.manifest);
  assert.equal(result.statistics.reused, 2); assert.equal(result.statistics.rejected, 1);
  assert.deepEqual(python.memory.get(target(record.source)), f.compiledFiles.get(record.source));
  await result.save();
  assert.deepEqual(await readFile(f.cacheFile(record)), f.compiledFiles.get(record.source));
});
