import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import path from "node:path";
import { configureFileIntegrityCache, fileSha256, flushFileIntegrityCache } from "../services/worker/app/file_integrity.mjs";

const digest = bytes => createHash("sha256").update(bytes).digest("hex");
function fixture(t, bytes = Buffer.from("original observation")) {
  const root = fs.mkdtempSync(path.join(tmpdir(), "verified-input-"));
  const source = path.join(root, "input.fits");
  fs.writeFileSync(source, bytes);
  const descriptors = [];
  const nodefs = {};
  const virtual = { filesystems: { NODEFS: nodefs }, getStream: descriptor => ({ nfd: descriptor, node: { mount: { type: nodefs } } }) };
  let reads = 0;
  const read = fs.readSync;
  t.mock.method(fs, "readSync", (...args) => { reads++; return read(...args); });
  syncBuiltinESMExports();
  t.after(() => {
    t.mock.restoreAll(); syncBuiltinESMExports();
    for (const descriptor of descriptors) fs.closeSync(descriptor);
    fs.rmSync(root, { recursive: true, force: true });
  });
  return { source, root, virtual, reads: () => reads,
    open: () => { const fd = fs.openSync(source, "r"); descriptors.push(fd); return fd; } };
}

test("reopening an unchanged original reuses its exact checksum without reading its bytes again", t => {
  const bytes = Buffer.alloc(3 * 1024 ** 2, 173), f = fixture(t, bytes);
  assert.equal(fileSha256(f.virtual, f.open(), 0), digest(bytes));
  const reads = f.reads(); assert.ok(reads > 0);
  assert.equal(fileSha256(f.virtual, f.open(), 0), digest(bytes));
  assert.equal(f.reads(), reads);
  const separate = { ...f.virtual };
  assert.equal(fileSha256(separate, f.open(), 0), digest(bytes));
  assert.ok(f.reads() > reads, "another interpreter independently verifies bytes");
});

test("same-size changes invalidate the checksum even when the original modification time is restored", t => {
  const f = fixture(t), original = fs.statSync(f.source);
  const fd = f.open();
  assert.equal(fileSha256(f.virtual, fd, 0), digest("original observation"));
  const reads = f.reads();
  fs.writeFileSync(f.source, "modified observation");
  fs.utimesSync(f.source, original.atime, original.mtime);
  assert.equal(fileSha256(f.virtual, fd, 0), digest("modified observation"));
  assert.ok(f.reads() > reads);
});

test("a replaced pathname cannot supply the old file's checksum", t => {
  const f = fixture(t), old = f.open();
  assert.equal(fileSha256(f.virtual, old, 0), digest("original observation"));
  fs.renameSync(f.source, path.join(f.root, "old.fits"));
  fs.writeFileSync(f.source, "replacement");
  assert.equal(fileSha256(f.virtual, f.open(), 0), digest("replacement"));
  assert.equal(fileSha256(f.virtual, old, 0), digest("original observation"));
});

test("partial checksums remain distinct from whole-file and empty checksums", t => {
  const bytes = Buffer.from("original observation"), f = fixture(t, bytes), fd = f.open();
  for (const offset of [0, 3, bytes.length, 3, 0]) {
    assert.equal(fileSha256(f.virtual, fd, offset), digest(bytes.subarray(offset)));
  }
});

test("changes during hashing fail and cannot seed a reusable checksum", t => {
  const f = fixture(t), fd = f.open(), read = fs.readSync;
  let changed = false;
  t.mock.method(fs, "readSync", (...args) => {
    const length = read(...args);
    if (!changed && length) { changed = true; fs.appendFileSync(f.source, " changed"); }
    return length;
  });
  syncBuiltinESMExports();
  assert.throws(() => fileSha256(f.virtual, fd, 0), /changed during its integrity check/);
  assert.equal(fileSha256(f.virtual, fd, 0), digest("original observation changed"));
});

test("memory-backed inputs use the Python fallback and invalid offsets fail closed", t => {
  const f = fixture(t), fd = f.open();
  const memory = { ...f.virtual, getStream: () => ({ nfd: fd, node: { mount: { type: {} } } }) };
  assert.equal(fileSha256(memory, fd, 0), null);
  for (const offset of [-1, 0.5, Number.MAX_SAFE_INTEGER + 1]) {
    assert.throws(() => fileSha256(f.virtual, fd, offset), /Invalid checksum input/);
  }
});

test("private receipts reuse unchanged bytes in a fresh interpreter and invalidate changed originals", t => {
  const f = fixture(t), receipt = path.join(f.root, "verified.json");
  configureFileIntegrityCache(f.virtual, receipt);
  assert.equal(fileSha256(f.virtual, f.open(), 0), digest("original observation"));
  flushFileIntegrityCache(f.virtual);
  assert.equal(fs.statSync(receipt).mode & 0o777, 0o600);
  const retry = { ...f.virtual };
  configureFileIntegrityCache(retry, receipt);
  const reads = f.reads();
  assert.equal(fileSha256(retry, f.open(), 0), digest("original observation"));
  assert.equal(f.reads(), reads, "a restarted interpreter does not reread unchanged data");
  const original = fs.statSync(f.source);
  fs.writeFileSync(f.source, "modified observation");
  fs.utimesSync(f.source, original.atime, original.mtime);
  const changed = { ...f.virtual };
  configureFileIntegrityCache(changed, receipt);
  const before = f.reads();
  assert.equal(fileSha256(changed, f.open(), 0), digest("modified observation"));
  assert.ok(f.reads() > before);
});

test("checkpointed hashes survive interruption before the final flush", t => {
  const f = fixture(t), receipt = path.join(f.root, "verified.json"), fd = f.open();
  configureFileIntegrityCache(f.virtual, receipt);
  for (let offset = 0; offset < 20; offset++) fileSha256(f.virtual, fd, offset);
  assert.equal(JSON.parse(fs.readFileSync(receipt)).entries.length, 20);
  const retry = { ...f.virtual };
  configureFileIntegrityCache(retry, receipt);
  const reads = f.reads();
  assert.equal(fileSha256(retry, fd, 0), digest("original observation"));
  assert.equal(f.reads(), reads);
});

test("corrupt or incomplete receipt files fall back to full verification", t => {
  const f = fixture(t), receipt = path.join(f.root, "verified.json"), fd = f.open();
  configureFileIntegrityCache(f.virtual, receipt);
  fileSha256(f.virtual, fd, 0); flushFileIntegrityCache(f.virtual);
  const valid = JSON.parse(fs.readFileSync(receipt));
  const wrong = structuredClone(valid); wrong.entries[0][1] = "0".repeat(64);
  for (const content of ["{incomplete", JSON.stringify(wrong), JSON.stringify({ ...valid, version: 0 })]) {
    fs.writeFileSync(receipt, content);
    const retry = { ...f.virtual }; configureFileIntegrityCache(retry, receipt);
    const reads = f.reads();
    assert.equal(fileSha256(retry, fd, 0), digest("original observation"));
    assert.ok(f.reads() > reads);
  }
});

test("receipt symlinks cannot supply checksums and are replaced without modifying their target", t => {
  const f = fixture(t), original = path.join(f.root, "original.json"), receipt = path.join(f.root, "link.json");
  configureFileIntegrityCache(f.virtual, original);
  fileSha256(f.virtual, f.open(), 0); flushFileIntegrityCache(f.virtual);
  const before = fs.readFileSync(original);
  fs.symlinkSync(original, receipt);
  const retry = { ...f.virtual }; configureFileIntegrityCache(retry, receipt);
  const reads = f.reads();
  assert.equal(fileSha256(retry, f.open(), 0), digest("original observation"));
  assert.ok(f.reads() > reads);
  flushFileIntegrityCache(retry);
  assert.equal(fs.lstatSync(receipt).isSymbolicLink(), false);
  assert.deepEqual(fs.readFileSync(original), before);
});

test("an unavailable checkpoint destination cannot stop a valid reduction", t => {
  const f = fixture(t), receipt = path.join(f.root, "missing", "verified.json");
  configureFileIntegrityCache(f.virtual, receipt);
  assert.equal(fileSha256(f.virtual, f.open(), 0), digest("original observation"));
  assert.doesNotThrow(() => flushFileIntegrityCache(f.virtual));
  const reads = f.reads();
  assert.equal(fileSha256(f.virtual, f.open(), 0), digest("original observation"));
  assert.equal(f.reads(), reads);
});
