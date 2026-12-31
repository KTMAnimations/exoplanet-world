import { autoImportCheck, warmAutoTarget } from "@/lib/auto-import-check";
import { randomUUID } from "node:crypto";
import { after, NextResponse } from "next/server";
import { sourceAllowanceRefusal } from "@/lib/source-allowance";
import { SITE_UPDATING, siteUpdating } from "@/lib/site-update";
import { ArchiveTiming } from "@/lib/archive-timing";
import { liverpoolTiming } from "@/lib/archive-candidates";
import { jsonBody } from "@/lib/request-body";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { query } from "@/lib/db";
import { serializeJob, type JobRow } from "@/lib/jobs";
import { browseRawArchive, browseRecentRawArchive, createWorkerJob } from "@/lib/worker";
import { archiveDatasetKey, archiveDatasetFlagKeys, isArchiveDataset, flagArchiveDataset, rememberArchiveImport, forgetArchiveImport, badArchiveDatasets, isBadArchiveDataset, knownSubmittedDatasets, rememberSubmittedDatasets } from "@/lib/archive-flags";
import { aavsoObservations, recentAavsoObservations } from "@/lib/aavso-observations";
import { archiveImportHistory, type ArchiveImportMatch } from "@/lib/observation-history";
import { RAW_ARCHIVES, compareRawArchiveRuns, rawArchiveQuery, rawArchiveSourceName, type RawArchiveListing, type RawArchiveProvider, type RawArchiveQuery } from "@/lib/raw-archives";

const headers = { "Cache-Control": "private, no-store" };

type Snapshot = { listing: RawArchiveListing; savedAt: number };
const snapshots = new Map<RawArchiveProvider, Snapshot>();
const indexLifetime = 5 * 60_000;
const refreshes = new Map<RawArchiveProvider, Promise<RawArchiveListing>>();
const nextRefresh = new Map<RawArchiveProvider, number>();

//cache only the public worker index
async function recentIndex(provider: RawArchiveProvider) {
  const now = Date.now();
  const saved = snapshots.get(provider);
  const usable = saved && now - saved.savedAt < indexLifetime ? saved.listing : undefined;
  if (usable && now < (nextRefresh.get(provider) ?? 0)) return usable;
  let refreshing = refreshes.get(provider);
  if (!refreshing) {
    nextRefresh.set(provider, now + 30_000);
    refreshing = browseRecentRawArchive(provider).then(listing => {
      const savedAt = Date.now();
      snapshots.set(provider, { listing, savedAt });
      nextRefresh.set(provider, savedAt + 30_000);
      return listing;
    }).finally(() => { refreshes.delete(provider); });
    refreshes.set(provider, refreshing);
    if (usable) void refreshing.catch(error => console.warn(`${RAW_ARCHIVES[provider].label} index refresh failed`, error instanceof Response ? error.status : error));
  }
  if (usable) return usable;
  //each caller gets its own response body
  try { return await refreshing; }
  catch (error) {
    if (error instanceof Error && error.name === "TimeoutError")
      throw new Response(`The ${RAW_ARCHIVES[provider].label} index took too long to load. Try again.`, { status: 504 });
    throw error instanceof Response ? error.clone() : error;
  }
}

function sameQuery(a: RawArchiveQuery, b: RawArchiveQuery) {
  return a.target === b.target && a.night === b.night && a.instrument === b.instrument && a.telescope === b.telescope;
}

function catalogRun(run: RawArchiveListing["runs"][number]) {
  if (run.provider !== "noirlab" || !run.host) return run;
  //filter letters can resemble planet designations
  const field = /^NGC\d+([a-z]+)$/i.exec(run.target);
  const annotated = / (?:filter1\s*=\s*dia,\s*filter2\s*=\s*[a-z]+|#\d+ [griz][_-]SDSS)$/i.test(run.target);
  //skip catalog lookups for observing notes
  const legacy = /^(?:GJ\s*\d+|LP\d+-\d+[ABC]*) at ([BVRI])(?: for PI)?$/i.exec(run.target)
    ?? /^WASP-?\d+_([BVRI])_\d{6}$/i.exec(run.target);
  if (annotated || /^test$/i.test(run.target) || (legacy && run.filter.endsWith(` ${legacy[1].toUpperCase()}`))
      || (field && run.archive_filter?.toLowerCase() === `dia ${field[1].toLowerCase()}`))
    return { ...run, target: run.host };
  return run;
}

function indexedSelection(provider: RawArchiveProvider, id: string, search: RawArchiveQuery) {
  const saved = snapshots.get(provider);
  if (!saved || saved.listing.truncated || Date.now() - saved.savedAt >= indexLifetime) return;
  return saved.listing.runs.find(run => run.id === id && run.provider === provider && !run.import_error
    && run.query && sameQuery(run.query, search) && isArchiveDataset(run));
}

async function failure(error: unknown, fallback: string, label: string) {
  if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers });
  if (error instanceof SyntaxError) return NextResponse.json({ error: `Invalid ${label} request.` }, { status: 422, headers });
  console.error(fallback, error);
  return NextResponse.json({ error: fallback }, { status: 502, headers });
}

//include older single duration reports
function historyFor(run: RawArchiveListing["runs"][number], history: Map<string, ArchiveImportMatch[]>) {
  const entries = archiveDatasetFlagKeys(run).flatMap(key => history.get(key) ?? []);
  return Array.from(new Map(entries.map(entry => [entry.id, entry])).values());
}

//get lists, post imports, put flags
export function rawArchiveRoutes(provider: RawArchiveProvider) {
  const { label } = RAW_ARCHIVES[provider];

  async function GET(request: Request) {
    try {
      const user = await requireUser();
      const params = new URL(request.url).searchParams;
      const checks = params.get("checks") === "1" && params.size === 1;
      const recent = !params.size;
      const listingRequest = checks || recent ? recentIndex(provider) : browseRawArchive(provider, rawArchiveQuery(provider, Object.fromEntries(params)));
      const [found, history, bad, known] = await Promise.all([listingRequest, archiveImportHistory(user.id), badArchiveDatasets(user.id), knownSubmittedDatasets(user.id)]);
      //skip nights missing target, setup or exposure
      const listing = { ...found, runs: found.runs.filter(isArchiveDataset) };
      const hasReceipts = listing.runs.some(run => historyFor(run, history).some(item => item.receiptId));
      const saved = recentAavsoObservations(user.observerCode, 60_000);
      const submissions = saved ?? (hasReceipts && !recent ? await aavsoObservations(user.observerCode, 60_000).catch(() => null) : []);
      const live = saved ?? (checks || hasReceipts && !recent ? submissions : null);
      const runs = listing.runs.map(run => {
        const { files: _files, science_files: _names, ...visible } = run;
        void _files; void _names;
        const owned = historyFor(run, history);
        const receipts = new Set(owned.map(item => item.receiptId).filter(Boolean));
        return { ...visible, timing: liverpoolTiming(catalogRun(run)), badData: isBadArchiveDataset(run, bad),
          history: owned.map(item => ({ ...item, submitted: Boolean(item.receiptId) })),
          //live aavso list wins, else last check
          submissions: live ? live.filter(item => receipts.has(item.id)) : known.get(archiveDatasetKey(run)) ?? [] };
      });
      if (checks && submissions !== null) await rememberSubmittedDatasets(user.id, listing.runs.map((run, index) => [archiveDatasetKey(run), runs[index].submissions] as const)).catch(() => {});
      if (checks) return NextResponse.json({ runs: runs.map(({ id, history, submissions }) => ({ id, history, submissions })),
        submissionCheckError: submissions === null ? "Could not check AAVSO submissions." : null }, { headers });
      return NextResponse.json({ ...listing, historyPending: recent && hasReceipts && !saved, runs: runs.sort(compareRawArchiveRuns) }, { headers });
    } catch (error) { return failure(error, `Could not search ${label}. Try again.`, label); }
  }

  async function POST(request: Request) {
    const timing = new ArchiveTiming(provider);
    try {
      assertSameOrigin(request);
      const user = await timing.measure("access", requireUser());
      const body = await jsonBody(request, 1024);
      if (typeof body?.runId !== "string" || !/^[a-f0-9]{64}$/.test(body.runId))
        throw new Response(`Choose a ${label} sequence from the results.`, { status: 422 });
      const search = rawArchiveQuery(provider, body.query, "selection");
      //ten unopened imports per account
      const active = await query("SELECT id FROM jobs WHERE user_id = $1 AND state IN ('queued', 'running', 'uploading') AND progress < 19 LIMIT 10", [user.id]);
      if (active.rows.length >= 10) throw new Response("Ten of your observations are still opening. Wait for one to finish, or remove one from Observations.", { status: 409 });
      if (await siteUpdating()) return NextResponse.json({ error: SITE_UPDATING, updating: true }, { status: 503, headers });
      const over = await sourceAllowanceRefusal(user.id, body.auto === true);
      if (over) return NextResponse.json({ error: over, storageLimit: true }, { status: 409, headers });
      const indexed = body.auto === true ? indexedSelection(provider, body.runId, search) : undefined;
      let listed = false;
      const [listing, { bad, imports, early }] = await Promise.all([
        timing.measure("listing", browseRawArchive(provider, search, body.runId)).finally(() => { listed = true; }),
        Promise.all([
          timing.measure("flags", badArchiveDatasets(user.id)),
          body.confirmImport === true ? null : timing.measure("receipts", archiveImportHistory(user.id)),
        ]).then(([bad, imports]) => {
          //overlap only known eligible public runs
          const early = !listed && indexed && !isBadArchiveDataset(indexed, bad) && (!imports || !historyFor(indexed, imports).length)
            ? timing.measure("preflight", autoImportCheck(catalogRun(indexed))).then(value => ({ value }), error => ({ error })) : null;
          return { bad, imports, early };
        }),
      ]);
      const run = listing.runs.find(item => item.id === body.runId);
      if (!run) throw new Response(`This ${label} sequence changed. Search again.`, { status: 409 });
      if (listing.truncated || run.import_error) throw new Response(run.import_error || "The complete sequence could not be verified.", { status: 422 });
      if (isBadArchiveDataset(run, bad)) throw new Response("You marked this dataset as bad. Undo its flag before importing.", { status: 409 });
      if (imports && historyFor(run, imports).length)
        return NextResponse.json({ confirmationRequired: true }, { status: 409, headers });
      if (body.auto === true) {
        //the worker verifies every preflight input
        const checked = early && indexed && run.provider === provider && run.query && sameQuery(indexed.query, run.query) && indexed.target === run.target
          && indexed.host === run.host && indexed.start === run.start && indexed.end === run.end ? await early : null;
        if (checked && "error" in checked) throw checked.error;
        const deferred = checked ? checked.value : await timing.measure("preflight", autoImportCheck(catalogRun(run)));
        if (deferred) return deferred;
      }
      const id = randomUUID();
      await query(`INSERT INTO jobs (id, user_id, source_name, state, progress, message, target, telescope, frame_count)
        VALUES ($1, $2, $3, 'queued', 1, $4, $5, $6, $7)`,
      [id, user.id, rawArchiveSourceName(provider, run), `Queued for ${label} import`, run.target, run.telescope, run.frames]);
      try {
        await rememberArchiveImport(user.id, id, run);
        await timing.measure("worker", createWorkerJob({ jobId: id, archivePath: `${id}/input.zip`, observerCode: user.observerCode, account: user.id,
          inspectOnly: true, archiveProvider: provider, archiveRun: run.id, archiveQuery: search }));
      } catch (error) {
        const message = error instanceof Response ? await error.text() : `Could not start the ${label} import. Try again.`;
        if (error instanceof Response && error.status === 409) {
          //worker full, nothing started, night can retry
          await query("DELETE FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
          await forgetArchiveImport(user.id, id).catch(() => {});
          //worker queue or other download is busy
          return NextResponse.json({ error: message, busy: true }, { status: 409, headers });
        }
        await query("UPDATE jobs SET state = 'failed', error = $2, message = 'Import could not start' WHERE id = $1", [id, message]);
        throw new Response(message, { status: 502 });
      }
      const saved = await query<JobRow>("SELECT * FROM jobs WHERE id = $1 AND user_id = $2", [id, user.id]);
      if (body.auto === true && typeof body.nextTarget === "string") after(() => warmAutoTarget(body.nextTarget));
      return NextResponse.json({ job: serializeJob(saved.rows[0]) }, { status: 202, headers });
    } catch (error) { return failure(error, `Could not import this ${label} sequence. Try again.`, label); } finally {
      timing.finish();
    }
  }

  async function PUT(request: Request) {
    try {
      assertSameOrigin(request);
      const user = await requireUser();
      const body = await jsonBody(request, 1024);
      if (typeof body?.runId !== "string" || !/^[a-f0-9]{64}$/.test(body.runId) || typeof body?.bad !== "boolean")
        throw new Response(`Choose a ${label} dataset to flag.`, { status: 422 });
      const search = rawArchiveQuery(provider, body.query, "selection");
      //resolve annotated labels by sequence
      const selected = provider === "noirlab" && /[#,=]/.test(search.target) ? body.runId : undefined;
      const listing = await browseRawArchive(provider, search, selected);
      const run = listing.runs.find(item => item.id === body.runId);
      if (!run) throw new Response(`This ${label} sequence changed. Search again.`, { status: 409 });
      await flagArchiveDataset(user.id, run, body.bad);
      return NextResponse.json({ badData: body.bad }, { headers });
    } catch (error) { return failure(error, "Could not save your flag. Try again.", label); }
  }

  return { GET, POST, PUT };
}
