# Find earlier Roman exposures of one position

Sky history searches public [MAST WFI detector metadata](https://outerspace.stsci.edu/pages/viewpage.action?pageId=473858510) across programs, detectors and imaging filters. Use it to find other visits that may cover a candidate. **A footprint match establishes coverage only.** Check which public products exist before budgeting downloads, then verify source association and usable measurements separately.

## Search by coordinates

Run from the repository root in the [Roman Python environment](roman-cli.md). This example checks an ICRS position from the commissioning field.

```sh
mkdir -p output
workdir=$(mktemp -d output/roman-sky.XXXXXXXX)
python scripts/roman-sky.py --ra-deg 268.294430193 --dec-deg -29.237240994 \
  --limit 500 --pretty --progress -o "$workdir/history.json"
```

Omit `-o` to print the full JSON to stdout. With `-o`, stdout gives a file receipt and summary. Existing files require `--force`. Progress and errors go to stderr. No image or catalog files are transferred during this step.

Use `--start-utc` or `--end-utc` to narrow a large history. The start bound is inclusive, the end bound exclusive, and both refer to exposure start times. For example, `--start-utc 2026-09-15T00:00:00Z --end-utc 2026-10-01T00:00:00Z` includes September 15 through 30 UTC.

## Search from a result

```sh
python scripts/roman-sky.py --result-zip result.zip --limit 500 --pretty
```

Supply the **individual observational result ZIP** from the [results export](roman-reports.md). The command checks the evidence schema, directory, metadata and every listed member's size and SHA-256 without extracting files or executing bundled scripts. It accepts an archive of at most 256 MiB with up to 512 MiB of declared uncompressed evidence. Use trusted exports, since the manifest and files can be replaced together. Run-level ZIPs and simulated results are rejected.

Only the source's fixed ICRS coordinates and search conditions go to MAST. The source ID, data origin and local metadata digest stay in the returned JSON. For a high proper-motion source, check its position at each epoch, especially near detector edges. A target can move, fall on unusable pixels or be unresolved in a crowded catalog.

## Interpret coverage

- `checked_utc` dates the search. `total_datasets` estimates the number of matching MAST records before exact local selection. `scanned_datasets` counts distinct records checked. `matched_datasets` counts public exposures with valid times, the requested date bounds and a footprint containing the point. The query uses a 0.2 arcsecond search radius and requires MAST's reported distance to the footprint to be zero.
- `nonpublic_datasets`, `excluded_datasets` and `missing_end_datasets` count omitted records. Each group lists exact visit and dataset IDs chronologically. Preserve the 19-digit visit IDs as strings, including every leading zero.
- Groups are ordered by latest exposure end. Each combines one program, detector and filter. `first_utc` and `last_utc` span the earliest start and latest end. `chunk` and `chunks` identify partitions of at most 100 visits and 200 exposures. A visit longer than 200 exposures appears under `split_visits` in multiple groups.
- `level_counts` can count the same exposure at several levels. Level 4 can include a segmentation map. A catalog still requires a resolved product record. `raw_only_datasets` counts records listing Level 1 alone.
- `--limit` selects the newest 1–5,000 qualifying records, default 500. The scan stops after at most five times the limit, with a minimum scan budget of 128 records. If `truncated` is true, narrow the dates to recover earlier observations. A nonzero `page_count_changes` indicates a changing archive. Recheck overlapping time windows for late releases and deduplicate by dataset ID and product revision.

## Resolve a group and measure the source

Select the program, detector, band and exact visits from a group. Repeat the sky coordinates to keep the footprint selection. Here are two visits from the WFI06 F146 group of the example position.

```sh
python scripts/roman.py inventory archive --program 1054 --detector WFI06 \
  --band F146 --product catalog --ra-deg 268.294430193 --dec-deg -29.237240994 \
  --visit 0105401002001001003 --visit 0105402002001002003 \
  --max-exposures 200 -o "$workdir/catalogs.json"
```

Inspect `summary.exposures`, `summary.bytes`, `audit.missing_products` and `audit.truncated`. The [archive integration](roman-archive.md) resolves the exact per-exposure Parquet catalogs. Use `--product image` with a separate output path for calibrated ASDF images. A new visit query may include exposures released after the history check.

For a split visit, a date-limited history or a search for previously unmeasured exposures, choose exact IDs from the group's `datasets`. Repeat `--dataset FILE_SET_NAME` up to 200 times per request. The CLI infers the visits from the IDs. Omit UTC bounds when using dataset IDs. This example selects one exposure from each of the two visits.

```sh
python scripts/roman.py inventory archive --program 1054 --detector WFI06 \
  --band F146 --product catalog --ra-deg 268.294430193 --dec-deg -29.237240994 \
  --dataset r0105401002001001003_0001_wfi06_f146 \
  --dataset r0105402002001002003_0001_wfi06_f146 \
  --max-exposures 2 -o "$workdir/pair.json"
```

Compare the returned product dataset IDs with the requested IDs. An exposure can appear in the history before a calibrated product becomes public.

The next step downloads the products from the selected manifest. Give the pipeline a source list to measure the intended star. The footprint coordinates alone do not select a photometric target.

```sh
printf '%s\n' 'source_id,ra_deg,dec_deg' '2442625,268.294430193,-29.237240994' \
  > "$workdir/source.csv"
python scripts/roman.py run archive --manifest "$workdir/catalogs.json" \
  --sources "$workdir/source.csv" --max-sources 1 --cache runtime/roman-cache --progress
```

Keep different filters and detector calibrations separate during the first checks. Compare timing, position, flags and blending before interpreting any change in brightness. A few measurements cannot establish a repeating planetary orbit.

## Python interface

From `services/worker` with the same environment activated, call the read-only function directly.

```python
from app.roman.sky_history import sky_history

history = sky_history(268.294430193, -29.237240994, limit=500)
for group in history["groups"]:
    print(group["program"], group["detector"], group["band"], group["dataset_count"])
```

Optional `start_utc` and `end_utc` accept ISO timestamps. The `progress` callback receives short strings. A `cancel` callback can raise to interrupt the scan. A failed or inconsistent MAST response raises `ArchiveError`. An empty successful search returns an empty `groups` list with a warning.

## Commissioning check

On December 29, 2026 UTC, the two commissioning positions for sources 1956834 and 2442625 returned 86 and 83 public detector records respectively. Both covered 15 detector/filter combinations in program 1054. Each WFI06 F146 group contained 47 records across 16 visits, including two records listing only Level 1. The separate product inventory for the two visits above resolved seven catalogs totaling 85,144,223 bytes. These are dated observations of the archive and may change after reprocessing.
