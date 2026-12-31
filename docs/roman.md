# Roman discovery searches

The private [Roman workspace](https://exoplanet.world/roman) requires a separate password. Open the address directly, enter the workspace password, then sign in to use your account’s searches. Public menus omit this workspace. Access expires after 30 minutes. Use **Lock workspace** when leaving a shared computer. Signing out also clears access. Each account retains its own search history.

The [local CLI](roman-cli.md) offers the same core algorithms, larger inputs, explicit column mapping, configurable fits, offline replay and [multi-field campaigns](roman-campaign.md).

For the first high-cadence observations, see the [release guide](roman-release.md) for timelines, download budgets and a first-day search procedure. The local tools can [select objects from Parquet tables](roman-subset.md), [combine observing windows](roman-combine.md), [test sensitivity on measured backgrounds](roman-sensitivity.md) and [plan ground-based observations](roman-windows.md).

## Review searches

**My searches** opens the latest results. Use the **Unreviewed** count to go directly to signals that still need a decision. A finished search without detections opens all sources. After saving a decision in **All signals** or **Unreviewed**, **Next unreviewed signal** opens the first remaining match in that revision. **Search controls** groups pause, refresh and stop actions for active searches.

[New search](https://exoplanet.world/roman/new) starts with the **WFI archive** and program 1420. Choose **Upload light curves** for a CSV. **Test tools** on the workspace home page holds the two-event simulation, injection and recovery tests and their saved runs.

## Program 1420 production watch

The [Roman workspace](https://exoplanet.world/roman) shows archive check times, exposures, stars searched and signals for images and catalogs separately. A dash in the signal column means no stars have been searched. When evidence is available, the first two signals in review order from each product link directly to light curves and evidence files. Select a product to see it first in the [full watch](https://exoplanet.world/roman/watch). Paging through results holds the revision fixed until you choose **Show latest**. The workspace password grants read-only access to the two shared survey runs. The watch has no personal account, email, push subscription or external notification destination. Closing the browser or locking the page leaves the worker running.

The worker checks for public F146 detector products again 60 seconds after each successful cycle. Allow for other queued work, archive latency, retries and the time to download and analyze new data. Until each watch has a pointing, it examines up to 128 recent file sets across all detectors. It tries a detector with the most entries, rotating on subsequent checks when the required product is missing. It verifies the exact data level and pins the best sampled pointing in the first usable batch. Future cycles use that position, the same detector and a persistent star roster. The two products may select different fields.

Each watch searches both transits and microlensing for up to 1,000 stars in the latest 14 days of released observations. The calibrated image watch uses recovered ramps and up to 200 L2 files. The detector catalog watch uses up to 2,000 individual catalogs when available. This is targeted coverage. A large release can exceed the window, and other filters, pointings, dedicated survey light curves and older backfills require separate searches. A single exposure can be measured well before enough samples are available to fit an event. Review the coverage warnings and the 4 GiB per-run limit. The result list puts rising events and nearby lens anomalies first, followed by supported short lenses and recurring transit signals. No score confirms a planet.

For operator setup, run `python -B -m app.roman.release_watch /absolute/worker/root` as the worker service user from the deployed services/worker directory, using its Python environment. Repeating the command returns the same IDs without restarting stopped watches. The worker retains its registration under `.roman`. The web service uses its private `account-settings/roman-watch.json` when present. If that file is absent, it reads the existing registration directly from the authenticated worker. Keep both registrations out of version control. Existing pause, resume, refresh and stop-watch operations on the registered workspace control the runs. The ordinary account watch remains hourly.

When the website and the watch run on separate hosts, set `publishStatus` to `true` in the watch host's private `account-settings/roman-watch.json` and restart the web service through the normal release. Both web services must use the same site signing secret. The watch host sends only state, progress, counts and check times to Exoplanet World every 20 seconds. The receiving site requires the workspace password to read these values and drops reports after 75 seconds. Individual results and evidence stay on the watch host. Remove the flag to stop publishing. Local watch registrations take precedence.

## Start with commissioning data

1. In **New search**, open **Program** and select the **1054 · Commissioning field 3** preset. Leave **Source catalogs** selected. The default roster covers 1,000 stars on WFI06 in F146. **Check availability** queries [MAST](https://mast.stsci.edu/search/ui/#/roman_wfi) for product count, observation span and transfer size without downloading exposures. It does not reserve those data. Starting the search queries again and freezes its own selection.
2. Choose **Start search**. A direct link opens the results as measurements arrive. The worker retains partial results during interruption. Only a finished revision describes a completed search. Review missing products, failed fits and the [sampling summary](roman-coverage.md). Check flagged exposures before interpreting a source change. Use **All results** to inspect targets with no detected signal.
3. Open a signal and inspect the flux, uncertainties, residuals, aliases, flags and coverage. **Check catalogs** uses public services and sends the sky position. If an unambiguous VIRAC2 association exists, **Check VIRAC2 epochs** can retrieve historical infrared photometry. For one eligible known bulge eclipsing binary, [**Check OGLE-IV**](roman-ogle.md) compares the Roman measurements with the optical eclipse phase. The **Source positions** chart shows neighbors, reported objects and available offsets of changing light. Multiple records can describe the same star.
4. **Image check** can remeasure the original signal at the same times on Level 2 (L2) calibrated images. This tests source assignment and extraction. The two reductions reuse the same exposures. A fit lacking a baseline can sometimes locate a partial change but cannot measure its full amplitude.
5. Compare suspect signals against alternate aperture sizes and the uniform ramp reduction where available. The latter adds DUMO to the primary count rate on the same detector reads. It retains the original errors as proxies. This tests sensitivity to processing choices.
6. Record a decision and notes. **Download evidence** saves the specific result, usable and rejected data, plots, models, diagnostics, current review, relevant catalog snapshots and reproduction instructions. **Download search** saves the roster, all results, configuration, sampling statistics and archive provenance for the selected revision. Keep the files private pending review.

In the 29 December 2026 rehearsal the 11 planned visits returned 35 public products at each level across 10 visits. For this detector and selection the catalog download was about 453 MB and the images totaled 7.81 GB. The first and last exposure midpoints were about 5.22 hours apart. The short sequence cannot establish multi-day recurrence. The roster is a deliberately selected commissioning subset from [Terry et al.](https://doi.org/10.5281/zenodo.24993197), with zero-based row numbers as identifiers. Those numbers have no universal meaning across releases.

## Set up a survey search

Select **WFI archive** and program **1420**. The [schedule](https://roman-docs.stsci.edu/roman-community-defined-surveys/roman-observations-in-the-first-two-years-of-science-operations) lists the first high-cadence season for 12 February through 24 April 2027. These are observing dates. STScI normally expects [prompt L2 images](https://roman-docs.stsci.edu/data-handbook/wfi-data-levels-and-products/prompt-products) within 48 hours of receiving all required inputs. [IPAC plans](https://roman-docs.ipac.caltech.edu/data-handbook/roman-wfi-data-pipelines/galactic-bulge-survey-pipelines) to build the first reference catalog during the first 30 days, then process that backlog. Actual public availability can lag both milestones. Check inventory again before transfer.

The web archive form starts with **Level 2 images**. Use `--product image` explicitly on the CLI. The smaller detector-level source catalogs used in the rehearsal are separate from the dedicated [MSOS time series](https://roman-docs.ipac.caltech.edu/data-handbook/roman-wfi-data-pipelines/galactic-bulge-survey-pipelines/msos-photometry-pipelines). A search using a missing product type will wait or report no coverage. For short events use the unaveraged measurements when available. Review the new schema and calibration before using them.

**Check availability** can take several minutes. The page reports progress, and **Stop check** cancels the inventory without starting a search. For interleaved observations use **Choose a pointing** to fill the sky coordinates of one detector group and check availability again. The updated count uses MAST footprint containment. The group counts from the first query are approximate and can be capped. A roster alone does not filter the archive. With six fields at an idealized 12-minute cadence, one day can mean roughly 720 F146 exposures per detector across the fields, versus roughly 120 for a single sky position. The actual cadence, gaps and dither coverage matter.

- Start with one detector, filter and pointing. Select a UTC interval, with end excluded, or exact 19-digit visit IDs. A sky position filters exposures by footprint. To measure particular stars, upload a roster with stable IDs and ICRS coordinates. Check the actual pointing and orientation each season. Without a roster the selection depends on the first useful data and can miss sources initially too faint to detect.
- Compare L2 images with per-exposure catalogs when available. The latter are individual epoch detections subject to blending and changing source labels. The image path works without a prior catalog. For future mission light-curve products check the delivered schema, flags, exposure metadata, zero point and time convention before using the [table importer](roman-ingestion.md).
- The hosted service accepts up to 1,000 sources per run and either 2,000 catalogs or 200 images. Dated intervals can span at most 14 days. Increasing the source count for a fixed selection does not change its download size. For long baselines or dense fields, use the local CLI close to the data. Its campaign command inventories unique products first and requires an explicit byte budget for execution.
- **Check hourly** is optional for dated program 1420 searches. Each check follows public exposure dates for a sliding interval of the chosen length. The exposure cap still applies. If a window exceeds the cap, coverage is incomplete. A new or revised selection starts a separate revision. Unchanged searches retain their result IDs. Late releases falling outside the active window require a separate historical query. Use **Check for new data** to refresh on demand. CLI watches advance one due cycle per explicit invocation.
- New measurements can test frozen forecasts from the preceding completed revision. Check the reported time system, depth or flux normalization, and observed cycles before interpreting a test. Separate campaign fields and separate run IDs do not share predictions. Use **Test predictions on later observations** for a later CSV. After a measured transit test, **Refine period and epoch** computes a separate joint solution. It does not change the original forecast or its test.

## Find earlier or additional observations

Open an observed result with sky coordinates and choose **Find WFI visits**. This sends the fixed position to MAST. The site checks the latest 500 public and nonpublic detector records and lists public matches by program, detector and filter. Use **Before UTC date** for earlier observations. The [sky history CLI](roman-sky.md) supports exact time bounds and larger searches.

1. Pick a group and review the dates, count of raw-only records and overlap with this run. Choose **Exclude exposures in this search** to retain only exact detector IDs absent from the original revision's archive manifest. A sample with no manifest, including a CSV upload, cannot establish independence from its file names.
2. Choose a product and cap. **Check selected visits** resolves the exact detector IDs at the same position. This can produce fewer files than the number of records. Review the estimated size and missing or truncated products.
3. **Measure this source** creates a private, separate search for that source. It preserves the source ID, coordinates, available host and proper motion information, and a link to the original result. The results list includes null measurements. It uses the default search settings. A star may have moved relative to the fixed footprint, and a detector hit can land on unusable pixels.
4. Compare the data at the same filter and calibration. Use the search and evidence ZIPs to check overlap by exposure ID. Different exposures can still share systematic errors. Test later observations against unmodified predictions before jointly fitting the data.

## Interpret the output

To test the [influence of flagged exposures](roman-coverage.md#when-a-few-exposures-dominate-the-fit), open **Sampling and scatter** in a completed WFI search. Inspect or download the flagged IDs. If at least 12 exposures would remain, open **Compare without flagged exposures** and check the transfer size before selecting **Start comparison**. The server downloads the exact retained product revisions with checksum verification and measures the same stars in a separate search. The original results remain available, including a direct link to the original star from each comparison result. This is a sensitivity check using overlapping data. It cannot establish independent confirmation.

The web action requires a completed revision with no failed sources and the full recorded list of flags. Older searches may have only a partial example list. Repeating the action opens the existing comparison. It has no hourly watch, refresh or automatic catalog queries. Resume it to retry a failed transfer. If MAST changed the file bytes, start a fresh original search. A comparison cannot itself start another comparison.

For a WFI search with flagged exposures, the [local refit command](roman-combine.md#test-sensitivity-to-specific-exposures) accepts a full search ZIP and an explicit list of dataset IDs. It records what changed, checks the original product hashes and compares the search results. Keep the full run alongside each refit.

A search result is a hypothesis. S/N ranks observations within a model. It cannot supply a planet probability, an event mass or an assessment of discovery priority. Catalog matches and automated dispositions guide review, and never remove a detection. The current thresholds and fits have not been calibrated against the complete survey population.

| Scientific question | Evidence and limitations |
| --- | --- |
| Can these measurements show repeated events? | [Coverage and precision](roman-coverage.md) reports valid points, adjacent scatter, measured two-hour scatter and the fraction of sampled phases covering at least two or three complete events. Missing estimates are left blank. |
| Is it a transit? | [Transit search](roman-transits.md) covers periodic and single dips, timing, physical and empirical models, aliases, block shuffles and prediction tests. Check the [sensitivity to eclipses](roman-eclipse-limits.md) before interpreting weak or absent secondary signals. The shuffle result applies to a specific star and search pass. |
| Is it a planetary lens? | [Microlensing search](roman-lensing.md) covers partial and finite-source events, rising forecasts, residual anomalies, binary lenses, binary sources and parallax. Examine degeneracies, individual data points and alternatives. Short duration alone does not establish a free-floating planet. |
| Where does the light change? | [Forced photometry](roman-photometry.md), [paired reductions](roman-paired.md), [partial changes](roman-partial-localization.md) and [field checks](roman-field-vetting.md) address detector artifacts, common trends, neighboring stars and unresolved blends. |
| Is the timing trustworthy? | [WFI reader and timing](roman-wfi.md) covers spacecraft ephemerides, midpoint approximations and quality flags. A time-system label in an upload never converts its timestamps. |
| Is this already known? | [Catalog checks](roman-catalogs.md) describes Gaia, NASA, OGLE and ESO coverage, epochs, motion, blended depths, historical samples, missing services and local snapshots. Check current alerts and the literature separately. |
| Can I reproduce the result? | [MAST selection](roman-archive.md), [ingestion](roman-ingestion.md), [CLI replay](roman-cli.md#repeat-a-completed-wfi-search) and [evidence exports](roman-reports.md) describe the steps and file formats. |

The default recovered-pixel policy retains a lone jump-detection bit. Verify against strict masking, calibration changes, nearby stars and detector-level evidence. Explicit partial-saturation handling is exploratory. The commissioning [known issues](https://roman-docs.stsci.edu/roman-news-hub/known-issues/known-issues-for-wfi-exposure-level-data-products) can substantially change the number of usable measurements.

For a lens with a localized residual, select the feature and choose **Run detailed fit**. Open **Binary solutions and residuals** to compare the reported mass ratio with alternate geometries and see whether a single point dominates. [The mass ratio checks](roman-lensing.md#how-much-support-does-the-mass-ratio-have) distinguish a trial value from a local fit. Neither can confirm a planet.

## Before reporting a candidate

1. Save the full search ledger, negative controls, injection coverage, current archive revision, independent reductions, quality policy and any later predictions before extending the fit. Record scientific choices made after seeing the data.
2. Establish which star changed. Check stellar parameters, unresolved blends, prior reports, eclipse alternatives and instrumental artifacts. Recheck [NASA Exoplanet Archive](https://exoplanetarchive.ipac.caltech.edu/), [ExoFOP](https://exofop.ipac.caltech.edu/), [SciX](https://scixplorer.org/), and current event and publication records. Distinguish prior reports of a star, planet, underlying lens and separate anomaly.
3. Test observations held out from model fitting. Measure false triggers and completeness under representative gaps, noise, crowding, trial counts and event populations. Review alternative solutions with another researcher. Document actual uncertainties and follow-up needs.
4. Use the private draft in the evidence ZIP to prepare a manuscript or request expert follow-up. Check [Roman acknowledgements](https://roman-docs.stsci.edu/roman-acknowledgements-and-citation-guidelines), external data terms, authorship, venue rules and [archive inclusion criteria](https://exoplanetarchive.ipac.caltech.edu/docs/exoplanet_criteria.html). No Roman action sends a claim, posts an alert, emails another observer or enters the site's AAVSO submission workflow.

## Verification and operations

Use Python 3.11 and the pinned test environment from the repository root.

~~~sh
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -r services/worker/requirements-test.txt
PYTHONPATH=services/worker:services .venv/bin/python -m pytest -q services/worker/tests/test_roman*.py
node --experimental-strip-types --test scripts/test-roman-route.mjs src/components/roman/*.test.mjs
.venv/bin/python scripts/roman.py run benchmark --offline --seed 6283117 --trials 60 --include-pixels
~~~

Use [injection and recovery](roman-benchmarks.md) for controlled trials and [published controls](roman-controls.md) for an external regression against selected Kepler and OGLE systems. Neither estimates survey-wide sensitivity. Live tests are opt-in. Set `ROMAN_MAST_LIVE=1` for metadata checks. Additional [WFI](roman-wfi.md) and [photometry](roman-photometry.md) tests use explicit local fixture paths.

The worker stores private per-account runs under `.roman` in the existing work volume. No database migration or extra daemon is required. Run IDs, revision numbers and result IDs scope the saved evidence. The hosted worker runs one survey subprocess and one review subprocess at a time. A user may queue three active searches and two active watches. Temporary raw hosted products are removed after measurement and checkpointing. Input uploads, derived measurements, revisions and notes are retained. Product caches for local work are operator-controlled. Space checks protect the worker reserve and halt large runs near 4 GiB of per-run storage. Stop unnecessary watches and use local tools for larger studies. A watch does not send notifications or publish results.

### Private web access

Configure the server at runtime. The site fails closed if its data directory, existing session secret or password verifier is missing. Neither a user account nor a shared password alone grants read or write access to the Roman API. Self-hosted private files stay under the existing web data root. The local analysis CLI operates independently.

To provision or rotate the password, run this command as the web service user with `EXOPLANET_WORLD_DATA_ROOT` set to the absolute persistent web data path.

~~~sh
python3 scripts/roman-access.py
~~~

Both prompts hide the password. The script stores a salted scrypt verifier at `account-settings/roman-access.json` with mode 0600. Keep that file and the existing `EXOPLANET_WORLD_SESSION_SECRET` outside Git, build output and public file roots. Rotation invalidates existing grants on the next server check. The server checks a signed, HTTP-only cookie on the workspace page and each data request. It also checks the existing account session before forwarding any worker request. Use HTTPS. A shared password can be passed along and does not identify a person.
