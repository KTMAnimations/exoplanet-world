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
import { browseLco, createWorkerJob } from "@/lib/worker";
import { archiveImportHistory, observationHistory } from "@/lib/observation-history";
import { archiveHistory } from "@/lib/microobservatory";
import { aavsoObservations } from "@/lib/aavso-observations";
import { archiveDatasetKey, isBadArchiveDataset, badArchiveDatasets, knownSubmittedDatasets, rememberArchiveImport, forgetArchiveImport, rememberSubmittedDatasets } from "@/lib/archive-flags";
import { lcoQuery } from "@/lib/lco";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const headers = { "Cache-Control": "private, no-store" };

export async function GET(request: Request) {
  try {
    const user = await requireUser();
    const search = lcoQuery(Object.fromEntries(new URL(request.url).searchParams));
    const cached = new URL(request.url).searchParams.get("live") !== "1";
    if (new URL(request.url).searchParams.get("checks") !== "1") {
      const [listing, bad, imports, known] = await Promise.all([browseLco(search, cached, !cached), badArchiveDatasets(user.id), archiveImportHistory(user.id), knownSubmittedDatasets(user.id)]);
      return NextResponse.json({ ...listing, cached, historyPending: true, runs: listing.runs.map(run => {
        const { science_files: _files, ...visible } = run;
        void _files;
        // The last completed AAVSO check, shown until this visit's check replaces it.
        return { ...visible, ...(known.has(archiveDatasetKey(run)) ? { submissions: known.get(archiveDatasetKey(run)) } : {}), history: (imports.get(archiveDatasetKey(run)) ?? []).map(item => ({ ...item, submitted: Boolean(item.receiptId && item.datasetKey === archiveDatasetKey(run)) })), timing: archiveTiming(run), badData: isBadArchiveDataset(run, bad) };
      }).sort((a,b) => archivePriority(a) - archivePriority(b)) }, { headers });
    }
    const [listing, history, bad, submissions] = await Promise.all([browseLco(search, cached, !cached), observationHistory(user.id), badArchiveDatasets(user.id),
      aavsoObservations(user.observerCode, 60_000).then(records => ({ records, error: null })).catch(() => ({ records: [], error: "Could not check your AAVSO submissions. Import will check again." }))]);
    const imports = await archiveImportHistory(user.id, history);
    const checked = await Promise.all(listing.runs.map(async run => {
      const { science_files: _files, ...visible } = run;
      void _files;
      const inspected = archiveHistory(run, history).map(match => ({ ...match, submitted: false }));
      // An import that failed or is still downloading has no frame list to compare; its import record still places the dataset in the workspace.
      const recorded = (imports.get(archiveDatasetKey(run)) ?? []).filter(item => !inspected.some(match => match.id === item.id))
        .map(item => ({ id: item.id, submitted: false, overlap: item.overlap, sameFrames: item.sameFrames }));
      return { ...visible, timing: archiveTiming(run), badData: isBadArchiveDataset(run, bad), history: [...inspected, ...recorded],
        submissions: (await archiveSubmissionMatches(run, submissions.records, imports)).matches };
    }));
    if (!submissions.error) await rememberSubmittedDatasets(user.id, listing.runs.map((run, index) => [archiveDatasetKey(run), checked[index].submissions] as const)).catch(() => {});
    return NextResponse.json({ ...listing, cached, runs: checked.sort((a,b) => archivePriority(a) - archivePriority(b)), submissionCheckError: submissions.error }, { headers });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers });
    return NextResponse.json({ error: "Could not search LCO. Try again." }, { status: 502, headers });
  }
}

export async function POST(request: Request) {
  const timing = new ArchiveTiming("lco");
  try {
    assertSameOrigin(request);
    const user = await timing.measure("access", requireUser());
    const raw = await request.text();
    if (raw.length > 1024) throw new Response("Import request is too large.", { status: 413 });
    const body = JSON.parse(raw);
    const search = lcoQuery(body?.query);
    if (typeof body?.runId !== "string" || !/^[a-f0-9]{64}$/.test(body.runId)) throw new Response("Choose an LCO sequence from the search results.", { status: 422 });
    // Imports wait their turn on the worker. Ten unopened ones per account keeps one person from filling the queue.
    const active = await query("SELECT id FROM jobs WHERE user_id = $1 AND state IN ('queued', 'running', 'uploading') AND progress < 19 LIMIT 10", [user.id]);
    if (active.rows.length >= 10) throw new Response("Ten of your observations are still opening. Wait for one to finish, or remove one from Observations.", { status: 409 });
    if (await siteUpdating()) return NextResponse.json({ error: SITE_UPDATING, updating: true }, { status: 503, headers });
    const over = await sourceAllowanceRefusal(user.id);
    if (over) return NextResponse.json({ error: over, storageLimit: true }, { status: 409, headers });
    const [listing, bad] = await Promise.all([timing.measure("listing", browseLco(search)), timing.measure("flags", badArchiveDatasets(user.id))]);
    const run = listing.runs.find(run => run.id === body.runId);
    if (!run && listing.truncated) throw new Response("LCO could not load the complete sequence. Retry the import.", { status: 503 });
    if (!run) throw new Response("This LCO sequence changed. Search again before importing it.", { status: 409 });
    if (run.import_error) throw new Response(run.import_error, { status: 422 });
    if (isBadArchiveDataset(run, bad)) return NextResponse.json({ badData: true,
      error: "You marked this dataset as bad. Undo the flag before importing it." }, { status: 409, headers });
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
      // An import still downloading has no frame list yet; its import receipt identifies the same dataset.
      const history = [...inspected, ...(imports.get(archiveDatasetKey(run)) ?? []).filter(item => !inspected.some(known => known.id === item.id))
        .map(item => ({ id: item.id, submitted: false, overlap: item.overlap, sameFrames: item.sameFrames }))];
      const identity = await timing.measure("identity", archiveSubmissionMatches(run, submissions.records, imports));
      const matches = identity.matches;
      if ((matches.length || history.length || submissions.error || identity.error)) return NextResponse.json({ confirmationRequired: true, matches, history, submissionCheckError: submissions.error ?? identity.error,
        error: matches.length ? "You already submitted a reduction of this dataset. Import again?"
          : history.length ? "This data is already in your workspace. Import it again?" : submissions.error ?? identity.error }, { status: 409, headers });
    }
    const id = randomUUID();
    await query(`INSERT INTO jobs (id, user_id, source_name, state, progress, message, target, telescope, frame_count)
      VALUES ($1, $2, $3, 'queued', 1, 'Queued for LCO import', $4, $5, $6)`,
    [id, user.id, `LCO-${run.target}-${run.night}.zip`, run.target, run.telescope, run.frames]);
    try {
      await rememberArchiveImport(user.id, id, run);
      await timing.measure("worker", createWorkerJob({ jobId: id, archivePath: `${id}/input.zip`, observerCode: user.observerCode, inspectOnly: true, lcoRun: run.id, lcoQuery: listing.query ?? search }));
    } catch (error) {
      console.error("Could not start the LCO import", error);
      const cannotSave = ["EACCES", "EPERM"].includes((error as NodeJS.ErrnoException)?.code ?? "");
      const message = error instanceof Response ? await error.text() : cannotSave ? "Could not save this import. Contact support."
        : "The LCO import service is unavailable. Try again.";
      if (error instanceof Response && error.status === 409) {
        // The worker had no room. Nothing started, so no observation is left behind and the same night can be asked for again.
        await query("DELETE FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
        await forgetArchiveImport(user.id, id).catch(() => {});
        throw new Response(message, { status: 409 });
      }
      await query("UPDATE jobs SET state = 'failed', message = 'Import could not start', error = $2 WHERE id = $1", [id, message]);
      throw new Response(message, { status: error instanceof Response ? error.status : cannotSave ? 503 : 502 });
    }
    const result = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
    return NextResponse.json({ job: serializeJob(result.rows[0]) }, { status: 202, headers });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers });
    if (error instanceof SyntaxError) return NextResponse.json({ error: "Invalid LCO import request." }, { status: 422, headers });
    return NextResponse.json({ error: "Could not import this LCO sequence. Try again." }, { status: 502, headers });
  } finally {
    timing.finish();
  }
}
