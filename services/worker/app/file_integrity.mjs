import { createHash } from "node:crypto";
import { fstatSync, readSync } from "node:fs";

// Keep only verified digests for this interpreter. Large nights exceed the OS
// page cache, so hashing them again during staging otherwise rereads every
// original from disk. Native nanosecond metadata invalidates changed files;
// nothing is persisted or shared with another interpreter or browser.
const verified = new WeakMap();
const identityFields = ["dev", "ino", "size", "mtimeNs", "ctimeNs"];
const maxEntries = 4096;

// NODEFS.nfd is the open descriptor in the pinned Pyodide 0.26.4 runtime.
// Hash that descriptor, not a reopened pathname that could have been replaced.
export function fileSha256(fs, descriptor, offset) {
  const stream = fs.getStream(descriptor);
  if (!stream || stream.node?.mount?.type !== fs.filesystems.NODEFS || !Number.isInteger(stream.nfd)) return null;
  const before = fstatSync(stream.nfd, { bigint: true });
  if (!before.isFile() || !Number.isSafeInteger(offset) || offset < 0) throw Error("Invalid checksum input");
  let cache = verified.get(fs);
  if (!cache) { cache = new Map(); verified.set(fs, cache); }
  const key = [...identityFields.map(field => before[field]), offset].join(":");
  let checksum = cache.get(key);
  if (checksum === undefined) {
    const digest = createHash("sha256"), buffer = Buffer.allocUnsafe(1024 * 1024);
    let position = offset, length;
    while ((length = readSync(stream.nfd, buffer, 0, buffer.length, position)) > 0) {
      digest.update(buffer.subarray(0, length)); position += length;
    }
    checksum = digest.digest("hex");
  }
  const after = fstatSync(stream.nfd, { bigint: true });
  if (identityFields.some(field => before[field] !== after[field])) {
    cache.delete(key);
    throw Error("The observation file changed during its integrity check. Restore the original input and retry.");
  }
  cache.delete(key);
  cache.set(key, checksum);
  if (cache.size > maxEntries) cache.delete(cache.keys().next().value);
  return checksum;
}
