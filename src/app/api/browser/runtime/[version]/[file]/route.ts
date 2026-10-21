import { createReadStream } from "node:fs";
import { stat } from "node:fs/promises";
import { join } from "node:path";
import { Readable } from "node:stream";

export const runtime = "nodejs";
/** Public, immutable scientific libraries, compressed in CI rather than at run time. */
export async function GET(_request: Request, context: { params: Promise<{ version: string; file: string }> }) {
  const { version, file } = await context.params;
  if (version !== "0.26.4" || !/^[A-Za-z0-9_+.-]{1,200}$/.test(file) || file.startsWith(".") || file.endsWith(".gz")) return new Response("Runtime asset not found", { status: 404 });
  const path = join(process.cwd(), "public", "browser", "pyodide", version, file + ".gz");
  try {
    const metadata = await stat(path);
    if (!metadata.isFile()) return new Response("Runtime asset not found", { status: 404 });
    const type = file.endsWith(".js") ? "text/javascript" : file.endsWith(".wasm") ? "application/wasm" : file.endsWith(".json") ? "application/json" : "application/octet-stream";
    return new Response(Readable.toWeb(createReadStream(path)) as ReadableStream, { headers: {
      "Content-Type": type, "Content-Encoding": "gzip", "Content-Length": String(metadata.size),
      "Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff",
    } });
  } catch { return new Response("Runtime asset not found", { status: 404 }); }
}
