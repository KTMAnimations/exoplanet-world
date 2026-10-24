// Reuse compiled code, never interpreter state. A .pyc source-hash header alone
// cannot authenticate its body: every byte must match the release-built index.
import { createHash, randomUUID } from "node:crypto";
import { open, mkdir, lstat, readdir, rename, rm, utimes } from "node:fs/promises";
import path from "node:path";

const SHA = /^[a-f0-9]{64}$/;
const PREFIX = "/bytecode";
const MAX_INDEX = 2 * 1024 ** 2;
const MAX_FILE = 8 * 1024 ** 2;
const MAX_TOTAL = 64 * 1024 ** 2;
const digest = bytes => createHash("sha256").update(bytes).digest("hex");

export function bytecodeRuntimeFingerprint(manifest) {
  return digest(JSON.stringify({ pyodide: manifest.pyodide, packages: manifest.packages,
    files: Object.entries(manifest.runtimeFiles).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0) }));
}

export function validateBytecodeIndex(index, manifest, interpreter) {
  if (index.version !== 1 || index.pythonSha256 !== manifest.pythonSha256
      || index.runtimeFingerprint !== bytecodeRuntimeFingerprint(manifest)
      || JSON.stringify(index.interpreter) !== JSON.stringify(interpreter)
      || interpreter.implementation !== "cpython" || interpreter.optimize !== 0
      || !/^cpython-\d+$/.test(interpreter.tag) || !/^[a-f0-9]{8}$/.test(interpreter.magic)
      || !Array.isArray(index.files) || index.files.length > 4096) throw Error("Incompatible bytecode index");
  const seen = new Set();
  let total = 0;
  const library = `/lib/python${interpreter.version[0]}.${interpreter.version[1]}/site-packages/`;
  for (const record of index.files) {
    const source = record.source;
    if (typeof source !== "string" || !/^\/[A-Za-z0-9_./-]+\.py$/.test(source)
        || source.slice(1).split("/").some(part => !part || part === "." || part === "..")
        || !(source.startsWith("/science/") || source.startsWith(library)) || seen.has(source)
        || !SHA.test(record.sha256) || !SHA.test(record.sourceSha256)
        || !Number.isSafeInteger(record.bytes) || record.bytes < 16 || record.bytes > MAX_FILE
        || !Number.isSafeInteger(record.sourceBytes) || record.sourceBytes < 0 || record.sourceBytes > MAX_FILE
        || typeof record.photometry !== "boolean" || !/^[a-f0-9]{32}$/.test(record.header)
        || !record.header.startsWith(interpreter.magic + "03000000")) throw Error("Invalid bytecode receipt");
    seen.add(source);
    total += record.bytes;
  }
  if (total > MAX_TOTAL) throw Error("Bytecode index exceeds its storage limit");
  return index.files;
}

async function readBounded(filename, limit, expected) {
  const file = await open(filename, "r");
  try {
    const stat = await file.stat();
    if (!stat.isFile() || stat.size > limit || (expected !== undefined && stat.size !== expected)) throw Error("Invalid cache file size");
    // Bound the read even if another process changes the file after stat().
    const bytes = Buffer.alloc(stat.size + 1);
    let offset = 0;
    while (offset < bytes.length) {
      const { bytesRead } = await file.read(bytes, offset, bytes.length - offset, offset);
      if (!bytesRead) break;
      offset += bytesRead;
    }
    if (offset !== stat.size) throw Error("Cache file changed during read");
    return bytes.subarray(0, offset);
  } finally { await file.close(); }
}

async function privateDirectory(directory) {
  await mkdir(directory, { recursive: true, mode: 0o700 });
  if (!(await lstat(directory)).isDirectory()) throw Error("Cache directory is not a directory");
}

async function previousGenerations(base, current) {
  const previous = [];
  for (const name of await readdir(base)) {
    if (!SHA.test(name) || name === current) continue;
    const stat = await lstat(path.join(base, name));
    if (stat.isDirectory()) previous.push({ name, time: stat.mtimeMs });
  }
  previous.sort((a, b) => b.time - a.time || a.name.localeCompare(b.name));
  return previous;
}

async function retainTwoGenerations(base, current) {
  const previous = await previousGenerations(base, current);
  // These are disposable compiled-code directories only. An older interpreter
  // already owns its verified MEMFS copy; a concurrent miss uses source.
  for (const { name } of previous.slice(1)) await rm(path.join(base, name), { recursive: true, force: true });
}

export async function prepareBytecodeCache(python, runtime, cache, manifest, { photometryOnly = false } = {}) {
  const statistics = { enabled: false, eligible: 0, restored: 0, reused: 0, rejected: 0, stored: 0, mismatched: 0, writeFailures: 0 };
  const unavailable = { statistics, save: async () => {} };
  if (!SHA.test(manifest.bytecodeSha256 ?? "")) return unavailable;
  try {
    const bytes = await readBounded(path.join(runtime, "bytecode-index.json"), MAX_INDEX);
    if (digest(bytes) !== manifest.bytecodeSha256) return unavailable;
    const index = JSON.parse(bytes);
    const interpreter = JSON.parse(python.runPython(`
import importlib.util, json, sys
json.dumps(dict(implementation=sys.implementation.name, version=list(sys.version_info[:3]),
                tag=sys.implementation.cache_tag, magic=importlib.util.MAGIC_NUMBER.hex(), optimize=sys.flags.optimize))
`));
    const records = validateBytecodeIndex(index, manifest, interpreter).filter(record => !photometryOnly || record.photometry);
    const base = path.join(cache, "bytecode-v1"), root = path.join(base, manifest.bytecodeSha256);
    await privateDirectory(base);
    await privateDirectory(root);
    // Only one previous generation is consulted. Every body still needs the
    // current index, interpreter and source checks; no old receipt is trusted.
    const previous = (await previousGenerations(base, manifest.bytecodeSha256))[0];
    const previousRoot = previous ? path.join(base, previous.name) : null;
    const pending = [];
    for (const record of records) {
      // Keep the original source for source guards, inspect and tracebacks.
      // A stale or changed source must never select a different cached body.
      try {
        if (python.FS.stat(record.source).size !== record.sourceBytes
            || digest(python.FS.readFile(record.source)) !== record.sourceSha256) continue;
      } catch { continue; }
      statistics.eligible++;
      const target = `${PREFIX}${record.source.slice(0, -3)}.${interpreter.tag}.pyc`;
      python.FS.mkdirTree(path.posix.dirname(target));
      const file = path.join(root, record.sha256 + ".pyc");
      let compiled;
      try { compiled = await readBounded(file, MAX_FILE, record.bytes); }
      catch (error) { if (error.code !== "ENOENT") statistics.rejected++; }
      if (compiled && digest(compiled) !== record.sha256) {
        statistics.rejected++;
        compiled = undefined;
      }
      let reused = false;
      if (!compiled && previousRoot) {
        try {
          const prior = await readBounded(path.join(previousRoot, record.sha256 + ".pyc"), MAX_FILE, record.bytes);
          if (digest(prior) === record.sha256) { compiled = prior; reused = true; }
          else statistics.rejected++;
        } catch (error) { if (error.code !== "ENOENT") statistics.rejected++; }
      }
      if (compiled) {
        python.FS.writeFile(target, compiled);
        statistics.restored++;
        if (reused) statistics.reused++;
      }
      // Save verified previous-generation code into the current generation at
      // the usual checkpoint, along with any code compiled from source.
      if (!compiled || reused) pending.push({ record, target, file });
    }
    // Switch only after validation/staging succeeds. If setup fails, the
    // original import path ignores any partial staging in this fresh MEMFS.
    python.runPython(`sys.pycache_prefix = '${PREFIX}'; sys.dont_write_bytecode = False`);
    statistics.enabled = true;
    await utimes(root, new Date(), new Date()).catch(() => {});
    await retainTwoGenerations(base, manifest.bytecodeSha256).catch(() => {});
    let saved = false;
    return { statistics, save: async () => {
      if (saved) return;
      saved = true;
      for (const { record, target, file } of pending) {
        let temporary;
        try {
          if (python.FS.stat(target).size !== record.bytes) continue;
          const compiled = Buffer.from(python.FS.readFile(target));
          // Normal imports write timestamp headers. Normalize only the header,
          // then authenticate the complete generated code against the build.
          Buffer.from(record.header, "hex").copy(compiled, 0);
          if (digest(compiled) !== record.sha256) { statistics.mismatched++; continue; }
          temporary = file + "." + randomUUID() + ".partial";
          const handle = await open(temporary, "wx", 0o600);
          try { await handle.writeFile(compiled); } finally { await handle.close(); }
          await rename(temporary, file);
          statistics.stored++;
        } catch { statistics.writeFailures++; }
        finally { if (temporary) await rm(temporary, { force: true }).catch(() => {}); }
      }
    } };
  } catch { return unavailable; }
}
