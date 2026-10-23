import { browserDiskAvailable } from "./browser-disk-storage.ts";

export const BROWSER_EXPANDED_LIMIT = 768 * 1024 ** 2;

export type BrowserArchiveCheck = "fits" | "too-large" | "server-only";

/** Read ZIP metadata without inflating frames or loading the whole upload. */
export async function browserArchiveSize(file: Blob & { name: string }): Promise<number | "server-only"> {
  if (!file.name.toLowerCase().endsWith(".zip")) return file.size;
  if (file.size < 22) return "server-only";
  const tailStart = Math.max(0, file.size - 22 - 65_535);
  const tail = new DataView(await file.slice(tailStart).arrayBuffer());
  let end = -1;
  for (let at = tail.byteLength - 22; at >= 0; at--) {
    if (tail.getUint32(at, true) === 0x06054b50 && at + 22 + tail.getUint16(at + 20, true) === tail.byteLength) {
      end = at;
      break;
    }
  }
  if (end < 0 || tail.getUint16(end + 4, true) || tail.getUint16(end + 6, true)
    || tail.getUint16(end + 8, true) !== tail.getUint16(end + 10, true)) return "server-only";
  let entries = tail.getUint16(end + 10, true);
  let size = tail.getUint32(end + 12, true);
  let offset = tail.getUint32(end + 16, true);
  const wide = (view: DataView, at: number): number => {
    const value = view.getBigUint64(at, true);
    if (value > BigInt(Number.MAX_SAFE_INTEGER)) throw new Error("ZIP offsets exceed supported exact file sizes");
    return Number(value);
  };
  if (entries === 0xffff || size === 0xffffffff || offset === 0xffffffff) {
    const locatorAt = tailStart + end - 20;
    if (locatorAt < 0) return "server-only";
    const locator = new DataView(await file.slice(locatorAt, locatorAt + 20).arrayBuffer());
    if (locator.byteLength !== 20 || locator.getUint32(0, true) !== 0x07064b50 || locator.getUint32(4, true) || locator.getUint32(16, true) !== 1) return "server-only";
    const recordAt = wide(locator, 8);
    if (recordAt + 56 > locatorAt) return "server-only";
    const record = new DataView(await file.slice(recordAt, recordAt + 56).arrayBuffer());
    if (record.byteLength !== 56 || record.getUint32(0, true) !== 0x06064b50 || wide(record, 4) < 44
      || recordAt + 12 + wide(record, 4) !== locatorAt || record.getUint32(16, true) || record.getUint32(20, true)
      || wide(record, 24) !== wide(record, 32)) return "server-only";
    entries = wide(record, 32); size = wide(record, 40); offset = wide(record, 48);
  }
  if (!entries || entries > 10_000 || size > 32 * 1024 ** 2 || offset + size > tailStart + end) return "server-only";
  const directory = new DataView(await file.slice(offset, offset + size).arrayBuffer());
  let position = 0;
  let expanded = 0;
  for (let index = 0; index < entries; index++) {
    if (position + 46 > directory.byteLength || directory.getUint32(position, true) !== 0x02014b50) return "server-only";
    let bytes = directory.getUint32(position + 24, true);
    const nameEnd = position + 46 + directory.getUint16(position + 28, true);
    const extraEnd = nameEnd + directory.getUint16(position + 30, true);
    if (extraEnd > directory.byteLength) return "server-only";
    if (bytes === 0xffffffff) {
      let found = false;
      for (let extra = nameEnd; extra + 4 <= extraEnd;) {
        const tag = directory.getUint16(extra, true), length = directory.getUint16(extra + 2, true);
        if (extra + 4 + length > extraEnd) return "server-only";
        if (tag === 1) {
          if (length < 8) return "server-only";
          bytes = wide(directory, extra + 4); found = true; break;
        }
        extra += 4 + length;
      }
      if (!found) return "server-only";
    }
    expanded += bytes;
    if (!Number.isSafeInteger(expanded)) return "server-only";
    position = extraEnd + directory.getUint16(position + 32, true);
  }
  return position === directory.byteLength ? expanded : "server-only";
}

export async function checkBrowserArchive(file: Blob & { name: string }, diskBacked = browserDiskAvailable()): Promise<BrowserArchiveCheck> {
  const expanded = await browserArchiveSize(file);
  return expanded === "server-only" ? expanded : !diskBacked && expanded > BROWSER_EXPANDED_LIMIT ? "too-large" : "fits";
}
