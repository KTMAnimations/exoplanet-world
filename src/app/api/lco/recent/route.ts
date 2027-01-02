import { lcoSessions } from "@/lib/lco-sessions";
import { archivePriority } from "@/lib/microobservatory";
import { archiveTiming } from "@/lib/archive-candidates";
import { NextResponse } from "next/server";
import { requireUser } from "@/lib/session";
import { archiveDatasetKey, badArchiveDatasets, archiveDatasetFlagKeys, knownSubmittedDatasets, rememberSubmittedDatasets } from "@/lib/archive-flags";
import { archiveImportHistory } from "@/lib/observation-history";
import { aavsoObservations, recentAavsoObservations } from "@/lib/aavso-observations";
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
    const sessions = !checks && params.get("view") === "sessions";
    const best = !checks && params.get("sort") === "coverage" && params.get("view") !== "hosts";
    const limit = Number(params.get("limit") ?? 12);
    if ((best || sessions) && (!Number.isInteger(limit) || limit < 1 || limit > 50000)) throw new Response("Invalid dataset limit.", { status: 422 });
    const [listing, bad, imports, known] = await Promise.all([
      browseRecentLco(params.get("refresh") === "true", {...(checks ? { ids: ids.join(",") } :
        Object.fromEntries(["limit", "view", "status", "search", "sort", "minimum_frames", "maximum_frames"].flatMap(key => params.has(key) ? [[key, params.get(key)!]] : []))),
        ...(sessions ? { sort: params.get("sort") === "name" ? "name" : "newest" } : best ? {limit:"50000",sort:"newest"} : {}),
        ...(params.get("refresh") !== "true" && (checks || params.get("cached") === "true") ? {cached_only:"true"} : {})}), badArchiveDatasets(user.id),
      !checks && params.get("view") !== "hosts" ? archiveImportHistory(user.id) : null,
      //submitted nights rank last in list
      !checks && params.get("view") !== "hosts" ? knownSubmittedDatasets(user.id).catch(() => null) : null,
    ]);
    if (checks) {
      //dropped datasets left out of batch
      const requested = new Set(ids);
      const selected = (listing.runs ?? []).filter(run => requested.has(run.id));
      const [history, submissions] = await Promise.all([archiveImportHistory(user.id),
        aavsoObservations(user.observerCode, 60_000).then(records => ({ records, error: null as string | null }))
          .catch(() => ({ records: [], error: "Could not check your AAVSO submissions." }))]);
      let checkError = submissions.error;
      const runs = await Promise.all(selected.map(async run => {
        const identity = await archiveSubmissionMatches(run, submissions.records, history);
        checkError ||= identity.error;
        const owned = archiveDatasetFlagKeys(run).flatMap(key => history.get(key) ?? []);
        return { id: run.id, history: Array.from(new Map(owned.map(item => [item.id, item])).values()), submissions: identity.matches };
      }));
      if (!checkError) await rememberSubmittedDatasets(user.id, selected.map((run, index) => [archiveDatasetKey(run), runs[index].submissions] as const)).catch(() => {});
      return NextResponse.json({ runs, submissionCheckError: checkError }, { headers });
    }
    const records = new Map(recentAavsoObservations(user.observerCode, 60_000)?.map(record => [record.id, record]));
    const runs = (listing.runs ?? []).map(run => {
      const { science_files: _files, ...visible } = run;
      void _files;
      const keys = archiveDatasetFlagKeys(run);
      const datasetKey = keys[0];
      const owned = imports?.get(datasetKey) ?? [];
      const receipts = new Set(owned.filter(item => item.datasetKey === datasetKey).map(item => item.receiptId));
      const live = [...receipts].flatMap(id => id && records.get(id) || []);
      const submissions = live.length ? live : known?.get(datasetKey) ?? [];
      return { ...visible, submissions, timing: archiveTiming(run), badData: keys.some(key => bad.has(key)),
        history: owned.map(item => ({ ...item, submitted: Boolean(item.receiptId && item.datasetKey === datasetKey) })) };
    });
    const groups = sessions ? lcoSessions(runs, params.get("sort") ?? "coverage") : null;
    //skip pages with no eligible sessions
    const moreQueueable = groups?.some(({ runs: [run] }, index) => index >= limit
      && run.query && !run.incomplete && !run.history?.length && archivePriority(run) < 4);
    return NextResponse.json({ ...listing, ...(groups && { matching_sessions: groups.length, more_queueable: moreQueueable }),
      runs: groups ? groups.slice(0, limit).flatMap(group => group.runs) : best ? runs.sort((a,b) => archivePriority(a) - archivePriority(b)).slice(0,limit) : runs,
      selectable_datasets: runs.filter(run => !run.badData).length,
      selectable_hosts: new Set(runs.filter(run => !run.badData).map(run => run.host ?? run.target)).size,
    }, { headers });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers });
    return NextResponse.json({ error: "Could not load recent LCO hosts. You can still search by name." }, { status: 502, headers });
  }
}
