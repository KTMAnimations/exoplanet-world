import { sourceAllowanceRefusal } from "@/lib/source-allowance";
import { SITE_UPDATING, siteUpdating } from "@/lib/site-update";
import { ArchiveTiming } from "@/lib/archive-timing";
import { archivePriority } from "@/lib/microobservatory";
import { archiveTiming } from "@/lib/archive-candidates";
import { archiveSubmissionMatches } from "@/lib/archive-submission-matches";
import { randomUUID } from "node:crypto";
import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { type JobRow, serializeJob } from "@/lib/jobs";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { browseMicroObservatory, createWorkerJob } from "@/lib/worker";
import { archiveImportHistory, observationHistory } from "@/lib/observation-history";
import { archiveHistory } from "@/lib/microobservatory";
import { aavsoObservations, matchingAavsoObservations, recentAavsoObservations } from "@/lib/aavso-observations";
import { archiveDatasetKey, badArchiveDatasets, knownSubmittedDatasets, rememberArchiveImport, forgetArchiveImport, rememberSubmittedDatasets } from "@/lib/archive-flags";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const headers = { "Cache-Control": "private, no-store" };

export async function GET(request: Request) {
  try {
    const user = await requireUser();
    const listing = await browseMicroObservatory();
    if (listing.available === false) return NextResponse.json({ available: false, runs: [], fetched_at: null,
      source_url: listing.source_url, unavailable_reason: listing.unavailable_reason }, { headers });
    if (new URL(request.url).searchParams.get("checks") !== "1") {
      const [imports, bad, known] = await Promise.all([archiveImportHistory(user.id), badArchiveDatasets(user.id), knownSubmittedDatasets(user.id)]);
      const recent = recentAavsoObservations(user.observerCode, 60_000), records = recent ?? [];
      const runs = listing.runs.map(run => {
        const {science_files: _files, ...visible} = run;
        void _files;
        const key = archiveDatasetKey(run);
        const history = (imports.get(key) ?? []).map(item => ({ ...item, submitted: item.datasetKey === key && Boolean(item.receiptId) }));
        // Without a fresh AAVSO list, show what the last completed check found for this dataset.
        return { ...visible, timing: archiveTiming(run), badData: bad.has(key), history, submissions: recent ? matchingAavsoObservations(run, records) : known.get(key) ?? [] };
      });
      return NextResponse.json({ ...listing, historyPending: runs.length > 0, runs: runs.sort((a,b) => archivePriority(a) - archivePriority(b)) }, { headers });
    }
    const [history, bad, submissions] = await Promise.all([observationHistory(user.id), badArchiveDatasets(user.id),
      aavsoObservations(user.observerCode, 60_000).then(observations=>({observations,error:null})).catch(()=>({observations:[],error:"Could not check your AAVSO submissions. Import will check again."}))]);
    const imports = await archiveImportHistory(user.id, history);
    const checked = await Promise.all(listing.runs.map(async run => {
      const matches = archiveHistory(run, history).map(item=>({...item,submitted:false}));
      // An import that failed or is still downloading has no frame list to compare; its import record still places the dataset in the workspace.
      const recorded = (imports.get(archiveDatasetKey(run)) ?? []).filter(item => !matches.some(match => match.id === item.id))
        .map(item => ({ id: item.id, submitted: false, overlap: item.overlap, sameFrames: item.sameFrames }));
      const { science_files: _files, ...visible } = run;
      void _files;
      return { ...visible, timing: archiveTiming(run), badData: bad.has(archiveDatasetKey(run)), history: [...matches, ...recorded], submissions: (await archiveSubmissionMatches(run, submissions.observations)).matches };
    }));
    if (!submissions.error) await rememberSubmittedDatasets(user.id, listing.runs.map((run, index) => [archiveDatasetKey(run), checked[index].submissions] as const)).catch(() => {});
    return NextResponse.json({ ...listing, runs: checked.sort((a,b) => archivePriority(a) - archivePriority(b)), submissionCheckError:submissions.error }, { headers });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers });
    console.error("Could not load MicroObservatory archive", error);
    if ((error as NodeJS.ErrnoException)?.code === "EACCES") return NextResponse.json({ error: "Your saved archive flags could not be read. Please contact support." }, { status: 503, headers });
    return NextResponse.json({ error: "Could not load MicroObservatory. Try again." }, { status: 502, headers });
  }
}

export async function POST(request: Request) {
  let jobId: string | undefined;
  const timing = new ArchiveTiming("microobservatory");
  try {
    assertSameOrigin(request);
    const user = await timing.measure("access", requireUser());
    if (Number(request.headers.get("content-length") ?? 0) > 1024) throw new Response("Import request is too large.", { status: 413 });
    const body = await request.json().catch(() => null);
    if (!body || typeof body.runId !== "string" || !/^[a-f0-9]{64}$/.test(body.runId)) {
      throw new Response("Choose an observation from the archive.", { status: 422 });
    }
    // Imports wait their turn on the worker. Ten unopened ones per account keeps one person from filling the queue.
    const active = await query("SELECT id FROM jobs WHERE user_id = $1 AND state IN ('queued', 'running', 'uploading') AND progress < 19 LIMIT 10", [user.id]);
    if (active.rows.length >= 10) throw new Response("Ten of your observations are still opening. Wait for one to finish, or remove one from Observations.", { status: 409 });
    if (await siteUpdating()) return NextResponse.json({ error: SITE_UPDATING, updating: true }, { status: 503, headers });
    const over = await sourceAllowanceRefusal(user.id);
    if (over) return NextResponse.json({ error: over, storageLimit: true }, { status: 409, headers });
    const [listing, bad] = await Promise.all([timing.measure("listing", browseMicroObservatory()), timing.measure("flags", badArchiveDatasets(user.id))]);
    if (listing.available === false) throw new Response(listing.unavailable_reason ?? "MicroObservatory is temporarily unavailable. Check again later.", { status: 503 });
    const run = listing.runs.find(run => run.id === body.runId);
    if (!run) throw new Response("This observation changed or expired. Refresh the archive and choose it again.", { status: 409 });
    if (run.import_error) throw new Response(run.import_error, {status:422});
    if (bad.has(archiveDatasetKey(run))) return NextResponse.json({
      badData: true, error: "You marked this dataset as bad. Undo the flag before importing it.",
    }, { status: 409, headers: { "Cache-Control": "private, no-store" } });
    if (body.confirmImport !== true) {
      // A just-completed successful AAVSO search can serve this click.
      // Check workspace ownership and active imports afresh on every attempt.
      const [submissions, { observations, imports }] = await Promise.all([
        timing.measure("aavso", aavsoObservations(user.observerCode, 15_000)).then(records => ({ records, error: null }))
          .catch(() => ({ records: [], error: "Could not check your current AAVSO submissions." })),
        timing.measure("reviews", observationHistory(user.id, true, run.telescope)).then(async observations => ({
          observations, imports: await timing.measure("receipts", archiveImportHistory(user.id, observations)),
        })),
      ]);
      const inspected = archiveHistory(run, observations).map(item => ({ ...item, submitted: false }));
      // An import still downloading has no frame list yet; its import receipt identifies the same night.
      const importing = (imports.get(archiveDatasetKey(run)) ?? [])
        .filter(item => !inspected.some(known => known.id === item.id))
        .map(item => ({ id: item.id, submitted: false, overlap: item.overlap, sameFrames: item.sameFrames }));
      const history = [...inspected, ...importing];
      const identity = await timing.measure("identity", archiveSubmissionMatches(run, submissions.records));
      const matches = identity.matches;
      if ((matches.length || history.length || submissions.error || identity.error)) return NextResponse.json({
        confirmationRequired: true, matches, history, submissionCheckError: submissions.error ?? identity.error,
        error: matches.length ? "You already submitted an observation of this planet on this date. Import it again?"
          : history.length ? "This data is already in your workspace. Import it again?" : submissions.error ?? identity.error,
      },{status:409,headers:{"Cache-Control":"private, no-store"}});
    }
    jobId = randomUUID();
    await query(`INSERT INTO jobs (id, user_id, source_name, state, progress, message, target, telescope, frame_count)
      VALUES ($1, $2, $3, 'queued', 1, 'Queued for MicroObservatory import', $4, $5, $6)`,
    [jobId, user.id, `MicroObservatory-${run.target}-${run.night}.zip`, run.target, run.telescope, run.frames]);
    try {
      await rememberArchiveImport(user.id, jobId, run);
      await timing.measure("worker", createWorkerJob({ jobId, archivePath: `${jobId}/input.zip`, observerCode: user.observerCode,
        inspectOnly: true, microObservatoryRun: run.id }));
    } catch (error) {
      console.error("Could not start the archive import", error);
      const cannotSave = ["EACCES", "EPERM"].includes((error as NodeJS.ErrnoException)?.code ?? "");
      const message = error instanceof Response ? await error.text() : cannotSave ? "Could not save this import. Contact support."
        : "The archive import service is unavailable. Choose this observation again from the archive.";
      if (error instanceof Response && error.status === 409) {
        // The worker had no room. Nothing started, so no observation is left behind and the same night can be asked for again.
        await query("DELETE FROM jobs WHERE id = $1 AND user_id = $2", [jobId, user.id]);
        await forgetArchiveImport(user.id, jobId).catch(() => {});
        throw new Response(message, { status: 409 });
      }
      await query("UPDATE jobs SET state = 'failed', message = 'Import could not start', error = $2 WHERE id = $1", [jobId, message]);
      throw new Response(message, { status: error instanceof Response ? error.status : cannotSave ? 503 : 502 });
    }
    const result = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [jobId, user.id]);
    return NextResponse.json({ job: serializeJob(result.rows[0]) }, { status: 202 });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    console.error("Could not import this observation", error);
    return NextResponse.json({ error: "Could not import this observation. Try again." }, { status: 502 });
  } finally {
    timing.finish();
  }
}
