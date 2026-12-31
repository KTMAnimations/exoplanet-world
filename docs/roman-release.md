# Searching the first Roman bulge observations

**Planning assessment as of 29 December 2026.** An independent observer can start measuring public detector images before IPAC delivers its first dedicated light curves. The best use of that interval is to find changing stars, make predictions that can fail, and identify events that would benefit from follow-up. Discovery and priority require much more than a detection timestamp.

## Release sequence

| Milestone | What to do |
| --- | --- |
| Commissioning data opened on 8 December 2026 | Rehearse image measurement, detector masks and catalog association. The [STScI access FAQ](https://roman-docs.stsci.edu/roman-news-hub/roman-data-access-faq) places formal science operations on 1 January 2027. Uniform data releases are expected no earlier than late 2027. |
| High-cadence program 1420 is planned for 12 February–24 April 2027 and 16 August–27 October 2027 | Check the [observing plan](https://roman-docs.stsci.edu/roman-community-defined-surveys/roman-observations-in-the-first-two-years-of-science-operations) and actual public [MAST inventory](https://mast.stsci.edu/search/ui/#/roman_wfi). A date on the observing schedule is no promise of data availability. |
| Prompt detector products | [STScI](https://roman-docs.stsci.edu/data-handbook/wfi-data-levels-and-products/prompt-products) aims to produce L2 rate images within 48 hours after all necessary inputs arrive. Delayed downlinks and reprocessing can change when, or in which version, an image appears. Start with a small set of calibrated images. |
| First 30 days of the first high-cadence season | The [IPAC processing plan](https://roman-docs.ipac.caltech.edu/data-handbook/roman-wfi-data-pipelines/galactic-bulge-survey-pipelines) dedicates this interval to reference images, PSFs and an object catalog. The team then plans to process the backlog and subsequently deliver daily products to the Science Operations Center within two days of receiving the needed inputs. Neither step specifies a public release hour. |
| Individual-epoch photometry becomes available | Check [the dedicated photometry products](https://roman-docs.ipac.caltech.edu/data-handbook/roman-wfi-data-pipelines/galactic-bulge-survey-pipelines/msos-photometry-pipelines). Use the unaveraged light-curve catalog for short events. Validate the actual schema, flags and timestamps, then compare with the earlier image reduction. Periodic catalog averages can wash out a transit or anomaly. |
| End of season | Review the full sample against the event and variability catalogs as they appear. Revisit earlier times with current calibrations. IPAC gives a delivery window of up to six months after receipt of all necessary inputs for end-of-season products. |

On 29 December 2026 at 10:53 UTC, a [MAST Roman WFI](https://mast.stsci.edu/search/ui/#/roman_wfi) query with only the program number returned zero records for 1420. A more specific detector imaging query also returned zero. The same detector imaging query returned 17,604 records for commissioning program 1054. These are file-set counts. A single observation can yield multiple products. This snapshot says nothing about unreleased observations.

The [web form](https://exoplanet.world/roman/new) opens on **WFI archive** with images for program 1420. For the commissioning rehearsal, choose **1054 · Commissioning field 3** under **Program**. Scripts should pass `--product image` explicitly. The catalog option searches for per-detector `_cat.parquet` products. Their presence in commissioning data does not guarantee the same product in a bulge field. The first dedicated MSOS files still require a check against delivered data.

## Select a field before measuring

The [survey design](https://roman-docs.stsci.edu/roman-community-defined-surveys/galactic-bulge-time-domain-survey) covers five adjacent fields and the Galactic Center. At a nominal F146 cadence of 12 minutes per field, a selected sky position could have about 120 exposures a day and ten samples during a two-hour event. Multiple fields through a single detector interleave. A stable source roster and a footprint selection solve separate problems.

1. In [Roman searches](https://exoplanet.world/roman), choose **WFI archive**, a detector and dates. Use **Check availability**. If several pointing groups are present, choose one and check again. For one specific star enter ICRS coordinates and supply a source roster. The detector covering a star can change with dither and roll.
2. For a local search, inspect a small first window. The end is exclusive. Recheck the UTC bounds with the mission schedule. Run from the repository root after the [environment setup](roman-cli.md#first-offline-search).

~~~sh
mkdir -p output
python scripts/roman.py inventory archive --program 1420 --detector WFI06 \
  --band F146 --product image --start-utc 2027-02-12T00:00:00Z \
  --end-utc 2027-02-13T00:00:00Z --max-exposures 120 \
  -o output/first-pointings.json --progress
~~~

3. Examine `summary.pointings`, `audit.truncated`, `audit.missing_products` and `audit.bytes`. Choose a measured field center or the coordinates of the science target. Set `RA` and `DEC` in degrees to those numbers for a narrower inventory. A later archive update can change the selection. Store each manifest under a distinct name.

~~~sh
python scripts/roman.py inventory archive --program 1420 --detector WFI06 \
  --band F146 --product image --start-utc 2027-02-12T00:00:00Z \
  --end-utc 2027-02-13T00:00:00Z --max-exposures 150 \
  --ra-deg "$RA" --dec-deg "$DEC" -o output/first-field.json
~~~

4. If the inventory contains public products and the transfer is acceptable, run the frozen selection. For automatic detection omit `--sources stars.csv`. Use the same roster on later windows for combination. A faint source absent on the initial exposure can escape automatic selection.

~~~sh
python scripts/roman.py run archive --manifest output/first-field.json \
  --product image --ramp-policy recovered --cache runtime/roman-cache \
  --sources stars.csv --max-sources 1000 --workers 2 --progress
~~~

A [multi-field campaign](roman-campaign.md) can cap transfer bytes across overlapping selections. For separate windows, [combine compatible run exports](roman-combine.md) and remeasure the union. Save the first predictions and test later data before doing a combined fit. A combined fit is a new use of the original measurements.

5. For an interesting source, open **Other WFI observations** and select **Find WFI visits** or query the [sky history tool](roman-sky.md) with an evidence ZIP. Use the detector IDs to exclude prior measurements even within a shared visit. Keep the original predictions frozen. Measure epochs in each filter independently and confirm compatible timing, calibration and source assignment.

## Size and timing constraints

In one commissioning rehearsal 35 WFI06 images totaled 7,805,502,040 bytes, about 223 MB per exposure. **If that size held**, 120 images would be about 26.8 GB. A continuous seven-day sequence would be about 187 GB. A detector observing six such fields might generate 161 GB a day. A full 18-detector extrapolation would approach 2.9 TB a day. Compression, visibility, color exposures, data defects and actual cadence change these costs. Always use current archive byte counts.

The one-field, one-day example alone takes at least 36 minutes at a sustained 100 Mbit/s, before server limits, file verification and analysis. Starting every hour cannot undo a two-day upstream delay. A hosted watch runs one check at a time, follows publicly released exposure times and can be delayed by other jobs. It does not catch every retroactively released file. Check overlapping earlier windows and compare the product revisions. The 200-image hosted cap is about 40 nominal hours for one uninterrupted field. The 14-day web date limit does not override this cap.

The [MSOS volume table](https://roman-docs.ipac.caltech.edu/data-handbook/roman-wfi-data-pipelines/galactic-bulge-survey-pipelines) estimates about 3 TB daily for the per-epoch light-curve catalog alone. For targeted work, select relevant objects and columns near the archive. The [local Parquet selector](roman-subset.md) can filter trusted flat partitions using explicit identifier types and column mappings. An analysis of every star on every detector would need appropriately provisioned compute, storage, access and validation beyond this hosted worker.

## What can be found first

**Brightenings.** Inspect events with a measured pre-event baseline and a continuing rise. A well-sampled perturbation of an otherwise plausible lens profile is particularly valuable. Compare the residuals in other passbands, independent reductions and nearby stars. Test two-source and binary-lens solutions, parallax, finite-source effects, and stellar variability. A time-scale by itself gives no unique mass. For partial events with a negative inferred blend, examine whether the geometry can produce the observed range even with zero blending. If the answer is no, extend the baseline. A small position offset alone cannot establish lensing. [IPAC’s event pipeline](https://roman-docs.ipac.caltech.edu/data-handbook/roman-wfi-data-pipelines/galactic-bulge-survey-pipelines/msos-event-pipelines) provides a useful independent comparison when available.

**Dimmings.** A single event can be worth follow-up but lacks a unique period. With uninterrupted observations of span `T`, fixed period `P`, negligible duration and random phase, the geometric chance of covering at least three event centers is `max(0, min(1, T/P − 2))`. This is an upper bound for a fixed contiguous span if complete events and gaps matter. A three-day period gives only about one chance in three after seven days, even with perfect precision. Use the [sampling diagnostic](roman-coverage.md) for actual data. Test odd and even eclipses, half and double periods, non-primary phases, color, stellar parameters, centroid shifts and [conditional eclipse limits](roman-eclipse-limits.md). A repeating diluted binary can satisfy all three timing tests.

**Discovery significance.** Treat the whole search as the experiment. Count tried stars, overlapping windows, periods, filters, source selections, model families and analysis changes. A per-star shuffled p-value is conditional on its null model. With zero alerts in 100 independent null trials the exact one-sided 95% upper bound on the per-trial rate is still about 3%. That cannot certify one candidate selected from millions. Perform [matched recovery and controls](roman-sensitivity.md) at the observed precision, with injection into actual images where feasible. Keep later observations entirely separate until the predicted windows are scored.

## Handoff for review

- Export the run and result ZIPs. Preserve original data, exact coordinates, clock conventions, calibration identifiers, checksums, ephemerides, alert checks and every previous analysis version that informed the decision. Prompt files may be replaced in place. An old digest can identify a mismatch even if the old bytes are no longer in MAST.
- Independently verify the source with [Gaia](https://gea.esac.esa.int/archive/), [OGLE](https://ogle.astrouw.edu.pl/ogle4/ews/ews.html), [KMTNet](https://kmtnet.kasi.re.kr/ulens/), current survey alerts and [SciX](https://scixplorer.org/). Check the [NASA Exoplanet Archive](https://exoplanetarchive.ipac.caltech.edu/) and [ExoFOP](https://exofop.ipac.caltech.edu/) for previously reported systems. A new anomaly can occur in a known lens event. A missing match can also mean an incomplete search.
- A time-critical follow-up request should report coordinates with epoch, measured times and filter, recent trend, predicted window and uncertainties, alternative explanations, public product IDs, known-event status and how a new observation could discriminate the models. A scientist should choose the recipients and approve the wording. This tool sends no announcements.
- For a discovery claim, work with an independent expert, provide the underlying analysis and data, follow [Roman’s citation guidance](https://roman-docs.stsci.edu/roman-acknowledgements-and-citation-guidelines), and submit a reviewed scientific manuscript through an appropriate venue. Under the [NASA Exoplanet Archive criteria](https://exoplanetarchive.ipac.caltech.edu/docs/exoplanet_criteria.html), the confirmed-planet list requires published evidence accepted after peer review and excludes free-floating objects. For independent announcements the archive considers article acceptance and when submitted manuscripts were made public. A private timestamp or first automated trigger confers no formal priority.
