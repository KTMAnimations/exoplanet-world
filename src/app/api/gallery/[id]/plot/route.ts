import { createReadStream } from "node:fs";
import { stat } from "node:fs/promises";
import { basename, join, resolve, sep } from "node:path";
import { Readable } from "node:stream";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import type { Artifact } from "@/lib/jobs";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Context = { params: Promise<{ id: string }> };
type PlotRow = { artifacts: Artifact[] | null };

function contentType(name: string) {
  if (name.toLowerCase().endsWith(".png")) return "image/png";
  if (/\.jpe?g$/i.test(name)) return "image/jpeg";
  return null;
}
export async function GET(_request: Request, context: Context) {
  try {
    const { id } = await context.params;
    const result = await query<PlotRow>(
      `SELECT artifacts FROM jobs
        WHERE id = $1
          AND state = 'succeeded'
          AND submission->>'state' = 'submitted'`,
      [id],
    );
    const plot = result.rows[0]?.artifacts?.find((artifact) =>
      artifact.kind === "plot" && /\.(?:png|jpe?g)$/i.test(artifact.name),
    );
    if (!plot) return NextResponse.json({ error: "Plot not found." }, { status: 404 });

    const root = resolve(process.env.EXORELAY_WORK_ROOT ?? join(process.cwd(), "runtime", "work"), id);
    const absolute = resolve(root, plot.path);
    if (absolute !== root && !absolute.startsWith(`${root}${sep}`)) {
      return NextResponse.json({ error: "Plot path rejected." }, { status: 400 });
    }
    const name = basename(absolute);
    const type = contentType(name);
    if (!type) return NextResponse.json({ error: "Plot format not supported." }, { status: 415 });
    const details = await stat(/* turbopackIgnore: true */ absolute);
    const stream = Readable.toWeb(createReadStream(/* turbopackIgnore: true */ absolute)) as ReadableStream;
    return new Response(stream, {
      headers: {
        "Content-Type": type,
        "Content-Length": details.size.toString(),
        "Content-Disposition": `inline; filename="${name.replace(/"/g, "")}"`,
        "Cache-Control": "public, max-age=3600, stale-while-revalidate=86400",
        "X-Content-Type-Options": "nosniff",
      },
    });
  } catch {
    return NextResponse.json({ error: "Could not open this plot." }, { status: 500 });
  }
}
