# LCO reduction and submission audit

Reviewed 2026-10-20 against EXOTIC 4.3.1 and AAVSO's current account forms.
This covers import, calibration, frame selection, catalog lookup, photometry,
result packaging, account setup, upload and receipt reconciliation.

## Findings and changes

| Stage | Finding and behavior | Verification |
| --- | --- | --- |
| Import | A transient failure late in a long download discarded the unpublished import. The current file now has three bounded attempts, with cancellation during waits and no omitted frames. | Transport interruption/recovery and atomic publication tests. |
| Source integrity | Native imports retain original compressed SCI/BPM/ERR files, verify exact membership, sizes and hashes, and avoid repeating BANZAI calibration. No full-night decoded copy is needed. | Existing checksum, mask, calibration, lazy-input and storage-admission regressions. |
| Historical QHY timing | LCO documents incorrect metadata/exposures for some early sub-0.1-second requests. Those ambiguous historical requests stop at import with a specific reason. | Short-request rejection and ordinary-exposure acceptance tests. |
| Reference initialization | A masked pixel anywhere in a centroid window could reject every target image, then cause an empty-list IndexError. Finite-only Gaussian fitting now accepts masked wings with an intact central area. The native chronological search passes unusable leading targets. | Pinned EXOTIC source-loop tests, synthetic truth/noise checks, actual archived QHY pixels. |
| Comparison initialization | One unusable starting comparison could stop otherwise valid photometry. Starting candidates are checked before array allocation; usable selected candidates remain for EXOTIC's optimization. | Native initial-loop regression with good/bad comparisons and unchanged source pixels. |
| Candidate fitting | A comparison/aperture trial with fewer than two timestamps crashed EXOTIC's cadence calculation after earlier trials fitted successfully. Skip candidates with undefined cadence, check for an absent fit before reading its score, and report an explicit review action if every candidate is unusable. | Actual pinned NaN-cadence reproduction, native selection-loop regressions, and bit-identical valid least-squares results. |
| Catalog | The pipeline validates NASA identities, falls back to NASA's own PS export and can reuse the job's previously verified EXOTIC parameter selection during an outage. It does not fabricate missing parameters. | Existing catalog, identity and saved-selection tests. |
| Result packaging | Filter refits retain FOV assets; packages publish atomically and must contain current fitted output. | Existing refit, artifact recovery and package regressions. |
| Equipment | QHY600/DeltaRho 350 lacked an automatic AAVSO profile. Documented site/camera profiles now include cropped images without mistaking their crop size for physical detector size. | Actual QHY metadata and browser fixtures with existing MuSCAT equipment. |
| AAVSO forms | Decimal altitude and a 49-character camera description failed portal validation. Whole-metre portal altitude and camera/equipment labels within 45 characters prevent these errors. Long configuration identities remain complete in notes. | Browser fixtures reproduce HTML numeric steps and the camera's server-only length restriction. |
| Site reuse | Generic site names could collide across telescopes at the same observatory. New names include telescope ID; reuse still verifies coordinates/elevation. | Existing different-coordinate site preserved while QHY site is created/reused. |
| Receipt checks | Bounded/failed searches could incorrectly mean “no duplicate.” Date-scoped searches now distinguish complete absence from incomplete checks, retry transient GET failures and verify exact original report bytes. Upload POSTs never retry automatically. | Pagination limits, maintenance HTML, bad ZIPs, transient/persistent errors, observer checks and byte-match regressions. |
| Support | Persistent reduction/submission problems link directly to support with run URL and stage. | URL construction regression and production web build. |

## Reproduction with archived HAT-P-32 data

The 2022-12-14 Haleakala QHY sequence has 120 retained images. All target centroid
windows contain a masked wing pixel; 50 target central 5×5 areas also contain
BANZAI saturation flags. The fourth image is the first with an intact central
area. On that original image the adapted fitter recovers a finite target and all
ten selected comparisons while preserving the exact source/masked arrays.
The target produces finite positive flux in all 380 native aperture trials on
that image; every comparison has usable trials as well.

This establishes recovery of initialization, not a completed transit reduction or
a certification of the remaining 70 measurements. No live observation, original
report or external scientific submission was changed during this replay.

A subsequent failed run exposed the candidate-fitting edge case above after
photometry had completed. Its earlier initialization audit did not cover that
later fitting stage. The candidate guard preserves EXOTIC's accepted fits and
ranking; it does not fill masked measurements or guarantee usable transit coverage.
Each attempt records skipped cadence candidates privately in `fit-trials.json`.

Fully finite windows are bit-identical to native EXOTIC fits. Masked-wing fitting
is a documented extension using the native Gaussian and bounds; fitted centers
must retain an intact 5×5 core. Synthetic asymmetric-mask tests include noise and
reject movement onto a masked core. The fit's use and rejected measurements are
recorded privately in `photometry-review.json`, with a method note in the report.
Saturated/missing cores are not interpolated into measurements.

## Automatic equipment coverage

| Family | Automatic setup | Limits |
| --- | --- | --- |
| MuSCAT3/4 | Documented OGG/COJ 2m0a camera/channel combinations | Narrow bands must match documented fitted wavelength bounds. |
| Sinistro | Documented camera IDs on 1m0 telescopes | Header binning/scale and reviewed site must match the profile. |
| QHY600 / DeltaRho 350 | Documented sqXX family on 0m4 telescopes, including new/relocated cameras and historical OGG prototype | Original FITS identity, scale and binning must match; cropped images retain the physical 9576×6388 sensor, 3.76 µm pitch and 350 mm aperture. |
| Other historical LCO cameras | Package download for manual AAVSO setup | Unknown hardware is not assigned guessed specifications. |

## Limits requiring review

- Source images remain limited to 4096² pixels. Uncropped QHY600 images exceed
  that limit; supported crops/bins fit it. Large nights still need available disk
  and RAM; runtime originals and results are never deleted to admit another job.
- EXOTIC's photometry/noise model remains in use. Original BANZAI ERR maps are
  retained but are not substituted as per-pixel EXOTIC fitting weights.
- The current normalized midpoint uses DATE-OBS plus half the recorded exposure.
  It does not apply a new QHY rolling-shutter row correction. Historical UTSTART
  is known to be wrong for some dates; a precision timing analysis must verify
  the exposure's timestamp convention before applying a correction.
- The noninteractive EXOTIC FITS entry requires 1–10 starting comparison stars.
  It may later prefer an internal no-comparison fit. If no selected comparison
  can initialize, the user must review the star selection.
- Valid input cannot guarantee a measurable transit or a successful posterior
  fit. Unusable source data, persistent provider outages and interactive AAVSO
  checks need a clear recovery action; they must not be hidden as successful runs.
- A new reduction is not an external submission. The existing review, account
  ownership and explicit submission consent remain required. Ambiguous upload
  outcomes require receipt reconciliation before another upload.

## Browsing public hosts

The LCO chooser keeps a persistent index of verified public level-91 EXPOSE
observations, without a host-count cap or a fixed set of name families. It checks
case-insensitive exact source OBJECT names from NASA's confirmed transiting-host and TESS TOI tables, including
safe formatting variants and unambiguous TIC aliases. TOI PC/APC entries are
labelled **TESS candidate**; CP/KP entries are confirmed. False positives and
false alarms are excluded. Confirmed hosts require at least one planet with NASA's
`tran_flag=1`; legacy unfiltered catalogues are ignored. Public imaging is not evidence that a transit was
observed. Selecting a host opens the ordinary, scoped archive search; sequence
completeness and import validation still apply.

The bundled identity/disposition catalogue is services/worker/app/lco-hosts.json;
regenerate it with python3 scripts/refresh-lco-host-catalog.py. The worker also
tries to update NASA metadata daily when indexing runs. Failed updates retain the
last valid snapshot. LCO matches, negative lookups, alias progress and request
usage are saved under the private work root in lco-host-index.json. No FITS
downloads, signed URLs, observer details or runtime observations are saved there.
Normal successful LCO searches also contribute verified public metadata.

Recent public-frame samples (up to 100 anonymous / 1,000 authenticated frames for each of 15 common prefixes)
also add verified matches, including new TOIs, while exact checks backfill older
hosts. Samples never evict saved matches and do not define the catalogue's scope.
Their requests share the same persisted allowance as exact checks.

Discovery also walks persistent date windows across years starting in 2013.
It visits coarse windows across name families and years first, then subdivides
full windows and pages busy weeks until a genuinely short page is reached.
The cursor survives restarts and shares the same allowance. This avoids spending
all discovery requests on the newest target. Newly observed metadata schedules
full night counts before any dataset is offered for import. The index resolves
combined source labels such as `TIC 137906197.01 (TOI 1768.01)` only when both NASA
identities agree. It retains the original OBJECT label for source/FITS validation
and separately backfills each observed spelling of a host.

Indexing starts lazily when an authorized user opens the chooser, runs outside
the reduction queue, and coalesces concurrent refreshes. Metadata checks are
limited to 600 anonymous / 30,000 authenticated in a rolling 24 hours with usage saved
before each call; the rest of LCO's account or anonymous allowance remains available for
search/import. Each pass allocates requests to broad discovery, up to four queued
dataset counts (two at a time), one observing-history page and one exact-name
lookup. Unchecked hosts take priority within those exact lookups, with name families and confirmed/
candidate systems interleaved; verified entries are eligible for recheck after
seven days. Coverage grows gradually over multiple days. A negative first
spelling is not a completed host check until its aliases have been tried.
Outages retain matches and retry after five minutes. The browser polls during
indexing and periodically thereafter; Refresh starts due checks without
resetting the daily allowance or rechecking fresh hosts.

The chooser shows hosts searched at least once, NASA catalogue date and index
update time; aliases may still be pending even after a host has been searched.
Newest observation first is the default; users can select host-name A–Z,
filter confirmed hosts/candidates, and show every indexed match. The observed
night is from verified source metadata; it is not a guarantee of the latest
night under every possible alias. Website and local helper retain their LCO
access gates. Search by name remains available while the index is incomplete.

### Authenticated archive indexing

The worker accepts `EXORELAY_LCO_API_TOKEN_FILE`, pointing to a private text
file containing only an LCO Observation Portal API token, or
`EXORELAY_LCO_API_TOKEN` in its private service environment. The file takes
precedence. Neither the token nor its path is returned by an API or stored in
the host index. Credentials are sent only in the Authorization header to the
fixed archive API; redirects are disabled. An unreadable file or rejected token
produces an error and does not silently retry with anonymous access.

Obtain the token from the account's Profile in https://observe.lco.global/.
Keep it outside the repository and release archive. On the native server, the
worker environment may reference an operator-managed private file, for example:

```text
EXORELAY_LCO_API_TOKEN_FILE=/etc/exoplanet-world/lco-api-token
```

The file must be readable by the worker service account; keep its permissions
restricted. Restart the worker through the normal idle-safe release/configuration
process after configuring the environment. Normal code deployment does not
install a token or modify private service settings. A browser sign-in to LCO does
not authenticate this server process.

With credentials configured, background metadata pages and import revalidation
use up to 1,000 rows and the index allows 30,000 requests per rolling day,
reserving capacity within LCO's documented 50,000 authenticated allowance. Without
credentials it retains 100-row pages and the 600-request background allowance.
Changing authentication mode or restarting does not discard the saved request
ledger. Interactive browser page offsets retain their original 100-row size.
The index reports only `credential_configured` and the daily/remaining budget;
configuration is not proof that LCO accepted the token.

Authenticated metadata may include the account's proprietary observations.
The existing public-date, image-level, exposure, source-identity and instrument
checks still run before indexing any frame. Those observations are not published
in the shared chooser.

## Direct dataset browsing

LCO opens on **Observing datasets**, with Import actions and fully counted
frame totals. The optional **Browse hosts** view keeps catalogue/name discovery
available. Catalogue host counts are not counts of planets with usable transits.

Each verified public frame queues a metadata check pinned to observing night,
source target spelling, camera, filter, site and telescope. The night grouping
combines separate LCO requests at the same exposure setting, preserving every
original frame and its request ID. Different nights, sites, cameras, filters and
exposure settings remain separate.
The ordinary archive paginator counts every page, ignores estimated totals,
deduplicates frame IDs, and preserves separate exposure settings. These checks use
the same persisted rolling request allowance and run outside the reduction queue,
with at most two dataset checks at a time between batches of host checks.
A persisted host-history offset also scans older observing nights, so a recent
short run cannot permanently hide useful older data. Nights wholly contained in
a recent, discovery or host-history metadata page are counted directly, reusing
the rows already fetched. Page and date-window boundary nights get a separate scoped
lookup. New frames invalidate known old totals until the full count catches up.
The cache contains only whitelisted public run metadata, never signed URLs,
filenames, image arrays or user history.

Only complete calibrated streams with at least five science frames appear in
the default list. A partial page is not a total or proof of too few frames.
Pending runs stay pending; fully counted short runs are excluded. Data quality,
calibration provenance, transit coverage and successful fitting are not guaranteed
by a metadata check. Import still revalidates the selected ID and scoped query,
downloads/verifies originals and performs the existing duplicate-submission check.

Bad-data flags are private to an account and an observing dataset: night, target,
telescope, camera, exposure, filter and LCO dataset scope. Nightly datasets retain their component request IDs;
older request-specific flags still block a merged dataset containing that data.
Undo on that night clears its component flags, preserving flags for other nights.
They do not blacklist a planet
or affect another account. The default dataset list hides the user's flagged
runs; **Show datasets I flagged as bad** exposes them for undo. The local helper
accepts the same PUT action, preserves stable dataset flags when frame IDs/counts
change, and retains legacy ID flags as a fallback.

## Primary references

- [LCO QHY600 / DeltaRho 350 hardware](https://lco.global/observatory/instruments/qhy600-delta-rho-350/)
- [LCO archive instrument identity convention](https://lco.global/documentation/archive-documentation/)
- [Current camera deployments, including CPT sq45](https://lco.global/observatory/status/)
- [LCO QHY timing/exposure issue log](https://lco.global/observatory/instruments/qhy600-delta-rho-350/lco-qhy600-log-of-past-issues/)
- [LCO QHY deployment and detector paper](https://arxiv.org/html/2405.10408v1)
- [BANZAI processing and extensions](https://lco.global/documentation/data/BANZAIpipeline/)
- [BANZAI saturation mask definition](https://github.com/LCOGT/banzai/blob/main/banzai/bpm.py)
- [MuSCAT instruments](https://lco.global/observatory/instruments/muscat/)
- [Sinistro instruments](https://lco.global/observatory/instruments/sinistro/)
- [LCO filters](https://lco.global/observatory/instruments/filters/)

Sanitized AAVSO browser fixtures reflect inspected live forms. Tests never upload
to AAVSO or modify a real account. Deploy committed main through the
[native release command](automatic-deployment.md).
