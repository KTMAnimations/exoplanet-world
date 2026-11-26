import { NextResponse } from "next/server";
import { publicFile } from "@/lib/gallery-server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MIME: Record<string, string> = {
  png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", pdf: "application/pdf",
  eps: "application/postscript", csv: "text/csv; charset=utf-8",
  json: "application/json; charset=utf-8", txt: "text/plain; charset=utf-8",
};

export async function GET(request: Request, context: { params: Promise<{ id: string; artifact: string[] }> }) {
  try {
    const { id, artifact } = await context.params;
    const data = await publicFile(id, artifact.join("/"));
    if (!data) return NextResponse.json({ error: "Submitted output not found." }, { status: 404, headers: { "Cache-Control": "no-store" } });
    const name = artifact.at(-1)!;
    const extension = name.split(".").at(-1)?.toLowerCase() ?? "";
    const disposition = new URL(request.url).searchParams.has("download") || extension === "eps" ? "attachment" : "inline";
    return new Response(new Uint8Array(data), {
      headers: {
        "Content-Type": MIME[extension] ?? "application/octet-stream",
        "Content-Length": String(data.length),
        "Content-Disposition": `${disposition}; filename*=UTF-8''${encodeURIComponent(name)}`,
        // A submitted plot never changes. Browsers keep it for a day, so a
        // withdrawn record stops being shown from their cache within that time.
        "Cache-Control": disposition === "inline" && ["png", "jpg", "jpeg"].includes(extension) ? "public, max-age=86400" : "no-store",
        "X-Content-Type-Options": "nosniff",
      },
    });
  } catch {
    return NextResponse.json({ error: "Could not open this submitted output." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
