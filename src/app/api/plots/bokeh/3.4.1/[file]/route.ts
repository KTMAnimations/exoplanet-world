import { bokehAsset } from "@/lib/bokeh-library";

export const runtime = "nodejs";
export async function GET(_request: Request, context: { params: Promise<{ file: string }> }) {
  const { file } = await context.params;
  try {
    const asset = await bokehAsset(file);
    if (!asset) return new Response("Not found", { status: 404 });
    return new Response(new Uint8Array(asset), { headers: {
      "Content-Type": file.endsWith(".js") ? "text/javascript; charset=utf-8" : "text/plain; charset=utf-8",
      "Content-Encoding": "gzip", "Content-Length": String(asset.length),
      "Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff",
    } });
  } catch { return new Response("Plotting library unavailable", { status: 503, headers: { "Cache-Control": "no-store" } }); }
}
