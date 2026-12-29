# Extract selected survey light curves

Use `scripts/roman-subset.py` when you already have **trusted local Parquet files** with one row per source and exposure and a stable identifier across partitions. It writes a standard [upload table](roman-ingestion.md#prepare-a-light-curve) for the [Roman CLI](roman-cli.md). All processing is local. No archive credentials or network access are needed.

The future survey schema is unknown. Verify the release's measurement table, identifier namespace, midpoint convention, time scale, error definition, units, sign and flag meanings before mapping anything. File-wide or partition-key metadata does not become a column automatically. A segmentation label in a WFI `ImageSourceCatalogModel` is specific to one detector image. Use [archive mode](roman-ingestion.md#inspect-wfi-catalog-photometry) for those products.

## Select exact IDs

From the checkout root with the worker environment active, select two targets from files using the standard observation columns. Keep the output outside the input glob.

```sh
python scripts/roman-subset.py survey/*.parquet --id 000071 --id 18446744073709551615 \
  --output selected.parquet --progress > selected-receipt.json
python scripts/roman.py run upload --curves selected.parquet --offline --workers 1
```

The output directory must exist. The command refuses an existing output by default. `--force` replaces a regular output file only after validation succeeds. The default publication step uses an atomic hard link on the local filesystem. The command rejects duplicate input paths and an output that aliases a partition or roster. Use a fresh receipt filename for each run because shell redirection itself truncates existing files.

For larger selections, use `--roster targets.csv`. Only the `source_id` column of the UTF-8 CSV is used. Optional columns do not add or override target properties. Pass `--id` and `--roster` together to combine distinct IDs. Duplicate requests, empty IDs and surrounding whitespace are rejected.

```csv
source_id
000071
18446744073709551615
```

IDs are exact and case sensitive. The text `000071` cannot match integer `71`. Text `71` can match the integer of the same decimal spelling. Signed and unsigned integer columns keep their precision through conversion to text. Floating-point ID columns are rejected. Keep IDs as text when editing a CSV.

## Map a release-specific schema

This example uses invented columns and assumed metadata for illustration. It requires a producer who explicitly documents the timestamps as absolute BJD TDB midpoints, the flux and uncertainty as direct nJy measurements, and the mask as zero for usable data.

```sh
python scripts/roman-subset.py survey/*.parquet --roster targets.csv \
  --mapping '{"source_id":"object_key","time":"midpoint","flux":"psf","error":"sigma","quality":"mask","exposure_s":"integration_s","exposure_id":"observation_key"}' \
  --defaults '{"time_system":"BJD_TDB","flux_unit":"nJy","flux_kind":"direct","band":"F146"}' \
  --output selected.parquet > selected-receipt.json
```

Each JSON option also accepts a local JSON file. Mappings run from canonical field to input name. Standard columns are recognized automatically. An explicit mapping permits unrelated fields to be omitted. For example, use `--mapping '{"source_id":"source_id"}'` when all desired names are already standard and the input contains additional data. Review the ignored columns in the receipt. Defaults can only supply known constants for absent fields. They cannot replace source IDs, times, fluxes or errors. The reader performs no conversion of times, magnitudes, flag semantics or units.

Partitions must yield the same canonical fields. Use scalar text or numeric columns, with float64 precision or text for fractional dates and sky coordinates. Nested records and arrays, per-partition inferred constants, and alternate reductions of the same measurement require upstream preparation. The upload validator requires one consistent flux kind and unit per source. This command also requires one time system across the entire selection.

## Interpret the receipt

The command prints one JSON object on stdout and optional progress on stderr. The receipt includes local paths and identifiers. Review these before sharing it.

- `schemas` records column mappings, constants, physical types and ignored columns. Each input references its schema by key. The requested ID digest covers the sorted unique strings.
- `inputs` records path, size, modification time, row counts, skipped groups and projected bytes. Each `footer_sha256` covers the Parquet footer metadata, four-byte length and trailing magic only. It gives no integrity guarantee for unexamined data pages. Retain producer checksums separately.
- `selected_rows` counts exact ID matches before duplicate handling. `selected_csv_sha256` covers the private selected-row staging CSV. The reader validates those rows, sorts each star by time, and collapses identical overlaps. Conflicting duplicates, inconsistent source metadata and reused exposure IDs with different dates or bands abort publication.
- `output_rows` counts measurements after deduplication. `usable_rows` excludes quality-masked measurements. `missing_ids` lists requests with no rows. `masked_only_ids` lists targets whose measurements all failed quality cuts. No target, time or flux is fabricated. Zero matches abort the command without producing an empty table.
- `output_sha256` covers the entire final Parquet file. Its standard fields include explicit flux kind and unit. Omitting these follows upload conventions of direct flux and arbitrary units. Check the receipt before interpreting physical quantities.

## Resource limits

The reader uses source-ID min/max statistics to skip impossible row groups. Missing or unusable statistics trigger a scan. The remaining groups are read in batches using only the projected columns. Exact membership is tested again in every batch. If ID ranges overlap heavily, every group may need scanning. Sorting or clustering upstream by ID can improve pruning. Only the matched rows enter the private staging table and the upload validator's temporary SQLite index.

| Option | Default | Scope |
| --- | ---: | --- |
| `--max-rows` | 1,000,000 | Selected observations before deduplication, at most 10,000,000 |
| `--max-bytes` | 536,870,912 | Each of the staging CSV and the serialized output separately |
| `--max-scan-rows` | 100,000,000 | Rows in candidate groups across all partitions |
| `--max-scan-bytes` | 8,589,934,592 | Declared uncompressed sizes of projected chunks in candidate groups |
| `--batch-size` | 8,192 | Input Arrow batch size, at most 65,536 |

The scan estimate excludes footers and filesystem read-ahead. Allow extra disk space for SQLite and concurrent temporary files, and memory for one source's complete light curve. Limits also include 4,096 input files per selection, 32 MiB per footer, 100,000 requested IDs and a 32 MiB roster. The CLI uses one Arrow CPU and I/O thread. Check the upload command's separate `--max-sources` setting for large rosters.

## Verification

Run the focused offline tests with the worker on the Python import path.

```sh
PYTHONPATH=services/worker python -m pytest -q services/worker/tests/test_roman_subset.py
```

One fixture selects a target from 16 synthetic partitions. It skips 496 of 512 row groups and scans 256 of 8,192 rows. Another injects a two-day transit into 960 synthetic measurements, runs the subset command and both production searches offline, and checks the recovered period. These fixtures verify handling of the stated schema and planted event. They do not measure sensitivity on future survey products.
