# Roman detector data from MAST

For searches and replay, use the [Roman command line](roman-cli.md). The worker's `app.roman.archive` interface provides lower-level discovery, data transfer and verification. It reads the public `roman_wfi` mission service. It never requires an account, submits a candidate or creates a recurring task.

## Selecting usable exposures

The [Roman Archive Manual](https://outerspace.stsci.edu/spaces/Roman/pages/473858402/APIs) recommends the mission-specific API for detector data. The worker sends requests directly to [MAST WFI Search](https://mast.stsci.edu/search/ui/#/roman_wfi) using the v0.1 mission service. It does not depend on an optional Astroquery upgrade.

- `search` selects WFI imaging detector file sets for one program, detector and filter. A single result may list several data levels. A visit can contain multiple exposures.
- `post_list_products` resolves the public products attached to each file set. `kind="image"` requests the Level 2 `_cal.asdf` file. `kind="catalog"` requests the Level 4 `_cat.parquet` file extracted from that detector image. The worker checks the exposure ID, product level, instrument, filename, calibration and MAST URI before associating an exposure with a file. [MAST distinguishes detector catalogs from skycell mosaics and merged tables](https://outerspace.stsci.edu/pages/viewpage.action?pageId=473858510).
- `retrieve_product` receives the validated filename. A storage redirect is accepted only for the matching public Roman object on the STScI data bucket. Receipts store stable MAST URIs and omit temporary download links.

The visit ID has 19 digits. Keep it as a string when reading, exporting and comparing identifiers. A sky target is an ICRS point in degrees. The archive tests the detector footprint, then the worker retains zero-separation matches. Verify the source lies on usable pixels with the image WCS or detector catalog.

Use [sky history](roman-sky.md) to find observations in other visits, programs and filters. For a fixed sample, `discover(..., datasets=[...])` selects up to 200 exact file set names. An explicit list of visits must match the inferred visits. The server receives a `fileSetName` filter. The client checks every returned ID before associating a product and reports absent IDs on completed scans. A product level in the search metadata alone cannot establish that an image or catalog is available.

UTC selection applies to exposure **start** in the half-open interval `[start_utc, end_utc)`. ISO dates mean midnight UTC. Time zone offsets are converted to UTC. The worker queries a whole-second superset, then checks exact microsecond bounds locally. File creation times and visit start times are separate from exposure times. The elapsed interval includes readout overhead and can differ from the effective integration time. `Product.timing_meta` carries the UTC start and end, engineering state and available spacecraft ephemeris for `ExposureTiming.from_metadata`. An unavailable barycentric correction must remain labeled as such.

## Inspecting the archive

Run from `services/worker` with the project environment activated. This example checks two commissioning visits and downloads at most one catalog.

```python
from pathlib import Path
from app.roman.archive import discover, download, download_receipt

audit = {}
products = discover(
    1054, detector="WFI06", band="F146", kind="catalog",
    visits=["0105402002001001003", "0105402002001002003"],
    limit=10, audit=audit, progress=print,
)
print(audit)
if products:
    product = products[0]
    cache = Path("../../runtime/roman-cache")
    path = download(product, cache, max_bytes=64 * 1024**2)
    receipt = download_receipt(path)
    print(product.uri, receipt["sha256"], path)
    assert download(
        product, cache, offline=True, expected_sha256=receipt["sha256"]
    ) == path
```

`newest=True` selects the most recent exposures by observation time. Returned products are always chronological. To catch products released out of order, recheck overlapping UTC windows and compare revisions against the previous manifest. A release time cutoff can miss late reductions. Narrow visit lists, detector footprints and time ranges also reduce work. A broad program query can take minutes.

A busy archive can add detections while a query is running. Each subsequent page narrows the UTC range around the last checked exposure and verifies its dataset ID, timing and calibration against the preceding page. This keeps newly released observations at the head of a descending scan from shifting later pages. Products published behind an already traversed boundary will appear on a later poll. The service does not provide a transactionally frozen view.

Read `audit` before claiming coverage.

The CLI inventory also supplies `summary.pointings` for unfiltered sky positions. It groups detector centers within 0.08° of a group's first exposure using spherical distances. The suggested position is an observed center close to the group's mean direction. Up to 24 groups are included. `summary.ungrouped` counts unmatched rows after that cap. Groups are suggestions for a subsequent `--ra-deg` and `--dec-deg` inventory. Dithers can move a source between detector footprints, and different rolls can overlap. The original selection always retains every listed product.

- `initial_total_datasets` gives the count at the start. `total_datasets` combines the already traversed records with the latest count remaining. `page_count_changes` tracks changes to that estimate, and `overlap_datasets` counts rechecked boundary rows. Overlap rows are never counted twice. `excluded_datasets` counts records rejected by the exact local time or footprint checks.
- `missing_products` lists file sets without the requested public product. `absent_visits` lists requested visits with no matching exposures. `missing_visits` includes visits for which only other product levels were present.
- `scan_complete` means all returned file sets were checked. `truncated` indicates the product or scan limit stopped discovery. Visits left to check appear under `unassessed_visits`. The scan cap is five times the requested product limit, with a minimum of 256 and maximum of 100,000 file sets.
- An empty result after a successful query means no matching public products were found within the scan. It establishes neither a release date nor the absence of planned observations. HTTP failures, malformed results, inconsistent page boundaries and non-advancing pages raise `ArchiveError`. A separate request limit bounds the work even if a server repeatedly returns short pages.

## Reprocessing and replay

[STScI can replace Level 2 products during reprocessing](https://roman-docs.stsci.edu/data-handbook/wfi-data-levels-and-products/prompt-products). Keep both `Product.to_dict()` and `download_receipt(path)`. `Product.from_dict(...)` reconstructs the validated metadata. The metadata revision includes the archive ID, file creation date, calibration software, reference context, timing and product size. SHA-256 identifies the actual bytes. Retain original files for reproducible reanalysis.

`RevisionChanged` is an `ArchiveError` subclass. It indicates a changed boundary record, incompatible calibration or product levels, a missing public file, a different remote byte count or a SHA-256 mismatch against frozen evidence. Rediscover the selection before starting a new revision. Keep earlier evidence and its hash intact. A network timeout, malformed response or local cache miss alone does not establish that remote data changed.

- `download` verifies cached bytes before use. The default maximum is 512 MiB per product. A caller can lower it. Use `audit["bytes"]` to budget an entire selection separately.
- `refresh=True` checks the remote object again, using a strong ETag where available. Changed bytes receive a new content-addressed location. `expected_sha256` pins an earlier version even if the current cache pointer changed. `offline=True` verifies the indicated cached version without opening a network session.
- Transfers checkpoint partial data and a prefix hash. Resume requires a matching strong ETag and exact byte range. A changed remote object starts a fresh download. Finalization checks byte count and file signature and records SHA-256 atomically. ETags validate transfers. The readers separately check the ASDF or Parquet science content.
- A cancellation callback raises to stop work between requests and chunks. In-flight HTTP operations have bounded timeouts. Transient failures use up to four attempts. Product files only become visible at their final paths after complete transfer.

## Verification on December 29, 2026 UTC

The 11 field 3 commissioning visits in program 1054, CAR-910.2, WFI06 and F146 returned 37 detector file sets. Two in visit `0105402002001001003` were Level 1 only. The remaining 35 had paired image and catalog records totaling 7,805,502,040 and 452,898,378 bytes respectively. All 35 catalogs were downloaded and checked against exposure metadata. An interrupted transfer of the first catalog resumed from byte 2,097,152 and matched an independent full-file SHA-256. A broader query reported 282 detector records and selected the newest 129 public images. A separate test of the UTC boundary logic returned the same two exposure IDs across two pages in both chronological and reverse searches. These counts are dated checks, not expected constants.

The [commissioning notes](https://roman-docs.stsci.edu/roman-news-hub/roman-commissioning-datasets/high-cadence-time-series-datasets) describe pre-focus data, attitude oscillation and incorrect subpixel dithering for CAR-910.2. Use it to test extraction, timing and failure handling. The [provisional observation plan](https://roman-docs.stsci.edu/roman-community-defined-surveys/roman-observations-in-the-first-two-years-of-science-operations) places the first high-cadence season of program 1420 on February 12 through April 24, 2027. A separate program-wide WFI query returned zero file sets on the verification date. Actual acquisition and processing times determine when the public search will return usable products.

## Rechecking service compatibility

The ordinary archive tests use local test responses. Run the opt-in integration check from `services/worker` to exercise both live product lists, UTC pagination in both directions, the exposure window, detector footprint, spacecraft timing, one catalog download capped at 64 MiB and SHA-256 replay. The test removes its temporary cache when it exits.

```sh
ROMAN_MAST_LIVE=1 python -m unittest discover -s tests -p 'test_roman_archive_live.py'
```
