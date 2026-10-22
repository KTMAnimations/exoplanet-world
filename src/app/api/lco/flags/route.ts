import { NextResponse } from "next/server";
import { flagArchiveDataset } from "@/lib/archive-flags";
import { lcoQuery } from "@/lib/lco";
import { assertSameOrigin } from "@/lib/session";
import { requireDiscovery } from "@/lib/discovery-access";
import { browseLco } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function PUT(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireDiscovery("LCO");
    const raw = await request.text();
    if (raw.length > 1024) throw new Response("Invalid dataset flag.", { status: 422 });
    const body = JSON.parse(raw);
    const search = lcoQuery(body?.query);
    if (typeof body?.runId !== "string" || !/^[a-f0-9]{64}$/.test(body.runId) || typeof body.bad !== "boolean") {
      throw new Response("Choose a sequence from the LCO search results.", { status: 422 });
    }
    const listing = await browseLco(search);
    const run = listing.runs.find(run => run.id === body.runId);
    if (!run && listing.truncated) throw new Response("LCO could not load the complete sequence. Retry the flag update.", { status: 503 });
    if (!run) throw new Response("This LCO sequence changed. Search again before flagging it.", { status: 409 });
    await flagArchiveDataset(user.id, run, body.bad);
    return NextResponse.json({ bad: body.bad }, { headers: { "Cache-Control": "private, no-store" } });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers: { "Cache-Control": "private, no-store" } });
    if (error instanceof SyntaxError) return NextResponse.json({ error: "Invalid dataset flag." }, { status: 422 });
    return NextResponse.json({ error: "Could not update your dataset flag. Try again." }, { status: 502 });
  }
}
