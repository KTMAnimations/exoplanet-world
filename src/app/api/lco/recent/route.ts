import { NextResponse } from "next/server";
import { requireDiscovery } from "@/lib/discovery-access";
import { isBadArchiveDataset, badArchiveDatasets } from "@/lib/archive-flags";
import { browseRecentLco } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const headers = { "Cache-Control": "private, no-store" };

export async function GET(request: Request) {
  try {
    const user = await requireDiscovery("LCO");
    const [listing, bad] = await Promise.all([
      browseRecentLco(new URL(request.url).searchParams.get("refresh") === "true"), badArchiveDatasets(user.id),
    ]);
    const runs = (listing.runs ?? []).map(run => {
      const { science_files: _files, ...visible } = run;
      void _files;
      return { ...visible, badData: isBadArchiveDataset(run, bad) };
    });
    return NextResponse.json({ ...listing, runs,
      selectable_datasets: runs.filter(run => !run.badData).length,
      selectable_hosts: new Set(runs.filter(run => !run.badData).map(run => run.host ?? run.target)).size,
    }, { headers });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers });
    return NextResponse.json({ error: "Could not load recent LCO hosts. You can still search by name." }, { status: 502, headers });
  }
}
