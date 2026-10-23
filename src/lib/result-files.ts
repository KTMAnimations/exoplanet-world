import { open, realpath, stat } from "node:fs/promises";
import { resolve, sep } from "node:path";
import { promisify } from "node:util";
import { inflateRaw } from "node:zlib";

const inflate = promisify(inflateRaw);
type ResultSource = { size: number; read: (signal?: AbortSignal) => Promise<Buffer> };
const missing = (error: unknown) => (error as NodeJS.ErrnoException).code === "ENOENT";

async function readAt(file: Awaited<ReturnType<typeof open>>, length: number, offset: number) {
  const data = Buffer.alloc(length);
  let read = 0;
  while (read < length) {
    const next = await file.read(data, read, length - read, offset + read);
    if (!next.bytesRead) throw new Error("Incomplete results archive.");
    read += next.bytesRead;
  }
  return data;
}

/** Resolve one original result, reading only its ZIP member when compacted. */
export async function resultFileSource(directory: string, relative: string, maxBytes = 32 * 1024 * 1024): Promise<ResultSource | null> {
  if (relative.includes("\\") || relative.includes("\0") || relative.split("/").some(p => !p || p === "." || p === "..")) return null;
  const root = await realpath(/* turbopackIgnore: true */ directory);
  const candidate = resolve(root, relative);
  if (!candidate.startsWith(`${root}${sep}`)) return null;
  try {
    const absolute = await realpath(/* turbopackIgnore: true */ candidate);
    if (!absolute.startsWith(`${root}${sep}`)) return null;
    const info = await stat(/* turbopackIgnore: true */ absolute);
    if (!info.isFile() || info.size > maxBytes) return null;
    return { size: info.size, read: async (signal?: AbortSignal): Promise<Buffer> => {
      try {
        const file = await open(/* turbopackIgnore: true */ absolute, "r");
        try {
          const data = await file.readFile({ signal });
          if (data.length > maxBytes) throw new Error("Result file is too large.");
          return data;
        } finally { await file.close(); }
      } catch (error) {
        if (!missing(error)) throw error;
        // Compaction may atomically publish the ZIP between resolving and reading.
        const archived = await archivedSource(root, relative, maxBytes);
        if (!archived) throw error;
        return archived.read(signal);
      }
    } };
  } catch (error) {
    if (!missing(error)) throw error;
    return archivedSource(root, relative, maxBytes);
  }
}

async function archivedSource(root: string, relative: string, maxBytes: number): Promise<ResultSource | null> {
  if (!relative.startsWith("output/")) return null;
  const archive = resolve(root, "results.zip");
  let file;
  try {
    const absolute = await realpath(/* turbopackIgnore: true */ archive);
    if (absolute !== archive) throw new Error("Invalid results archive path.");
    file = await open(/* turbopackIgnore: true */ absolute, "r");
  } catch (error) { if (missing(error)) return null; throw error; }
  try {
    const info = await file.stat();
    if (!info.isFile() || info.size < 22 || info.size > 1024 ** 3) throw new Error("Invalid results archive size.");
    const tail = await readAt(file, Math.min(info.size, 65557), Math.max(0, info.size - 65557));
    let end = tail.length - 22;
    while (end >= 0 && tail.readUInt32LE(end) !== 0x06054b50) end--;
    if (end < 0 || tail.readUInt16LE(end + 4) || tail.readUInt16LE(end + 6)
      || tail.readUInt16LE(end + 8) !== tail.readUInt16LE(end + 10) || end + 22 + tail.readUInt16LE(end + 20) !== tail.length) throw new Error("Invalid results ZIP.");
    const count = tail.readUInt16LE(end + 10), size = tail.readUInt32LE(end + 12), offset = tail.readUInt32LE(end + 16);
    if (count > 10000 || size > 16 * 1024 ** 2 || offset + size !== info.size - tail.length + end) throw new Error("Invalid results directory.");
    const central = await readAt(file, size, offset), names = new Set<string>();
    let position = 0, selected: { size: number; compressed: number; method: number; offset: number; crc: number } | undefined;
    for (let index = 0; index < count; index++) {
      if (position + 46 > central.length || central.readUInt32LE(position) !== 0x02014b50) throw new Error("Invalid results entry.");
      const length = central.readUInt16LE(position + 28), next = position + 46 + length + central.readUInt16LE(position + 30) + central.readUInt16LE(position + 32);
      if (next > central.length) throw new Error("Invalid results entry bounds.");
      const name = central.subarray(position + 46, position + 46 + length).toString("utf8");
      if (!name.startsWith("output/") || name.includes("\\") || name.includes("\0") || name.split("/").some(p => !p || p === "." || p === "..") || names.has(name)) throw new Error("Invalid results filename.");
      names.add(name);
      if (name === relative) {
        const method = central.readUInt16LE(position + 10);
        if (central.readUInt16LE(position + 8) & 1 || ![0, 8].includes(method)) throw new Error("Unsupported results compression.");
        selected = { method, size: central.readUInt32LE(position + 24), compressed: central.readUInt32LE(position + 20), offset: central.readUInt32LE(position + 42), crc: central.readUInt32LE(position + 16) };
      }
      position = next;
    }
    if (position !== central.length) throw new Error("Invalid results directory length.");
    if (!selected) return null;
    if (selected.size > maxBytes || selected.compressed > maxBytes + 65536 || selected.offset + 30 > offset) throw new Error("Result file is too large.");
    const selectedEntry = selected;
    return { size: selected.size, read: async (signal?: AbortSignal) => {
      signal?.throwIfAborted();
      // Reopen by name and resolve again if a refit/restoration changed generations.
      const current = await open(/* turbopackIgnore: true */ archive, "r").catch(async error => {
        if (!missing(error)) throw error;
        return null;
      });
      if (!current) {
        const loose = await resultFileSource(root, relative, maxBytes);
        if (!loose) throw new Error("Result file is unavailable.");
        return loose.read(signal);
      }
      try {
        const now = await current.stat();
        if (now.ino !== info.ino || now.size !== info.size || now.mtimeMs !== info.mtimeMs) {
          const fresh = await resultFileSource(root, relative, maxBytes);
          if (!fresh) throw new Error("Result file changed.");
          return fresh.read(signal);
        }
        const header = await readAt(current, 30, selectedEntry.offset);
        if (header.readUInt32LE(0) !== 0x04034b50 || header.readUInt16LE(8) !== selectedEntry.method) throw new Error("Invalid result header.");
        const start = selectedEntry.offset + 30 + header.readUInt16LE(26) + header.readUInt16LE(28);
        if (start + selectedEntry.compressed > offset) throw new Error("Invalid result data bounds.");
        const compressed = await readAt(current, selectedEntry.compressed, start);
        const data = selectedEntry.method === 8 ? await inflate(compressed, { maxOutputLength: Math.max(1, selectedEntry.size) }) : compressed;
        signal?.throwIfAborted();
        if (data.length !== selectedEntry.size || crc32(data) !== selectedEntry.crc) throw new Error("Result checksum failed.");
        return data;
      } finally { await current.close(); }
    } };
  } finally { await file.close(); }
}

const crcTable = Uint32Array.from({ length: 256 }, (_, value) => {
  for (let bit = 0; bit < 8; bit++) value = value & 1 ? 0xedb88320 ^ (value >>> 1) : value >>> 1;
  return value >>> 0;
});
function crc32(data: Buffer) {
  let value = 0xffffffff;
  for (const byte of data) value = crcTable[(value ^ byte) & 255] ^ (value >>> 8);
  return (value ^ 0xffffffff) >>> 0;
}
