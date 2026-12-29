# Roman field campaigns

Use `scripts/roman-campaign.py` for a local search spanning several WFI pointings or detectors. Each field and detector gets a separate ordinary [Roman CLI run](roman-cli.md). The first command inventories public products and estimates the download. Running a search takes a separate command with an explicit byte cap. Everything runs in the foreground, with no scheduler, catalog queries, publication or alerts.

## Prepare a plan

Activate the [worker environment](roman-cli.md#first-offline-search) and run the examples from the repository root. Save the following example as `bulge.json`. The dates and sky position illustrate a selection. A valid query can return no public exposures.

```json
{
  "id": "bulge-feb",
  "program": 1420,
  "band": "F146",
  "product": "catalog",
  "max_sources": 100,
  "max_exposures": 80,
  "search": "both",
  "workers": 2,
  "fields": [
    {
      "id": "east",
      "detectors": ["WFI06", "WFI07"],
      "ra_deg": 268.25,
      "dec_deg": -29.29,
      "start_utc": "2027-02-12T00:00:00Z",
      "end_utc": "2027-02-14T00:00:00Z"
    },
    {
      "id": "west",
      "detectors": ["WFI06"],
      "ra_deg": 268.0,
      "dec_deg": -29.35,
      "start_utc": "2027-02-12T00:00:00Z",
      "end_utc": "2027-02-14T00:00:00Z"
    }
  ]
}
```

- Use short campaign and field IDs with letters, digits, `-` or `_`. Start with a letter or digit. IDs are limited to 32 characters and field IDs must be unique ignoring case. Use detector names `WFI01` through `WFI18`. Repeated detectors, visits and identical queries with the same roster are rejected.
- For each field choose either ICRS coordinates and a UTC exposure-start interval, or a list of exact 19-digit visit strings. The interval includes its start and excludes its end. The sky position selects detector footprints covering the point. For a commissioning example, choose program `1054` and replace the fields with `[{"id":"trial","detectors":["WFI06"],"visits":["0105402002001002003","0105402002001002009"]}]`.
- To measure particular stars, add `"sources": "stars.csv"` to a field. Paths are relative to the plan. Use a trusted [source roster](roman-cli.md#commissioning-and-survey-products) in CSV or Parquet with unique source IDs and positions. Otherwise the worker selects sources from the products. A roster applies to every listed detector in that field. Split it by detector if needed.
- `max_sources` and `max_exposures` are required per field and detector. They can substantially limit coverage. Use `product` values `catalog` or `image`. For images, choose `ramp_policy` from `recovered`, `strict`, `partial` or `uniform`. The last option reconstructs uniform rates from DUMO for a sensitivity test with approximate errors. The optional `search` is `both`, `transit` or `lensing`. Other optional science settings are `min_period_days`, `max_period_days` and `min_snr`. Fields run sequentially. `workers` sets parallel source searches per run, from 1 to 32.
- Use a new campaign ID to change the selection rules, roster bytes or paths, analysis settings or cache location. Keep the original plan and rosters for reporting, refresh and recovery.

## Inventory before transferring any products

```sh
python scripts/roman-campaign.py bulge.json --workspace runtime/roman \
  --cache runtime/roman-cache --bytes-per-second 5000000 --progress
```

The first inventory queries MAST for metadata. It stores a frozen selection, checks the cache and writes a triage ledger. Repeating the command reads the saved selection. Only `--refresh` requests a new inventory. `--workspace` defaults to `runtime/roman`. The first inventory records the cache path, defaulting to `.products` inside the workspace.

To stay offline from the outset, supply `--inventory-dir DIR`. Put a saved `roman.py inventory archive` JSON file in that directory for each field and detector. Use filenames such as `east.WFI06.json`. Each snapshot must match the plan's program, filter, detector, product, visits or sky position and dates, and fit the exposure limit. Refresh reads those files again. A missing or inconsistent file marks that field failed and never triggers a live lookup. For the commissioning example above, prepare the file once on a connected machine.

```sh
mkdir -p inventory
python scripts/roman.py inventory archive --program 1054 --detector WFI06 --band F146 \
  --visit 0105402002001002003 --visit 0105402002001002009 --max-exposures 80 \
  --product catalog -o inventory/trial.WFI06.json
```

Read `cost` before proceeding. It covers the pending field and detector pairs for that command.

| Field | Interpretation |
| --- | --- |
| `product_bytes` | Sum of advertised sizes for unique pending products. Overlapping fields share one transfer. |
| `verified_cache_bytes` | Structured cache entries verified against a receipt, metadata revision and SHA-256. |
| `flat_cache_bytes` | Files directly under the cache with original product names. The worker checks size and hashes the local bytes. On first use, a file without an independent pin has unverified archive provenance. Use only trusted local files. |
| `transfer_bytes` | Total advertised size of missing or invalid structured cache entries. A partial download is charged at its full size. |
| `estimated_transfer_seconds` | Optional estimate using only the supplied `--bytes-per-second`. The speed is an assumption. This excludes query time, cache verification, processing and contention. |
| `reserved_bytes` | Advertised bytes reserved for this execution's attempted transfers, including failed attempts. |

## Execute, recover or refresh

```sh
python scripts/roman-campaign.py bulge.json --execute --max-bytes 0 --progress
```

Zero permits only cached data. To authorize transfers replace `0` with the maximum science product payload in bytes for this pass. A positive cap permits public MAST downloads. It excludes metadata queries, protocol headers and other transport overhead. A budget below the recomputed total stops the pass before downloading or starting any fields. The script attempts each missing product at most once, rejects size changes and checks recorded hashes. If bytes are stale or inconsistent, resolve the cache issue before continuing. Never rename an old calibration to represent a new product.

Each field gets a frozen manifest with byte pins before analysis. The worker runs offline against those inputs. The script never re-queries MAST during execution. Completed fields are skipped. If a transfer or analysis fails, unaffected fields can still finish. Add `--progress` for JSON events on stderr. A failed field sets exit code 1. Missing coverage alone can return success, so inspect the field statuses.

```sh
python scripts/roman-campaign.py bulge.json --report
python scripts/roman-campaign.py bulge.json --resume --max-bytes 0 --progress
python scripts/roman-campaign.py bulge.json --refresh
```

- Ctrl-C requests a pause and exits with code 130. `--resume` includes paused and failed fields plus unfinished work. Each invocation needs its own transfer cap. If an inventory query failed, use `--refresh` first. For an explicitly cancelled run, use `python scripts/roman.py action RUN resume` before resuming the campaign.
- `--refresh` only inventories. Review the pending cost, then use `--execute --max-bytes N`. An unchanged selection keeps its run and results. A changed product set or metadata revision creates a new run on execution. `prior_run_ids` preserves earlier links. Unchanged cached exposures can be reused.
- **Predictions do not carry across campaign run IDs.** The worker automatically checks earlier forecasts between revisions of a single run. For a replacement run, test the original prediction explicitly with `python scripts/roman.py follow-up OLD_RUN OLD_RESULT later.csv` using held-out later observations. See the [follow-up requirements](roman-cli.md#run-control-and-review).

## Read the ledger

`--report` rebuilds `triage.json` and `triage.csv` without querying MAST. The summary gives their paths under `WORKSPACE/.campaigns/CAMPAIGN_ID/`. The JSON contains all field statuses and current signals. Each signal records its program, detector, filter, product and data class. Keep commissioning results separate from survey detections. CSV includes `field` rows for every field and detector, including missing, failed, paused and empty searches, followed by `signal` rows. Prefer JSON for exact string IDs and flags.

A signal's stable key is `run_id/result_id`. The same result ID can occur in several runs. The `inspect` command opens its full evidence in the local workspace. Signals are grouped by kind and sorted by decreasing signal-to-noise ratio within each kind. This ordering is for review only. Overlapping fields can measure the same star, and changing the roster can change comparison stars and fitted values.

Check `coverage`, `partial`, `missing_products`, `missing_visits`, `truncated`, failed source counts and warnings. Complete metadata coverage applies only to the requested query and says nothing about temporal sampling, usable pixels or detection completeness. A repeating signal in shared exposures provides no independent confirmation of a planet. Use the [review and evidence commands](roman-cli.md#run-control-and-review) to investigate individual results.
