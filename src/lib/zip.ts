import { promisify } from "node:util";
import { deflateRaw } from "node:zlib";

export const ZIP_LIMITS = { entries: 1000, fileBytes: 32 * 1024 * 1024, totalBytes: 256 * 1024 * 1024 };
export type ZipSource = { name: string; read: () => Promise<Buffer> };
const compress = promisify(deflateRaw);
const crcTable = Uint32Array.from({ length: 256 }, (_, value) => {
  for (let bit = 0; bit < 8; bit++) value = value & 1 ? 0xedb88320 ^ (value >>> 1) : value >>> 1;
  return value >>> 0;
});

function crc32(data: Buffer) {
  let value = 0xffffffff;
  for (const byte of data) value = crcTable[(value ^ byte) & 255] ^ (value >>> 8);
  return (value ^ 0xffffffff) >>> 0;
}

async function* chunks(files: readonly ZipSource[]) {
  const directory: Buffer[] = [];
  const now = new Date();
  const date = ((Math.max(1980, Math.min(2107, now.getUTCFullYear())) - 1980) << 9) | ((now.getUTCMonth() + 1) << 5) | now.getUTCDate();
  const time = (now.getUTCHours() << 11) | (now.getUTCMinutes() << 5) | Math.floor(now.getUTCSeconds() / 2);
  let offset = 0, total = 0;
  for (const file of files) {
    const raw = await file.read();
    total += raw.length;
    if (raw.length > ZIP_LIMITS.fileBytes || total > ZIP_LIMITS.totalBytes) throw new Error("ZIP download is too large.");
    // PNG/JPEG pixels are already compressed. Store their exact bytes directly.
    const compressed = /\.(?:png|jpe?g)$/i.test(file.name) ? raw : await compress(raw);
    const method = compressed.length < raw.length ? 8 : 0;
    const data = method === 8 ? compressed : raw, name = Buffer.from(file.name), checksum = crc32(raw);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50); local.writeUInt16LE(20, 4);
    local.writeUInt16LE(0x800, 6); local.writeUInt16LE(method, 8); local.writeUInt16LE(time, 10); local.writeUInt16LE(date, 12);
    local.writeUInt32LE(checksum, 14); local.writeUInt32LE(data.length, 18); local.writeUInt32LE(raw.length, 22);
    local.writeUInt16LE(name.length, 26);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50); central.writeUInt16LE(20, 4); central.writeUInt16LE(20, 6);
    central.writeUInt16LE(0x800, 8); central.writeUInt16LE(method, 10); central.writeUInt16LE(time, 12); central.writeUInt16LE(date, 14);
    central.writeUInt32LE(checksum, 16); central.writeUInt32LE(data.length, 20); central.writeUInt32LE(raw.length, 24);
    central.writeUInt16LE(name.length, 28); central.writeUInt32LE(offset, 42);
    directory.push(central, name);
    offset += local.length + name.length + data.length;
    yield local; yield name; yield data;
  }
  const central = Buffer.concat(directory), end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50); end.writeUInt16LE(files.length, 8); end.writeUInt16LE(files.length, 10);
  end.writeUInt32LE(central.length, 12); end.writeUInt32LE(offset, 16);
  yield central; yield end;
}

/** Read and compress one file at a time, with backpressure and no disk copy. */
export function zipStream(files: readonly ZipSource[]): ReadableStream<Uint8Array> {
  if (!files.length || files.length > ZIP_LIMITS.entries) throw new Error("Unsupported ZIP file count.");
  const names = new Set<string>();
  for (const { name } of files) {
    if (!name || /^[a-z]:/i.test(name) || name.includes("\\") || name.includes("\0") || Buffer.byteLength(name) > 4096
      || name.split("/").some(part => !part || part === "." || part === "..") || names.has(name)) throw new Error("Unsafe ZIP filename.");
    names.add(name);
  }
  const iterator = chunks(files);
  return new ReadableStream({
    async pull(controller) {
      try {
        const next = await iterator.next();
        if (next.done) controller.close();
        else controller.enqueue(new Uint8Array(next.value));
      } catch (error) { controller.error(error); }
    },
    async cancel() { await iterator.return(undefined); },
  });
}
