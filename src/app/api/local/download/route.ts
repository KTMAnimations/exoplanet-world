import { createReadStream } from "node:fs";
import { stat } from "node:fs/promises";
import { join } from "node:path";
import { Readable } from "node:stream";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function GET() {
  const path = join(process.cwd(), "public/downloads/exoplanet-world-local.zip");
  try {
    const file = await stat(path);
    return new Response(Readable.toWeb(createReadStream(path)) as ReadableStream, { headers: {
      "Content-Type": "application/zip", "Content-Length": String(file.size),
      "Content-Disposition": 'attachment; filename="exoplanet-world-local.zip"',
      "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
    } });
  } catch { return Response.json({ error: "The local helper package is unavailable. Rebuild this release's helper." }, { status: 503 }); }
}
