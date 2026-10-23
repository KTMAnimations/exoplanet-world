import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileSha256 } from "../services/worker/app/file_integrity.mjs";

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
