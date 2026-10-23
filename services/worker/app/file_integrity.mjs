import { createHash } from "node:crypto";
import { fstatSync, readSync } from "node:fs";

// NODEFS.nfd is the open descriptor in the pinned Pyodide 0.26.4 runtime.
// Hash that descriptor, not a reopened pathname that could have been replaced.
export function fileSha256(fs, descriptor, offset) {
  const stream = fs.getStream(descriptor);
  if (!stream || stream.node?.mount?.type !== fs.filesystems.NODEFS || !Number.isInteger(stream.nfd)) return null;
  const before = fstatSync(stream.nfd, { bigint: true });
  if (!before.isFile() || !Number.isSafeInteger(offset) || offset < 0) throw Error("Invalid checksum input");
  const digest = createHash("sha256"), buffer = Buffer.allocUnsafe(1024 * 1024);
  let position = offset, length;
  while ((length = readSync(stream.nfd, buffer, 0, buffer.length, position)) > 0) {
    digest.update(buffer.subarray(0, length)); position += length;
  }
  const after = fstatSync(stream.nfd, { bigint: true });
  if (["dev", "ino", "size", "mtimeNs", "ctimeNs"].some(key => before[key] !== after[key])) {
    throw Error("The observation file changed during its integrity check. Restore the original input and retry.");
  }
  return digest.digest("hex");
}
