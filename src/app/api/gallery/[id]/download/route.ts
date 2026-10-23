import { NextResponse } from "next/server";
import { publicDownload } from "@/lib/gallery-server";
import { zipStream } from "@/lib/zip";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request, context: { params: Promise<{ id: string }> }) {
  try {
    const { id } = await context.params;
    const download = await publicDownload(id, request.signal);
    if (!download) return NextResponse.json({ error: "Submitted outputs not found." }, { status: 404, headers: { "Cache-Control": "no-store" } });
    return new Response(zipStream(download.files), { headers: {
      "Content-Type": "application/zip",
      "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(download.filename)}`,
      "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    } });
  } catch {
    return NextResponse.json({ error: "Could not prepare this submitted download. Try again." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
