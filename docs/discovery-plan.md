# Discovery work plan (shared)

A shared list of goals so parallel sessions can help without colliding. Anyone
may edit this file or any listed file. Before starting a workstream, put your
session name under **Owner**. Commit only your own paths (`git commit -- paths`)
and never revert another session's uncommitted work. Write questions and
findings under **Notes**.

Background: [How TESS planet candidates are found](../reports/How%20TESS%20planet%20candidates%20are%20found.md).
Pipelines already cover short-period, two-plus-transit signals on bright stars.
The open ground is wrongly rejected signals, one- and two-transit long periods,
extra planets in known systems, planets around eclipsing binaries and stale
candidate timing.

## Rules that apply to every workstream

- EXOTIC output is ground truth; never patch or redraw it.
- Every word on screen must be required and concise. No status lights or dots.
- Test every step: worker unittest, `npm test`, `npm run lint`, `npx tsc --noEmit`,
  and `npx next build` before any CSS-module change ships. Check the UI in a browser.
- Deploy with `scripts/manual-release.py` build → verify → deploy
  ([automatic-deployment.md](automatic-deployment.md)). Deploys wait for running
  reductions. Database changes, receiver changes and deleting observations need
  operator review.
- Only the public LCO archive is available; there is no LCO observing time.

## Workstreams

### 1. Second look review screen (retired)

- Removed on 28 October 2026 at the user's request, including its API and automatic
  admission/monitoring. Dips is the default TESS tab. Saved investigations remain;
  pending automatic TCE cases stop retrying. The notes below are historical.

- **Owner:** Clearable storage overview session (KTMAnimations).
- **Status:** live since `9c209de` (26 Oct 2026).
  - `ef70751` divides significances by a red-noise factor β.
  - `db09272` shows the star's known TOIs beside "Has TOI or planet".
- **Goal:** judge 18,000 rejected SPOC signals quickly, one per screen.
- **Files:** `services/worker/app/discovery/review_curve.py`, `second_look.py`
  (`after` cursor), `api.py`, `src/components/second-look-review.tsx`,
  `src/lib/review-curve.ts`, `second-look.tsx` and its CSS, `docs/second-look.md`.
- **Interface:** `GET second-look/signals/{id}/curve` returns `building`, `queued`,
  `failed` (with `error`) or `ready`. A ready curve has transit, odd, even,
  phase-0.5 and per-sector panels at SPOC's unchanged ephemeris.
  `GET second-look/signals?after=<id>` continues the queue past a signal.
- **Help wanted:**
  - Check folds on real signals. Sector-edge detrending hooks are visible on some
    stars.
  - The odd/even and phase-0.5 σ use formal errors, so red noise inflates them.
    Propose a time-correlated noise factor.
  - Review the keyboard flow.

### 2. Follow-up planner: stale timing and two-transit periods

- **Owner:** Clearable storage overview session.
- **Status:** live since `51dae7d`; ExoFOP ground light-curve counts since `933404b`,
  refreshed in the background since `d5cb6b9`. See [toi-followup.md](toi-followup.md).
  The module is `toi_followup.py`; the existing `followup.py` is the survey's
  fixed-ephemeris follow-up and is unrelated.
- **Next:** ExoFOP's ephemeris updates and per-upload timings are still unused.
  Single-transit TOIs (77 with no period) have no prediction.
- **Goal:** a ranked list of TOIs that small telescopes and Exoplanet Watch can
  usefully observe.
  - Candidates whose transit-time uncertainty now exceeds half the duration.
  - TOIs whose listed period is the gap between two transits: list the gap/n
    aliases still allowed by TESS coverage and stellar density.
  - Each with predicted windows in BJD_TDB ± 1σ.
- **Plan:** a read-only worker module built from the NASA TOI table, propagating
  timing as in [archive-checks.md](archive-checks.md); a Discover view. It does
  not change the investigation pipeline.
- **Help wanted:** ExoFOP ground-based timings, to exclude already-refreshed
  ephemerides. The archive TOI table omits them.

### 3. Extra planets in known systems

- **Owner:** Clearable storage overview session, as the "transit hunt" (from 26 Oct
  about 10:00 UTC). Module `services/worker/app/discovery/hunt.py`, doc `docs/hunt.md`.
  It runs single-dip, two-dip and three-or-more-dip searches with the known transits
  masked. Benchmark and method are in [hunt.md](hunt.md). It is shown in Discover →
  TESS → Dips.
- **Status:** live since `ab7d394`, running on the server since 26 Oct 10:52 UTC at about
  27 s per star (11,217 stars, about 3½ days). Results are versioned `hunt-3` since `e5ea877`:
  one group per dip, flagged groups ranked after clean ones, and binary-period harmonics hidden.
  `hunt-4` (26 Oct evening) flags variability troughs ("part of a wider dimming") and known
  planets off their catalogued ephemeris or at an aliased period. Detection is unchanged:
  the 1,877 `hunt-3` stars without dips stay searched, and the 3,057 with dips are searched
  again first (about 21 h). The review-list check that prompted it is in [hunt.md](hunt.md).
- **Help wanted:**
  - Review dips as they appear.
  - Compare the binaries campaign with mono-cbp once it is assessed.
  - Kostov 2025 binaries: added by tinsarfal in `edbba3a`.
- **Goal:** search TOI and planet hosts across all stitched sectors, with the
  known transits masked (`mask_known` exists in `science.py`). Report both
  periodic signals and single events.
- **Constraint:** must not change the blind survey's detector or its benchmarks.
- **What already covers part of this:**
  - The survey's iterative multi-signal search (latest 8 sectors, 0.5–15 d)
    already finds second signals on the hosts it visits.
  - Manual `POST jobs` with `mask_known` allows 4 sectors and P ≤ 30 d, with one
    active job and 12 per hour per account.
  - Neither reaches long periods or single events.
- **Proposed design:**
  - Run it as a job operation under the manager's existing queue and resource
    limits, not as a separate thread pool.
  - Up to 30 sectors per host.
  - BLS from 0.5 d to span/2, plus a box single-event search at 2–24 h durations
    on the residuals.
  - Reject events within 0.5 d of gaps or sector edges.
- **Benchmark first:** inject single and periodic transits into real host light
  curves and report recovery and false alarms per period and duration before
  showing results. Recover known extra planets in multi-planet TOI systems as a
  regression set.
- The Clearable session deliberately did not ship a per-star button: it would add
  little over the survey and clutter the UI.

### 4. Planets around eclipsing binaries

- **Owner:** tinsarfal (mono-cbp assessment; see [discovery-autonomy.md](discovery-autonomy.md)).
- **Goal:** mask both eclipses of catalogued TESS binaries (Prša 2022, Kostov
  2025), then search the residuals for single and irregular transits. Benchmark on
  TOI-1338 b and TIC 172900988 b.
- The Clearable session now runs a separate eclipsing-binary campaign in the hunt
  (TESS-EBs catalogue: eclipses masked, residual dips reviewed by people). It
  does not change the survey's binary handling or tinsarfal's mono-cbp assessment.
  Compare against mono-cbp when that assessment is ready.
- The October 26 extension adds 3,839 vetted Kostov Table 3 systems with two
  measured, separated eclipse windows. It retains the detector and existing
  masks, favors longer-period binaries with bounded short-period exploration,
  and records the small real-photon feasibility test in [hunt.md](hunt.md).
  Mono-cbp remains experimental; its global controls are still incomplete.

### 5. Autonomy, timing associations, reassessment, Rubin

- **Owner:** tinsarfal. See [discovery-autonomy.md](discovery-autonomy.md).
- **Status:** reference-review repair and coherent investigation checks implemented;
  see [the measured comparison](discovery-reference-repair.md). The skipped-review
  audit found 3,404 of 3,560 recent metadata-carrying searches outside the domain
  solely while supplemental products were present. Frozen 64 + 512 host reviews
  completed; no new planet established. Replacement review models and blind Rubin
  common-mode search failed development controls and remain disabled.
- The eight-target Rubin archive audit found no timing-qualified in-transit
  measurements: no coadd counterparts, sparse quality-filtered Source detections,
  and one explicitly truncated query. Production credential configuration is
  therefore not part of this release. Archive checks now retain reported
  measurement-error floors; investigation version 8 refreshes older decisions.
- **Queue repair:** use actual repaired scientific inputs instead of rebuilding
  an expired lineage parent. Cases waiting for details yield to retained-photon
  investigations in bounded admission batches. Repeated fits of one observed
  sequence share a work unit; aliases and phase-distinct signals stay separate.

### 6. UI clarity pass

- **Owner:** Clearable storage overview session.
- **Status:** done on 26 Oct with real production data, at desktop and phone widths
  (`801c289`):
  - Investigations name each source once.
  - Lowercase worker messages are capitalized.
  - `not_evaluated` reads Unresolved.
- **Still to check:** a signed-in click-through of production. The results lock
  needs the account password, which only the user can enter.
- **Goal:** click through Discover and Investigations signed in, at desktop and
  phone widths. Cut confusing or redundant text and fix anything broken.

## Notes

- History rewrite, 26 Oct 2026 about 12:10 UTC: the commits from `98c815f` onward were
  rewritten to remove a commit-message trailer. Contents, authors and dates are
  unchanged, but SHAs changed, including tinsarfal's five commits from that day.
  - A clone without local work: `git fetch && git reset --hard origin/main`.
  - With local work: `git fetch && git rebase origin/main`.
  - Do not merge the old history back.

- Live checks on the server: the worker token variable is `EXORELAY_WORKER_TOKEN`
  in `/etc/exoplanet-world/worker.env`.
- `/discovery/*` routes return 503 after each deploy while `DiscoveryManager.start`
  runs. On 27 Oct 05:37 UTC this took 7 min (it was 200–280 s before evidence
  compression). Read-only timing on live data, warm cache:
  - `ledger._reconcile`: about 160 s for 289k files. Most of it is reopening 28k
    compressed bundles in `result_documents` (two zip opens per result) and parsing
    result JSON.
  - The `completed_stages` pass: about 60 s. 24,725 complete jobs never set
    `stages_queued` when nothing is eligible, so their results are re-read on every
    start.
  - Reloading job records: 5 s.
  - Since `22b7451` the browser waits out this 503 and shows one status line.
    The restore itself is not faster yet. Options need an owner and operator
    review: serve reads from the previous ledger snapshot during the rebuild (WAL
    readers already see it), or skip the full rebuild after a clean stop.
- Release disk space, 27 Oct 05:55 UTC: the build stopped with 2.8 GiB free, under
  the 3 GiB it needs. With operator approval I removed a dead build workspace and the
  oldest dependency cache (1.4 GB) from `~ubuntu/.cache/exoplanet-world-native-build`,
  leaving 4.2 GiB free.
- Investigations and the survey stalled from 26 Oct about 22:00 until 27 Oct 08:31
  UTC (`3a02071` onward):
  - Details rebuilds are `local_only` and waited for paired computers that never
    connected. Eight queued rebuilds blocked the survey's active job and 523
    automatic investigations (`DetailsPending`). The server now claims a rebuild no
    helper has taken within `LOCAL_GRACE_SECONDS` (15 min).
  - astrocut 1.x TESScut files dropped the keywords transit-diffImage reads, so
    every source check reported "Source checks unavailable". `legacy_cutout`
    restores them. `INVESTIGATION_VERSION` 10 reassesses earlier reports once.
  - The Investigations list and detail no longer take the supervisor lock or
    restore evidence. Measured after the fix: list median 0.26 s (was up to 3.3 s);
    detail median 0.13 s and 12 KB (was up to 14 s and 829 KB).
  - Investigation maintenance runs every 5 s, not every second.
- Release archive size, 27 Oct 07:05 UTC: `13b8722` built to 104,860,130 bytes, over
  the receiver's reviewed 104,857,600-byte limit. Almost all of it is the frontend:
  the in-browser Python runtime (88 MB of `.whl.gz` and `python.zip`) and sharp's
  libvips (18 MB). Shrinking the Second look examples left about 60 KB of room, so
  any frontend growth will block every release. Raising the limit is a receiver
  change that needs operator review; the other option is to stop shipping the
  browser runtime inside the release. 27 Oct 14:54 UTC: `e2c87c3` (Dips guide
  examples, stored as evenly spaced points) built to 104,843,217 bytes, leaving
  14,383 bytes. Public files are packed twice (`public/` and `.native/web/public/`).
- Open performance issues:
  - The survey API sometimes takes 1–6 s.
  - Search detail loads a 677 KB payload.
  - Occasional transient storage waits (CapacityError) are now logged at warning
    level.
- Investigations backlog, 26 Oct about 09:10 UTC: 511 shared automatic
  investigations of survey candidates are queued behind a full details queue
  (`DetailsPending`).
  - These used to show "Waiting for storage" with a support link, and logged a
    warning on every 300 s retry.
  - They now show as Queued (`pause_reason='queue'`) and log once per wait, in
    `investigations.maintain`.
  - tinsarfal: check whether this backlog size is intended for the covariance
    alerts.
- After each deploy, the first `survey` request took 20 s on 26 Oct, while later
  requests took 0.3–0.7 s. Cold-cache cost in the survey listing; worth profiling.
- Fixed in tinsarfal's area, 26 Oct about 14:10 UTC (`ddc29d6`): `background_followup.schedule`
  and `recheck.schedule` let `QueueFull` escape.
  - Cause: `survey.advance` checks one queue limit, and `manager.create` lowers it while
    remote helpers reserve slots.
  - Effect: the uncaught error aborted maintenance passes ("Discovery queue maintenance
    failed") every few minutes.
  - Both now schedule nothing and keep the work due.
  - Separately, ledger `BEGIN IMMEDIATE` still sees occasional "database is locked"
    errors under load (not changed).
- For tinsarfal's autonomy (26 Oct evening): Second look `second-look-triage-5` adds two
  flags, "Binary star" (SIMBAD SB*/EB*) and "Community candidate" (ExoFOP CTOI at the
  period). Flagged signals are category 2, so automatic admissions reach them only through
  the exploration turn. The top untagged signal had been EBLM J1201-36, a published
  F+M eclipsing binary. Rates on matched TOIs are in [second-look.md](second-look.md).
- Investigations list (27 Oct): it opens on Yours (private investigations plus shared ones
  the account requested) with Automatic separate (`scope=mine|automatic`). This landed
  inside `c0c498b`, whose message describes only the cancellation change: that commit
  picked up the Clearable session's staged files from the shared git index. To avoid
  this, commit with explicit paths (`git commit -m … -- <paths>`) while others work.
- Rubin: the RSP token is not on the server yet. The user has to run the command
  themselves.
- Known planets in automatic investigations (27 Oct): TOI-261.01 (TIC 63898957, a confirmed
  planet) reached Ready for review as a "Known candidate".
  - Cause: `catalog_class` counted only matches with `identity_confirmed`, which also needs an
    explicit BJD_TDB label and published period errors. TOI and NASA archive rows have
    neither. So a signal whose 13 transits all fell within 6 minutes of TOI-261.01's
    ephemeris stayed `unresolved` and was admitted.
  - Scale: 166 of about 560 queued automatic investigations were confirmed planets or
    reported false positives, plus 23 finished ones. About 210 more are TOI candidates
    at the same ephemeris.
  - Fix (`catalog-class-2`): an `ephemeris_candidate` match, meaning every covered event
    overlaps at the same period, now identifies the catalogued object.
    `identity_confirmed` keeps its stricter meaning.
  - Records get `catalog_match`, the object's name. `investigations.reclassify` makes one
    pass per worker: it drops never-run automatic records for known planets and false
    positives, and requeues finished ones on saved evidence.
  - `survey.reclassify_entries` re-derives Survey's cached classes.
  - Automatic admission now takes signals that match no catalog before known candidates.
- Stale source hashes (27 Oct): a later stage can rewrite a search's `result-<tic>.json`
  in place. `create()` adopted new hashes only from newer jobs, so about 120 queued
  investigations failed three times with "evidence changed" and then showed "Checks could
  not finish". `create()` now also adopts a rewrite of the record's own source job. The
  restart's history rescan applies it.
- Release size (27 Oct): `1439bbc` built to 104,866,538 bytes, 8,938 over the receiver's
  104,857,600-byte limit, and was refused. `docs/screenshots` (unreferenced, about 38.6 KB
  compressed) is now `export-ignore`. `dc30cc4` built to 104,830,048 bytes, leaving 27,552
  bytes of room. Raising the limit needs operator review.
  On 27 Oct `f7c2698` built to 104,867,129 bytes and was refused again, so markdown docs
  (`docs/*.md`, about 185 KB compressed, read only from the repository) are now
  `export-ignore` too. The SQL migrations in `docs/migrations` still ship.
- Plain language (27 Oct): pages show worker findings through `src/lib/plain-findings.ts`;
  reports and exports keep the original wording. When adding a worker finding, add its
  plain form there. Each Discover tab and Investigations has a Terms list
  (`src/components/terms.tsx`).
- Investigations cleared (27 Oct, 19:03 UTC, at the user's request): all 442 shared
  records and their 511 runs, plus the user's 8 private ones (through the Delete
  endpoint). Other accounts' private investigations were left alone.
  - Processing was paused during the deletion. Two maintenance passes then failed on a
    record rewritten mid-deletion; that cleared on its own.
  - Automatic records come back, with the same IDs, as the post-restart history rescan
    revisits finished searches and Second look keeps selecting. They come back under
    `catalog-class-2`, so known planets and false positives are not recreated.
  - The user's Second look and Survey "Investigated" decisions were kept.
- Consensus (27 Oct, evening): every review screen and investigation opens with a "Known as"
  line in one vocabulary (`src/lib/consensus.ts`): confirmed planet, TESS or community
  candidate, false positive, catalogued eclipsing binary, or uncategorized with its source.
  - A star in the TESS eclipsing-binary catalogs at the signal's period or a simple
    multiple now counts as categorized (`catalog_policy.consensus`, class `binary`,
    `catalog-class-3`). Second look hides it (`second-look-triage-6`), automatic selection
    skips it, investigations report it, and Survey files it under Catalog matches.
  - TOI and CTOI candidates stay open questions, as the user asked.
  - The catalogs come from Dips' cached download, which is never fetched in a request or a
    Second look load.
- Decisions only beside the evidence (27 Oct, night): list rows on Second look, Survey and
  Dips offer Review, which opens the review screen, instead of Investigate, Dismiss or Keep.
  Undo after Investigate withdraws the investigation if it has no report yet
  (`investigations.withdraw`, `DELETE /investigations/{id}/request`).
- Investigations say what each unfinished one needs (27 Oct): the report's `science_state`
  is stored on the record and shown as "Failed a check", "Unclear which star" or "Needs
  more data", with a next step (`nextStep`, `outcomeText` in `src/lib/investigations.ts`).
- Storage (27 Oct): production evidence budget is 40 GiB with about 4.3 GiB used; the data
  disk is 23% full. Retention no longer expires a search that a queued investigation is
  waiting on, which only queued a rebuild of the same data.
- Failed survey searches (27 Oct): 1,228 had failed, 1,161 of them on temporary archive
  errors ("Retry shortly"), and nothing retried them before the next full sweep. The
  survey now retries one such search a minute, a day after it failed, at most three
  times (`survey._retry_transient`, `ledger.transient_failure`).
- Detail rebuilds (27 Oct): 259 of 908 had failed, 248 of them on 26 Oct archive errors. Opening
  the page again now retries such a rebuild (`retention.temporary_failure`). A queued rebuild
  says "Details queued"; the server runs it after 15 minutes if no computer takes it.
- Detail cache (27 Oct): the fixed 2 GiB, 24-hour detail cache made follow-up stages rebuild
  the same searches again and again (427 rebuilds of 275 searches in 12 hours), so no new
  star was searched for 12 hours. It now keeps details 7 days within a quarter of the
  evidence budget (10 GiB in production) and expires screened-out searches first.
- New stars keep queue places (27 Oct, late): with 450 follow-up requests waiting, follow-up
  work held all 12 queue places and no new star was searched for 25 hours. Without a
  connected computer, follow-up work now fills 12 minus one place per server worker; the
  cap stays 12. Guide example plots stay at least 260px wide (one a row beside the review),
  and tab bars wrap instead of running off phone screens.
- Investigations can reach Ready (27 Oct, night): none of 13 reports cleared every nearby star,
  because only ZTF or Rubin photometry could. The TESS difference-image position now
  clears stars over 3σ from it (σ: propagated pixel errors plus 0.2 pixel; fit quality
  ≥ 0.3; proper motions applied). Failed transit checks skip image and archive checks, as
  LEO-Vetter does. Cutouts are measured and deleted, which fits the 195 MiB 55-day sectors
  97 and 98. `INVESTIGATION_VERSION` 11 reassesses the 19 finished reports once.
