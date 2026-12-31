import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash, randomBytes } from 'node:crypto';
import sqlite3InitModule from '@sqlite.org/sqlite-wasm';
import { DiskStore, DISK_BLOCK_BYTES } from '../services/browser_runner/disk-store.mjs';

const sqlite = await sqlite3InitModule();
let sequence = 0;
const hash = value => createHash('sha256').update(value).digest('hex');
function fixture() {
  //node vfs is private so opfs elsewhere
  const path = `/disk-store-${++sequence}.sqlite`;
  const store = new DiskStore(new sqlite.oo1.DB(path, 'c'));
  const entry = store.create(1, 'science.fits', 0o100666);
  return { path, store, id: entry.id };
}

test('new stores use large pages while existing stores keep their layout', () => {
  const { store } = fixture();
  try {
    assert.equal(store.db.selectValue('PRAGMA page_size'), 32768);
  } finally { store.close(); }
  const path = `/legacy-store-${++sequence}.sqlite`;
  const db = new sqlite.oo1.DB(path, 'c');
  db.exec('PRAGMA page_size=4096; PRAGMA user_version=1');
  const existing = new DiskStore(db);
  const id = existing.create(1, 'saved.fits', 0o100666).id;
  const source = randomBytes(2 * DISK_BLOCK_BYTES + 101);
  existing.write(id, source, 0, source.length, 0);
  existing.checkpoint();
  existing.close();
  const reopened = new DiskStore(new sqlite.oo1.DB(path, 'w'));
  try {
    assert.equal(reopened.db.selectValue('PRAGMA page_size'), 4096);
    const result = new Uint8Array(source.length);
    reopened.read(id, result, 0, result.length, 0);
    assert.equal(hash(result), hash(source));
  } finally { reopened.close(); }
});

test('reopening a verified ZIP reuses only its committed and unchanged inspection', () => {
  const {store, path} = fixture();
  const dataset = store.create(1, 'dataset', 0o40777).id;
  const frame = store.create(dataset, 'frame.fits', 0o100666).id;
  store.write(frame, Uint8Array.of(1), 0, 1, 0);
  store.rememberInspection('runtime:source');
  assert.equal(store.hasInspection('runtime:source'), false, 'a missing review cannot be reused');
  const review = store.create(1, 'observation-review.json', 0o100666).id;
  store.rememberInspection('runtime:source');
  store.checkpoint(); store.close();
  const reopened = new DiskStore(new sqlite.oo1.DB(path, 'c'));
  try {
    const valid = () => reopened.hasInspection('runtime:source');
    assert.equal(valid(), true);
    assert.equal(reopened.hasInspection('different:source'), false);
    assert.equal(reopened.hasInspection('runtime:other'), false);
    reopened.create(1, 'frame-exclusions.json', 0o100666);
    assert.equal(valid(), true, 'saved choices are independent of the extracted inputs');
    reopened.checkpoint();
    for (const change of [
      () => reopened.write(frame, Uint8Array.of(2), 0, 1, 0),
      () => reopened.create(dataset, 'another.fits', 0o100666),
      () => reopened.rename(frame, 1, 'moved.fits'),
      () => { reopened.remove(frame); reopened.remove(dataset); },
      () => reopened.remove(review),
    ]) {
      change();
      assert.equal(valid(), false);
      reopened.rollback();
      assert.equal(valid(), true, 'an interrupted change rolls back the receipt with the files');
    }
  } finally { reopened.close(); }
});

test('arbitrary binary writes and reads retain every original byte across block boundaries', () => {
  const { store, id } = fixture();
  try {
    const original = randomBytes(DISK_BLOCK_BYTES * 3 + 719);
    for (let offset = 0; offset < original.length; offset += 9719) {
      store.write(id, original, offset, Math.min(9719, original.length - offset), offset);
    }
    const actual = new Uint8Array(original.length);
    for (let offset = 0; offset < actual.length; offset += 7919) {
      assert.equal(store.read(id, actual, offset, Math.min(7919, actual.length - offset), offset), Math.min(7919, actual.length - offset));
    }
    assert.equal(hash(actual), hash(original));
    assert.equal(store.read(id, new Uint8Array(10), 0, 10, original.length), 0);
  } finally { store.close(); }
});

test('positions beyond 4 GiB and sequence sizes above 15 GiB use bounded sparse blocks', () => {
  const { store, id } = fixture();
  try {
    const position = 15 * 1024 ** 3 + 37;
    const original = randomBytes(512);
    store.write(id, original, 0, original.length, position);
    assert.equal(store.entry(id).size, position + original.length);
    const actual = new Uint8Array(1024);
    assert.equal(store.read(id, actual, 0, 1024, position - 512), 1024);
    assert.deepEqual(actual.subarray(0, 512), new Uint8Array(512));
    assert.equal(hash(actual.subarray(512)), hash(original));
    assert.equal(store.db.selectValue('SELECT count(*) FROM blocks'), 1);
    assert.ok(store.db.selectValue('PRAGMA page_count') * store.db.selectValue('PRAGMA page_size') < 1024 ** 2);
  } finally { store.close(); }
});

test('ordered reads preserve unaligned ranges, sparse gaps and destination boundaries', () => {
  const { store, id } = fixture();
  const block = DISK_BLOCK_BYTES;
  const expected = new Uint8Array(14 * block + 38);
  try {
    for (const [offset, length] of [[13, 3 * block], [7 * block + 5, 201], [10 * block - 5, 2 * block + 9]]) {
      const input = randomBytes(length);
      store.write(id, input, 0, length, offset);
      expected.set(input, offset);
    }
    store.truncate(id, expected.length);
    for (const [offset, length] of [[4, expected.length], [3 * block + 31, 2 * block],
      [6 * block, 5 * block + 3], [11 * block + 128, 4 * block], [expected.length, 2]]) {
      const actual = new Uint8Array(length + 18).fill(199);
      const reference = actual.slice();
      const bytes = expected.subarray(offset, offset + length);
      reference.set(bytes, 9);
      assert.equal(store.read(id, actual, 9, length, offset), bytes.length);
      assert.equal(hash(actual), hash(reference));
    }
  } finally { store.close(); }
});

test('interrupted block reads reset the cursor and allow rollback', () => {
  const { store, id } = fixture();
  const original = randomBytes(3 * DISK_BLOCK_BYTES);
  const actual = new Uint8Array(original.length);
  try {
    store.write(id, original, 0, original.length, 0);
    store.checkpoint();
    store.db.exec('PRAGMA ignore_check_constraints=ON');
    store.begin();
    store.db.exec({sql:'UPDATE blocks SET bytes=zeroblob(9) WHERE file=? AND number=1', bind:[id]});
    assert.throws(() => store.read(id, actual, 0, actual.length, 0), /corrupt/);
    store.rollback();
    store.read(id, actual, 0, actual.length, 0);
    assert.equal(hash(actual), hash(original));
  } finally { store.close(); }
});

test('truncation discards old tail bytes and sparse extension reads as zeros', () => {
  const { store, id } = fixture();
  try {
    const original = randomBytes(DISK_BLOCK_BYTES * 2);
    store.write(id, original, 0, original.length, 0);
    store.truncate(id, 17);
    store.truncate(id, original.length);
    const actual = new Uint8Array(original.length);
    assert.equal(store.read(id, actual, 0, actual.length, 0), actual.length);
    assert.equal(hash(actual.subarray(0, 17)), hash(original.subarray(0, 17)));
    assert.deepEqual(actual.subarray(17), new Uint8Array(original.length - 17));
    store.truncate(id, 0);
    assert.equal(store.db.selectValue('SELECT count(*) FROM blocks'), 0);
  } finally { store.close(); }
});

test('frame updates roll back together and keep previous in-flight work', () => {
  const { store, id } = fixture();
  const original = randomBytes(DISK_BLOCK_BYTES + 91);
  const changed = Uint8Array.of(7, 8, 9);
  const snapshot = () => {
    const bytes = new Uint8Array(store.entry(id).size);
    store.read(id, bytes, 0, bytes.length, 0);
    return hash(bytes);
  };
  try {
    store.write(id, original, 0, original.length, 0);
    store.checkpoint();
    store.update(id, { timestamp: 12345 });
    const append = () => {
      store.write(id, changed, 0, changed.length, 0);
      store.write(id, changed, 0, changed.length, original.length);
    };
    assert.throws(() => store.atomicFrameUpdate(() => { append(); throw Error('interrupted'); }), /interrupted/);
    assert.equal(snapshot(), hash(original));
    assert.equal(store.entry(id).timestamp, 12345);
    assert.throws(() => store.atomicFrameUpdate(append), /checkpoint/);
    assert.equal(snapshot(), hash(original));
    store.atomicFrameUpdate(() => { append(); return true; });
    assert.notEqual(snapshot(), hash(original));
    store.rollback();
    assert.equal(snapshot(), hash(original));
  } finally { store.close(); }
});

test('full disk during a frame update preserves the previous durable bytes', () => {
  const { store, id, path } = fixture();
  const original = randomBytes(DISK_BLOCK_BYTES);
  try {
    store.write(id, original, 0, original.length, 0);
    store.checkpoint();
    const limit = store.db.selectValue('PRAGMA page_count');
    store.db.exec('PRAGMA max_page_count=' + limit);
    assert.throws(() => store.atomicFrameUpdate(() => {
      store.write(id, Uint8Array.of(1, 2), 0, 2, 0);
      store.write(id, original, 0, original.length, original.length);
      return true;
    }), /full/i);
    assert.equal(store.failed, true);
  } finally { store.close(); }
  const reopened = new DiskStore(new sqlite.oo1.DB(path, 'w'));
  try {
    const restored = new Uint8Array(original.length);
    assert.equal(reopened.entry(id).size, original.length);
    reopened.read(id, restored, 0, restored.length, 0);
    assert.equal(hash(restored), hash(original));
  } finally { reopened.close(); }
});

test('committed data survives reopening and interrupted changes roll back atomically', () => {
  const { store, id, path } = fixture();
  const original = randomBytes(DISK_BLOCK_BYTES + 93);
  store.write(id, original, 0, original.length, 0);
  store.checkpoint();
  store.write(id, new Uint8Array([1, 2, 3]), 0, 3, 0);
  store.rename(id, 1, 'uncommitted.fits');
  store.close();
  const restored = new DiskStore(new sqlite.oo1.DB(path, 'w'));
  try {
    assert.equal(restored.entry(id).name, 'science.fits');
    const actual = new Uint8Array(original.length);
    restored.read(id, actual, 0, actual.length, 0);
    assert.equal(hash(actual), hash(original));
  } finally { restored.close(); }
});

test('invalid offsets, lengths, names and schema versions fail without returning substitute data', () => {
  const { store, id } = fixture();
  try {
    for (const position of [-1, 1.5, NaN, Infinity, Number.MAX_SAFE_INTEGER + 1]) {
      assert.throws(() => store.write(id, new Uint8Array(1), 0, 1, position), RangeError);
      assert.throws(() => store.read(id, new Uint8Array(1), 0, 1, position), RangeError);
      assert.throws(() => store.truncate(id, position), RangeError);
    }
    assert.throws(() => store.write(id, new Uint8Array(1), 0, 2, 0), RangeError);
    for (const name of ['', '.', '..', 'x/y', 'x\0y']) assert.throws(() => store.create(1, name, 0o100666));
    assert.equal(store.entry(id).size, 0);
  } finally { store.close(); }
  const db = new sqlite.oo1.DB(':memory:');
  try {
    db.exec('PRAGMA user_version=999');
    assert.throws(() => new DiskStore(db), /compatible application version/);
  } finally { db.close(); }
});
