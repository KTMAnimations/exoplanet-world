export const BROWSER_EXPANDED_LIMIT = 768 * 1024 ** 2;

export type BrowserArchiveCheck = "fits" | "too-large" | "server-only";

/** Read ZIP metadata without inflating frames or loading the whole upload. */
export async function checkBrowserArchive(file: Blob & { name: string }): Promise<BrowserArchiveCheck> {
  if (!file.name.toLowerCase().endsWith(".zip")) return "fits";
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
  const entries = tail.getUint16(end + 10, true);
  const size = tail.getUint32(end + 12, true);
  const offset = tail.getUint32(end + 16, true);
  // ZIP64 and unusually large directories need server inspection. Their
  // sentinel values cannot safely be interpreted as ordinary ZIP metadata.
  if (entries === 0xffff || size === 0xffffffff || offset === 0xffffffff
    || entries > 10_000 || size > 32 * 1024 ** 2 || offset + size > file.size) return "server-only";
  const directory = new DataView(await file.slice(offset, offset + size).arrayBuffer());
  let position = 0;
  let expanded = 0;
  for (let index = 0; index < entries; index++) {
    if (position + 46 > directory.byteLength || directory.getUint32(position, true) !== 0x02014b50) return "server-only";
    const bytes = directory.getUint32(position + 24, true);
    if (bytes === 0xffffffff) return "server-only";
    expanded += bytes;
    if (expanded > BROWSER_EXPANDED_LIMIT) return "too-large";
    position += 46 + directory.getUint16(position + 28, true)
      + directory.getUint16(position + 30, true) + directory.getUint16(position + 32, true);
  }
  return position === directory.byteLength ? "fits" : "server-only";
}
