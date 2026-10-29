import { createReadStream } from "node:fs";
import { stat } from "node:fs/promises";
import { join } from "node:path";
import { PassThrough, Readable, pipeline, type Transform } from "node:stream";
import { createBrotliDecompress, createGunzip, createGzip } from "node:zlib";

/** Compression changes the transfer representation, never the pinned library bytes. */
export async function scienceRuntimeAsset(request: Request, version: string, file: string, legacyGzip = false) {
  const missing = () => new Response("Runtime asset not found", { status: 404 });
  if (version !== "0.26.4" || !/^[A-Za-z0-9_+.-]{1,200}$/.test(file) || file.startsWith(".") || /\.(gz|br)$/.test(file)) return missing();
  const base = join(process.cwd(), "public", "browser", "pyodide", version, file);
  try {
    let path = base + ".br", encoding = "br";
    let metadata;
    try { metadata = await stat(path); }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
      path = base + ".gz"; encoding = "gzip"; metadata = await stat(path);
    }
    if (!metadata.isFile()) return missing();
    const headers = new Headers({ "Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff" });
    const accepted = (request.headers.get("Accept-Encoding") ?? "").split(",").some(value => {
      const [name, ...parameters] = value.trim().toLowerCase().split(";");
      return name === encoding && !parameters.some(parameter => /^\s*q=0(?:\.0*)?\s*$/.test(parameter));
    });
    const transforms: Transform[] = [];
    if (legacyGzip) {
      headers.set("Content-Type", "application/gzip");
      if (encoding === "br") transforms.push(createBrotliDecompress(), createGzip());
      else headers.set("Content-Length", String(metadata.size));
    } else {
      headers.set("Vary", "Accept-Encoding");
      headers.set("Content-Type", file.endsWith(".js") ? "text/javascript" : file.endsWith(".wasm") ? "application/wasm" : file.endsWith(".json") ? "application/json" : "application/octet-stream");
      if (accepted) {
        headers.set("Content-Encoding", encoding);
        headers.set("Content-Length", String(metadata.size));
      } else transforms.push(encoding === "br" ? createBrotliDecompress() : createGunzip());
    }
    const body = new PassThrough();
    pipeline([createReadStream(path), ...transforms, body], () => {});
    return new Response(Readable.toWeb(body) as ReadableStream, { headers });
  } catch { return missing(); }
}
