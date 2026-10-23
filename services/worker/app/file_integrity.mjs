import { createHash, randomUUID } from "node:crypto";
import { closeSync, constants, fstatSync, openSync, readFileSync, readSync, renameSync, unlinkSync, writeFileSync } from "node:fs";

// Large nights exceed the OS page cache. Reuse verified bytes only while the
// native identity and nanosecond change timestamps still match. The server can
// checkpoint these receipts outside the uploaded dataset for retries.
const verified = new WeakMap();
const checkpoints = new WeakMap();
const identityFields = ["dev", "ino", "size", "mtimeNs", "ctimeNs"];
// Complete supported nights can contain 10,000 originals plus derived inputs.
// A smaller LRU would evict each next-needed file on sequential second passes.
const maxEntries = 32768;
const digest = value => createHash("sha256").update(value).digest("hex");

/** The caller supplies a private, job-specific path outside uploaded data. */
export function configureFileIntegrityCache(fs, pathname) {
  const cache = verified.get(fs) ?? new Map();
  let fd;
  try {
    fd = openSync(pathname, constants.O_RDONLY | constants.O_NOFOLLOW);
    const stat = fstatSync(fd);
    if (!stat.isFile() || stat.size > 16 * 1024 ** 2) throw Error("Invalid checksum cache");
    const saved = JSON.parse(readFileSync(fd, "utf8"));
    if (saved.version !== 1 || !Array.isArray(saved.entries) || saved.entries.length > maxEntries
        || digest(JSON.stringify(saved.entries)) !== saved.checksum
        || saved.entries.some(entry => !Array.isArray(entry) || entry.length !== 2
          || typeof entry[0] !== "string" || entry[0].length > 200 || !/^-?\d+(?::-?\d+){5}$/.test(entry[0])
          || typeof entry[1] !== "string" || !/^[a-f0-9]{64}$/.test(entry[1]))) throw Error("Invalid checksum cache");
    for (const [key, checksum] of saved.entries) if (!cache.has(key)) cache.set(key, checksum);
    while (cache.size > maxEntries) cache.delete(cache.keys().next().value);
  } catch { /* A missing or invalid cache requires normal full-byte verification. */ }
  finally { if (fd !== undefined) closeSync(fd); }
  verified.set(fs, cache);
  checkpoints.set(fs, { pathname, pending: 0, writable: true });
}

export function flushFileIntegrityCache(fs) {
  const checkpoint = checkpoints.get(fs);
  if (!checkpoint?.pending || !checkpoint.writable) return;
  const temporary = `${checkpoint.pathname}.${process.pid}.${randomUUID()}.partial`;
  let fd;
  try {
    const entries = [...verified.get(fs)];
    fd = openSync(temporary, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL, 0o600);
    writeFileSync(fd, JSON.stringify({ version: 1, entries, checksum: digest(JSON.stringify(entries)) }));
    closeSync(fd); fd = undefined;
    renameSync(temporary, checkpoint.pathname);
    checkpoint.pending = 0;
  } catch {
    // Cache availability must never determine whether a scientific run works.
    checkpoint.writable = false;
    process.stderr.write("Checksum receipts could not be saved; a restart may recheck unchanged files.\n");
  } finally {
    if (fd !== undefined) closeSync(fd);
    try { unlinkSync(temporary); } catch { /* Atomically published, or never created. */ }
  }
}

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
  const fresh = checksum === undefined;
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
  const checkpoint = checkpoints.get(fs);
  if (fresh && checkpoint && ++checkpoint.pending >= 20) flushFileIntegrityCache(fs);
  return checksum;
}
