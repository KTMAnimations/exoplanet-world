import { inflateRawSync } from "node:zlib";

const LIMIT = 32 * 1024 * 1024;
const CACHE_MS = 30_000;
const recordCache = new Map<string, { expires: number; exists: boolean }>();
const bundleCache = new Map<string, { expires: number; entries: Map<string, Buffer> }>();

export function archiveUrl(id: string) {
  if (!/^[1-9]\d{0,9}$/.test(id)) throw new Error("Invalid AAVSO record.");
  return `https://apps.aavso.org/exosite/d/${id}/`;
}

export async function recordExists(id: string) {
  const cached = recordCache.get(id);
  if (cached && cached.expires > Date.now()) return cached.exists;
  const response = await fetch(archiveUrl(id), {
    method: "HEAD", redirect: "manual", cache: "no-store", signal: AbortSignal.timeout(8_000),
  });
  const exists = response.status === 200 && /zip|octet-stream/i.test(response.headers.get("content-type") ?? "");
  let missing = response.status === 404 || response.status === 410;
  const location = response.headers.get("location");
  if ([301, 302, 303, 307, 308].includes(response.status) && location) {
    const destination = new URL(location, archiveUrl(id));
    // Deleted Exosite downloads redirect to the public search page. Login,
    // challenge pages and other redirects cannot confirm a deletion.
    missing = destination.origin === "https://apps.aavso.org" && destination.pathname.replace(/\/$/, "") === "/exosite" && !destination.search && !destination.hash;
  }
  if (!exists && !missing) throw new Error("AAVSO archive could not be verified.");
  recordCache.set(id, { expires: Date.now() + CACHE_MS, exists });
  return exists;
}

// Read original public attachments in memory; no generated replacement plots or disk copies.
export async function archivedOutputs(id: string) {
  if (!await recordExists(id)) return null;
  const cached = bundleCache.get(id);
  if (cached && cached.expires > Date.now()) return cached.entries;
  const response = await fetch(archiveUrl(id), {
    redirect: "manual", cache: "no-store", signal: AbortSignal.timeout(10_000),
  });
  if (response.status !== 200) throw new Error("Could not read the AAVSO source archive.");
  if (Number(response.headers.get("content-length")) > LIMIT) throw new Error("Archive too large.");
  const reader = response.body?.getReader();
  if (!reader) throw new Error("Empty archive.");
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.length;
    if (total > LIMIT) { await reader.cancel(); throw new Error("Archive too large."); }
    chunks.push(value);
  }
  const entries = readArchive(Buffer.concat(chunks));
  bundleCache.set(id, { expires: Date.now() + CACHE_MS, entries });
  return entries;
}

export function readArchive(buffer: Buffer): Map<string, Buffer> {
  let end = buffer.length - 22;
  const earliest = Math.max(0, end - 65_535);
  while (end >= earliest && buffer.readUInt32LE(end) !== 0x06054b50) end--;
  if (end < earliest || buffer.readUInt16LE(end + 4) || buffer.readUInt16LE(end + 6)
    || buffer.readUInt16LE(end + 8) !== buffer.readUInt16LE(end + 10)
    || end + 22 + buffer.readUInt16LE(end + 20) !== buffer.length) throw new Error("Invalid ZIP archive.");
  const count = buffer.readUInt16LE(end + 10);
  const directorySize = buffer.readUInt32LE(end + 12);
  let position = buffer.readUInt32LE(end + 16);
  if (count > 1000 || position + directorySize !== end) throw new Error("Unsupported ZIP archive.");
  const entries = new Map<string, Buffer>();
  let expanded = 0;
  for (let index = 0; index < count; index++) {
    if (position + 46 > end || buffer.readUInt32LE(position) !== 0x02014b50) throw new Error("Invalid ZIP entry.");
    const flags = buffer.readUInt16LE(position + 8);
    const method = buffer.readUInt16LE(position + 10);
    const compressed = buffer.readUInt32LE(position + 20);
    const size = buffer.readUInt32LE(position + 24);
    const length = buffer.readUInt16LE(position + 28);
    const extra = buffer.readUInt16LE(position + 30);
    const comment = buffer.readUInt16LE(position + 32);
    const offset = buffer.readUInt32LE(position + 42);
    const next = position + 46 + length + extra + comment;
    if (next > end || flags & 1 || ![0, 8].includes(method) || offset + 30 > end) throw new Error("Unsupported ZIP entry.");
    // AAVSO's historic exports mix Windows and POSIX separators.
    const name = buffer.subarray(position + 46, position + 46 + length).toString("utf8").replace(/\\/g, "/");
    position = next;
    if (name.endsWith("/")) continue;
    if (name.includes("\\") || name.startsWith("/") || name.includes("\0")
      || name.split("/").some((part) => !part || part === "." || part === "..") || entries.has(name)) throw new Error("Unsafe ZIP entry.");
    expanded += size;
    if (expanded > LIMIT || buffer.readUInt32LE(offset) !== 0x04034b50) throw new Error("Invalid ZIP content.");
    const start = offset + 30 + buffer.readUInt16LE(offset + 26) + buffer.readUInt16LE(offset + 28);
    if (start + compressed > buffer.readUInt32LE(end + 16)) throw new Error("Invalid ZIP bounds.");
    const data = buffer.subarray(start, start + compressed);
    const decoded = method === 8 ? inflateRawSync(data, { maxOutputLength: Math.max(size, 1) }) : data;
    if (decoded.length !== size) throw new Error("Invalid ZIP size.");
    entries.set(name, decoded);
  }
  if (position !== end) throw new Error("Invalid ZIP directory.");
  return entries;
}
