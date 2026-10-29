import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { promisify } from "node:util";
import { gunzip, gzip, brotliDecompress } from "node:zlib";

const decompress = promisify(gunzip), compress = promisify(gzip);
const wheelHash = "815c7170b446bf2d22d85b93fc13616b467c0387312af0aa0d8cc3eceddd4dff";
const allowed = new Set(["bokeh.min.js", "bokeh-api.min.js", "LICENSE.txt"]);
let library: Promise<Map<string, Buffer>> | undefined;

/** Reuse the verified Bokeh already shipped with Pyodide; no second disk copy. */
export async function bokehAsset(file: string): Promise<Buffer | null> {
  if (!allowed.has(file)) return null;
  library ??= load().catch(error => { library = undefined; throw error; });
  return (await library).get(file) ?? null;
}

async function load() {
  const asset = join(process.cwd(), "public/browser/pyodide/0.26.4/bokeh-3.4.1-py3-none-any.whl");
  let wheel: Buffer;
  try { wheel = await promisify(brotliDecompress)(await readFile(asset + ".br"), { maxOutputLength: 40 * 1024 ** 2 }); }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    wheel = await decompress(await readFile(asset + ".gz"), { maxOutputLength: 40 * 1024 ** 2 });
  }
  if (createHash("sha256").update(wheel).digest("hex") !== wheelHash) throw new Error("Bokeh package checksum failed.");
  // This exact pinned wheel uses stored ZIP entries, without data descriptors.
  // Verify the archive before reading any entry; accept only the three assets.
  const assets = new Map<string, Buffer>();
  for (let offset = 0; wheel.readUInt32LE(offset) === 0x04034b50;) {
    const size = wheel.readUInt32LE(offset + 18);
    const length = wheel.readUInt16LE(offset + 26);
    const start = offset + 30 + length + wheel.readUInt16LE(offset + 28);
    const name = wheel.subarray(offset + 30, offset + 30 + length).toString();
    if (wheel.readUInt16LE(offset + 8) !== 0 || wheel.readUInt16LE(offset + 6) & 8) throw new Error("Unexpected Bokeh archive encoding.");
    const file = name === "bokeh/LICENSE.txt" ? "LICENSE.txt" : name.startsWith("bokeh/server/static/js/") ? name.slice(23) : "";
    if (allowed.has(file)) assets.set(file, await compress(wheel.subarray(start, start + size), { level: 9 }));
    offset = start + size;
  }
  if (assets.size !== allowed.size) throw new Error("Bokeh assets are missing.");
  return assets;
}
