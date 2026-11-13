import { NextResponse } from "next/server";
import { requireUser } from "@/lib/session";
import { isBadArchiveDataset, badArchiveDatasets, archiveDatasetFlagKeys } from "@/lib/archive-flags";
import { archiveImportHistory } from "@/lib/observation-history";
import { aavsoObservations } from "@/lib/aavso-observations";
import { archiveSubmissionMatches } from "@/lib/archive-submission-matches";
import { browseRecentLco } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const headers = { "Cache-Control": "private, no-store" };

export async function GET(request: Request) {
  try {
    const user = await requireUser();
    const params = new URL(request.url).searchParams;
    const checks = params.get("checks") === "1";
    const ids = params.get("ids")?.split(",") ?? [];
    if (checks && (!ids.length || ids.length > 48 || ids.some(id => !/^[a-f0-9]{64}$/.test(id)))) {
      throw new Response("Choose up to 48 LCO datasets to check.", { status: 422 });
    }
    const [listing, bad] = await Promise.all([
      browseRecentLco(params.get("refresh") === "true", {...(checks ? { ids: ids.join(",") } :
        Object.fromEntries(["limit", "view", "status", "search", "sort", "minimum_frames"].flatMap(key => params.has(key) ? [[key, params.get(key)!]] : []))),
        ...(params.get("refresh") !== "true" && (checks || params.get("cached") === "true") ? {cached_only:"true"} : {})}), badArchiveDatasets(user.id),
    ]);
    if (checks) {
      // Datasets the index dropped since the page loaded are left out, not a failed batch:
      // the page records them as checked and its next index load removes them.
      const requested = new Set(ids);
      const selected = (listing.runs ?? []).filter(run => requested.has(run.id));
      const [history, submissions] = await Promise.all([archiveImportHistory(user.id),
        aavsoObservations(user.observerCode).then(records => ({ records, error: null as string | null }))
          .catch(() => ({ records: [], error: "Could not check your AAVSO submissions. Import will check again." }))]);
      let checkError = submissions.error;
      const runs = await Promise.all(selected.map(async run => {
        const identity = await archiveSubmissionMatches(run, submissions.records, history);
        checkError ||= identity.error;
        const owned = archiveDatasetFlagKeys(run).flatMap(key => history.get(key) ?? []);
        return { id: run.id, history: Array.from(new Map(owned.map(item => [item.id, item])).values()), submissions: identity.matches };
      }));
      return NextResponse.json({ runs, submissionCheckError: checkError }, { headers });
    }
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
