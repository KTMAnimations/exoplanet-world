import { NextResponse } from "next/server";
import { archiveDatasetKey, flagArchiveDataset } from "@/lib/archive-flags";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { browseMicroObservatory } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function PUT(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const raw = await request.text();
    if (raw.length > 1024) throw new Response("Invalid dataset flag.", { status: 422 });
    const body = JSON.parse(raw);
    if (!body || typeof body.runId !== "string" || !/^[a-f0-9]{64}$/.test(body.runId) || typeof body.bad !== "boolean") {
      throw new Response("Choose an observation from the archive.", { status: 422 });
    }
    const listing = await browseMicroObservatory();
    if (listing.available === false) throw new Response(listing.unavailable_reason ?? "MicroObservatory is temporarily unavailable. Check again later.", { status: 503 });
    const run = listing.runs.find(run => run.id === body.runId);
    if (!run) throw new Response("This observation changed or expired. Refresh the archive and choose it again.", { status: 409 });
    await flagArchiveDataset(user.id, run, body.bad);
    return NextResponse.json({ datasetKey: archiveDatasetKey(run), bad: body.bad }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    if (error instanceof SyntaxError) return NextResponse.json({ error: "Invalid dataset flag." }, { status: 422 });
    return NextResponse.json({ error: "Could not update your dataset flag. Try again." }, { status: 502 });
  }
}
