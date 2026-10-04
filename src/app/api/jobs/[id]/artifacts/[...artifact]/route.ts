import { createReadStream } from "node:fs";
import { stat } from "node:fs/promises";
import { basename, join, resolve, sep } from "node:path";
import { Readable } from "node:stream";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import type { Artifact } from "@/lib/jobs";
import { requireUser } from "@/lib/session";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ id: string; artifact: string[] }> };
type ArtifactRow = { artifacts: Artifact[] };

function contentType(name: string) {
  const lower = name.toLowerCase();
  if (lower.endsWith(".png")) return "image/png";
  if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) return "image/jpeg";
  if (lower.endsWith(".json")) return "application/json";
  if (lower.endsWith(".zip")) return "application/zip";
  if (lower.endsWith(".csv")) return "text/csv; charset=utf-8";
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
    if (!allowed) return NextResponse.json({ error: "Artifact not found." }, { status: 404 });

    const root = resolve(process.env.EXORELAY_WORK_ROOT ?? join(process.cwd(), "runtime", "work"), id);
    const absolute = resolve(root, relative);
    if (absolute !== root && !absolute.startsWith(`${root}${sep}`)) {
      return NextResponse.json({ error: "Artifact path rejected." }, { status: 400 });
    }
    const details = await stat(/* turbopackIgnore: true */ absolute);
    const stream = Readable.toWeb(createReadStream(/* turbopackIgnore: true */ absolute)) as ReadableStream;
    const name = basename(absolute);
    return new Response(stream, {
      headers: {
        "Content-Type": contentType(name),
        "Content-Length": details.size.toString(),
        "Content-Disposition": `${name.toLowerCase().endsWith(".zip") ? "attachment" : "inline"}; filename="${name.replace(/"/g, "")}"`,
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
      },
    });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "Could not open this artifact." }, { status: 500 });
  }
}
