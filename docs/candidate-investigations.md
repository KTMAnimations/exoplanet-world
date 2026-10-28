# TOI candidate investigations

LCO results marked **TESS candidate** and TOI observation parameter forms link to
**Investigate candidate** in Discover. **Discover → TESS → Investigations** has an
**Investigate a TOI** form. Enter an exact TOI or a TIC; a host with several current
candidates requires choosing the exact `.NN` designation. A completed EXOTIC
reduction or Discovery search is not required.

The server resolves NASA's TOI catalog and accepts current PC/APC entries. A
client cannot supply scientific parameters. Confirmed and rejected entries do not
start this candidate workflow. Lookup failures remain errors rather than an empty
candidate list. LCO compound OBJECT names must resolve consistently through the
packaged host catalog.

## Measurements and limits

The investigation retains the exact NASA row, query, lookup time and canonical
SHA-256. It measures public TESS light curves at the published period, epoch and
duration, without a blind period search. The initial report uses at most the two
latest available sectors, with one pipeline per sector under the existing
SPOC/TESS-SPOC/QLP selection rules. It lists measured and unexamined sectors.

The pipeline retains native cadences and source product hashes, masks predicted
transits during the existing two-day detrending, and runs the existing LEO flux
and image source checks. Missing stellar properties remain missing; there are no
substituted stellar priors or EXOTIC geometry. Published period and epoch errors
are propagated to the measured sectors assuming zero covariance, with that
assumption recorded. Unknown timing errors are not treated as zero. Timing that
cannot bound the transit window prevents a Ready for review result.

A report may retain useful photometry or source measurements while other checks
are incomplete. Missing ephemerides, unavailable public data, missing stellar
properties and external service outages each have an explicit reason. Partial
downloads remain incomplete and retryable. The exported report works even if no
photometry could be measured.

Completed investigation exports also include `dossier.md`, `dossier.json` and
available prior reports with SHA-256 identities. These preserve the current
checks, source inputs, event measurements, joint period alternatives, observing
opportunities and independent unresolved questions. Prior attempts are scoped
to the same source/TIC/rank, and an earlier pass never resolves a current gap.
Older completed reports gain these handoffs on export without repeating their
scientific measurements. This is evidence assembly, not planetary validation.

These are measurements of a published candidate, not independent detections or
planet confirmation. Matching the period of a different planet cannot change the
selected TOI's identity. RAVEN inference remains disabled; its existing
applicability check and reproducible handoff are retained. QLP inputs do not
satisfy the released RAVEN model's data requirements.

## Known objects

A signal whose covered transits all fall on a catalogued object's ephemeris at the same
period is that object. This holds even without an explicit BJD_TDB label or published
period errors, which TOI and NASA archive rows lack. A confirmed planet or reported
false positive is reported as such and never admitted automatically. So is a star the
TESS eclipsing-binary catalogs list at the signal's period or ½, 2 or 3 times it, unless a
planet or candidate catalog names the signal (`catalog_policy.consensus`): that signal is
already categorized. A binary at another period leaves the signal open; it could be a
third body, and Dips searches binaries for those. A TOI candidate is
named, and automatic signals that match no catalog are investigated first. A shared
period with transits at other times identifies nothing.

The list's Already known as column names that object. Its Queue tab numbers queued
investigations in the order they will start, following the admission rules: requested
ones first, then automatic signals no catalog lists, then known candidates, then reruns
that only name a known planet or false positive, with every fourth automatic turn going
to the oldest. Investigations waiting on a retry time or a
details rebuild get a number once they can start.

Server scheduling gives every other turn to investigations or their missing
light-curve inputs. Other stages retain bounded turns, including new searches.
Up to the existing server worker count can be admitted at once; this does not
increase the CPU or memory pool. Clicking Investigate on an automatically selected
signal promotes it into requested work without duplicating its investigation.
Browser contributors and paired helpers take missing investigation light curves
before other rebuilds and new targets. The server verifies browser contributions
and performs the investigation's image and archive checks.

## Persistence and privacy

Each account gets a separate candidate investigation. Repeated starts reopen the
same investigation, adding an owned observation link when provided, rather than
starting duplicate work. Website observation links require account ownership.
The desktop helper opens the website and does not send a local-only observation
ID to the server.

Investigations use the existing bounded queue, storage limits and global
Play/Pause control. Observation processing takes priority. An unavailable catalog
can schedule a later retry while the latest completed report remains visible.
Retrying retains unchanged measured cadences and completed image evidence;
incomplete input downloads are tried again. The initial published ephemeris is an
immutable source snapshot, not a continuously updated forecast.

Second look has been retired. Its automatic TCE admissions and monitoring have
stopped; saved investigations and reports remain accessible. Pending automatic
TCE cases no longer retry, while an explicit Retry resumes a case as requested
work. Qualified covariance review alerts and intact two-event monitoring cases
can advance to investigation;
catalog outages do not prevent gathering other evidence. Each report separates
execution status from flagged, source-unresolved, awaiting-data, supported and
previously-reported scientific states. None establishes planet confirmation or
verified novelty. Available follow-up opportunities include epoch/period
covariance, a three-sigma transit window and an explicit depth-precision target.
They do not include site visibility or authorize telescope purchases.

The [reference review repair](discovery-reference-repair.md) restores the frozen
review when supplemental sectors are present, gives each new timing its own
complete flux assessment, and routes repeated fits of one observed event
sequence through one automatic investigation. Follow-up uses each hypothesis's
actual input coverage. Joint fits preserve identifiable timing when another
sector has no transit, and source images use measured deficits at that timing.

**Remove** hides an investigation with Undo. **Delete** on a private candidate
investigation asks for confirmation, stops its numerical work and removes its
private attempts, reports, saved source links and workspace record. An interrupted
cleanup can be retried and cannot restart processing. Original LCO observations,
Discovery searches, other accounts' records and shared public cache/evidence are
retained. Shared survey investigations support Remove/Undo only. No production
data is deleted by deploying this feature.
