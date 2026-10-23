import { open } from "node:fs/promises";
import { basename, join, resolve, sep } from "node:path";
import { Readable } from "node:stream";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import type { Artifact } from "@/lib/jobs";
import { requireUser } from "@/lib/session";
import { workerAction } from "@/lib/worker";
import { resultFileSource } from "@/lib/result-files";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ id: string; artifact: string[] }> };
type ArtifactRow = { artifacts: Artifact[] };
const noStore = { "Cache-Control": "private, no-store" };

function contentType(name: string) {
  const lower = name.toLowerCase();
  if (lower.endsWith(".png")) return "image/png";
  if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) return "image/jpeg";
  if (lower.endsWith(".json")) return "application/json";
  if (lower.endsWith(".zip")) return "application/zip";
  if (lower.endsWith(".csv")) return "text/csv; charset=utf-8";
  if (lower.endsWith(".pdf")) return "application/pdf";
  return "text/plain; charset=utf-8";
}

export async function GET(_request: Request, context: Context) {
  try {
    const user = await requireUser();
    const { id, artifact } = await context.params;
    const relative = artifact.join("/");
    const result = await query<ArtifactRow>(
      "SELECT artifacts FROM jobs WHERE id = $1 AND user_id = $2",
      [id, user.id],
    );
    const allowed = result.rows[0]?.artifacts?.some((item) => item.path === relative);
    // A local result can be requested before its account upload completes.
    // Never retain that temporary miss after the result has been published.
    if (!allowed) return NextResponse.json({ error: "Artifact not found." }, { status: 404, headers: noStore });
    if (relative === "submission.zip") await workerAction(id, "package", "POST");

    const root = resolve((process.env.EXOPLANET_WORLD_WORK_ROOT ?? process.env.EXORELAY_WORK_ROOT) ?? join(process.cwd(), "runtime", "work"), id);
    const absolute = resolve(root, relative);
    if (absolute !== root && !absolute.startsWith(`${root}${sep}`)) {
      return NextResponse.json({ error: "Artifact path rejected." }, { status: 400, headers: noStore });
    }
    let stream: ReadableStream | ArrayBuffer, size: number;
    try {
      const file = await open(/* turbopackIgnore: true */ absolute, "r");
      size = (await file.stat()).size;
      stream = Readable.toWeb(file.createReadStream()) as ReadableStream;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
      const source = await resultFileSource(root, relative, 256 * 1024 * 1024);
      if (!source) return NextResponse.json({ error: "Artifact not found." }, { status: 404, headers: noStore });
      const data = await source.read(_request.signal);
      size = data.length;
      stream = new Uint8Array(data).buffer;
    }
    const name = basename(absolute);
    return new Response(stream, {
      headers: {
        "Content-Type": contentType(name),
        "Content-Length": size.toString(),
        "Content-Disposition": `${name.toLowerCase().endsWith(".zip") ? "attachment" : "inline"}; filename="${name.replace(/"/g, "")}"`,
        ...noStore,
        "X-Content-Type-Options": "nosniff",
      },
    });
  } catch (error) {
    if (error instanceof Response) {
      const response = new Response(error.body, { status: error.status, statusText: error.statusText, headers: error.headers });
      response.headers.set("Cache-Control", noStore["Cache-Control"]);
      return response;
    }
    return NextResponse.json({ error: "Could not open this artifact." }, { status: 500, headers: noStore });
  }
}
