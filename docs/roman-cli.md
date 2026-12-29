# Roman command line

Use the local pipeline for larger searches, custom photometry, offline replay and independent review. It keeps runs under `runtime/roman` by default. Pass `--workspace DIR` on every command to use a different directory. A local workspace is independent of your account on the site. Treat it as private. It may contain stellar coordinates, paths, measurements and review notes.

## First offline search

Use Python 3.11 on macOS or Linux with the worker dependencies installed. From a fresh checkout with `uv` installed, prepare an environment with the following commands. Skip this step if you already have the worker environment.

```sh
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -r services/worker/requirements-production.txt
```

From the repository root, run a seeded example containing synthetic transit and microlensing events. This example works offline after installation. It uses standard Python to capture the returned run and result IDs.

```sh
source .venv/bin/activate
mkdir -p output
demo_dir=$(mktemp -d output/roman-demo.XXXXXXXX)
python scripts/roman.py run demo --offline --seed 1420 --progress > "$demo_dir/run.json"
run_id=$(python -c 'import json,sys; print(json.load(sys.stdin)["id"])' < "$demo_dir/run.json")
python scripts/roman.py show "$run_id" --pretty
python scripts/roman.py show "$run_id" --filter transit > "$demo_dir/transits.json"
result_id=$(python -c 'import json,sys; print(json.load(sys.stdin)["results"][0]["id"])' < "$demo_dir/transits.json")
python scripts/roman.py inspect "$run_id" "$result_id" --pretty
python scripts/roman.py plot "$run_id" "$result_id" --kind events -o "$demo_dir/$result_id.png"
python scripts/roman.py export "$run_id" "$result_id" -o "$demo_dir/$result_id.zip"
python scripts/roman.py export "$run_id" -o "$demo_dir/$run_id.zip"
```

Successful commands print one JSON object to stdout. `--pretty` indents it. The run ID is a UUID. Each result has a separate 24-character ID associated with its revision. Use the result ID for inspection and review. Multiple signals may share a source ID. A run ZIP contains the ledger and available provenance. A result ZIP contains the individual measurements, plots, review context and offline replay instructions. In a trusted extracted bundle, `python replay.py --verify-only` checks the recorded hashes. With the plotting dependencies installed, `python replay.py --out print --dpi 300` redraws the archived figures at print resolution. Successful exports and plots return the output path, byte count and SHA-256. Existing files are protected unless you pass `--force`.

`--progress` writes progress to stderr alongside any library diagnostics. Check both the exit code and the returned `state`. A successful check can be `waiting` for public products. `run`, `execute`, `replay` and `check-images` return exit code 1 for a failed run and still print its state and ID. Other command and input errors return a nonzero exit code and a JSON error on stderr. Ctrl-C requests a pause of an active search and exits with code 130.

## Commissioning and survey products

Use `inventory` to inspect a selection before downloading. It queries public MAST metadata, lists products and reports coverage gaps. It creates no run. With `-o` it saves a reusable manifest and returns a file receipt plus the query audit. Read `audit.bytes` for the combined product size. The top-level `bytes` is the size of the saved manifest.

```sh
python scripts/roman.py inventory commissioning --product image -o output/commissioning-images.json
python scripts/roman.py inventory archive --program 1420 --detector WFI06 --band F146 --product image \
  --start-utc 2027-02-12T00:00:00Z --end-utc 2027-02-14T00:00:00Z \
  --max-exposures 300 -o output/survey-images.json
```

For a nonempty inventory, `--manifest FILE` uses that selection in place of a fresh query. The inventory records metadata revisions. The completed run adds checksums of downloaded products. If the inventory is empty, use a dated archive query to check again later. An empty selection has no data to replay.

The [sky history tool](roman-sky.md) locates earlier detector data across programs using coordinates or an observed result ZIP. To select exact exposures in one band, program and detector, pass `--dataset FILE_SET_NAME` once per ID, up to 200 times. Use bare WFI file set names, without the product suffix. This option infers visit IDs, excludes unrequested exposures in the same visits and cannot be combined with a UTC window or manifest input. Check both `audit.absent_datasets` and `audit.missing_products` after a complete scan.

```sh
python scripts/roman.py run commissioning --product catalog --cache runtime/roman-cache \
  --max-sources 1000 --workers 4 --progress
python scripts/roman.py run commissioning --product image --cache runtime/roman-cache \
  --max-sources 100 --progress
```

Commissioning selects the 11 planned field 3 visits of program 1054, detector WFI06, band F146. The public products available at query time can be fewer than the planned 37 exposures. Use `show` to check warnings. The short commissioning series tests ingestion, timing and photometry. It cannot establish a multi-day repeating orbit.

`catalog` uses the per-exposure catalog products. `image` extracts photometry from calibrated Level 2 ASDF images and can retain localization data. Image downloads are much larger. Check available storage before raising `--max-exposures`. A local `--psf FILE` supplies an RST1PASS STDPSF library matching the selected detector and filter.

Image runs default to `--ramp-policy recovered`, which accepts clear pixels and pixels carrying only the jump-detection bit. Use `strict` to require a clear primary data-quality mask. For sensitivity tests, `partial` additionally accepts the saturation bit with or without a jump. The `uniform` option adds the DUMO plane to the count rate and retains the recovered mask. It needs compatible DN/s products and uses the original errors as proxies. See the [reader guide](roman-wfi.md) for limitations. All policies exclude pixels marked unusable, pixels with additional quality flags and invalid measurements. Compare depths and source positions with strictly masked data before interpreting a signal.

Choose one UTC interval or one or more exact 19-digit visit IDs. The interval includes its start and excludes its end. Preserve any leading zeroes on visit IDs. The following examples show a survey window and a commissioning visit.

```sh
python scripts/roman.py run archive --program 1420 --detector WFI06 --band F146 --product image \
  --start-utc 2027-02-12T00:00:00Z --end-utc 2027-02-14T00:00:00Z \
  --max-exposures 300 --sources stars.csv --max-sources 500 \
  --cache runtime/roman-cache --progress
python scripts/roman.py run archive --program 1054 --detector WFI06 --band F146 \
  --visit 0105402002001002003 --visit 0105402002001002009 \
  --ra-deg 268.252373401 --dec-deg -29.290431554 --cache runtime/roman-cache
```

At the commissioning image size, 300 images would transfer about 67 GB. Supply `--ra-deg` and `--dec-deg` to both inventory and search for a single pointing. A source roster alone does not limit the selection of files. Review the [release guide](roman-release.md) before starting. Use [partition selection](roman-subset.md) for stable-ID time series, [window combination](roman-combine.md) to build a longer baseline, [injection tests](roman-sensitivity.md) for measured backgrounds and [follow-up planning](roman-windows.md) to convert predictions for a ground site.

`--ra-deg` and `--dec-deg` select exposures covering a sky position. To measure a particular star, supply a CSV or Parquet roster via `--sources`. Its required columns are `source_id,ra_deg,dec_deg`, with ICRS degrees. Optional columns include `f146_mag`, `radius_solar`, `mass_solar` and the proper-motion triplet `ref_epoch,pmra_masyr,pmdec_masyr`. Use a Julian year and milliarcseconds per year. Raise `--max-sources` to cover your roster. Without a roster the generic archive mode selects sources from the data.

To analyze local Level 2 images directly, supply the files in place of a MAST query.

```sh
python scripts/roman.py run archive --images data/*_cal.asdf --sources stars.csv \
  --max-sources 500 --offline
```

## Repeat a completed WFI search

Use a **full run ZIP** from a completed MAST archive or commissioning search. Substitute its ID for `RUN`. Export a specific completed revision with `--revision N`. The ZIP includes the target roster, reference star selections, detector settings and checksums. Keep it private. A single-result ZIP is for reviewing one signal. An inventory alone lacks the original analysis and product checksums.

```sh
python scripts/roman.py export RUN -o output/pilot.zip
python scripts/roman.py replay output/pilot.zip --cache runtime/roman-cache \
  --workers 4 --progress --pretty
```

`replay` creates a fresh local run. By default it makes no network requests. Supply the existing product cache or place the original files directly under `--cache` with their original names. The ZIP contains no raw exposures. To allow downloads of missing public products, add `--download`. A changed product fails verification even when the archive filename is unchanged. If the original reduction used an external PSF, supply the same bytes with `--psf FILE`.

The command reads only the necessary JSON records without extracting the ZIP or executing its contents. It checks the configuration, recipe, product metadata and SHA-256 receipts. Use a trusted export because checksums alone cannot establish who created it. Unsupported inputs include older exports without a replay recipe, incomplete revisions, local image uploads, ZIPs over 256 MiB and runs exceeding the JSON limits of 1 MiB each for run and configuration, 64 MiB each for manifest, provenance and ledger, and 128 MiB in total.

The new run uses the current worker and the saved science settings. It starts with watches and automated catalog checks disabled. It omits reviews, historical queries, user fits and linked catalog-to-image comparisons. The workspace retains the manifest under `.replay` and the reference measurements in `replay-origin.json` under the new run ID. After a pause or recoverable failure, keep the same workspace, cache and PSF, then use `action NEW_RUN resume` and `execute NEW_RUN`. The ZIP can be moved after creation.

Read `replay` in the command response or `show NEW_RUN`. `comparison_path` points to the full one-to-one matches, missing signals and additional signals. The summary compares the entire search, independent of any `show` filter or review decisions.

- `same_extraction_settings` compares the source list, comparison stars, image mask and PSF identity. `same_search_settings` compares the effective transit and lens settings. `software` reports worker versions, changed package versions and changed source files.
- `same_search_values` compares saved search measurements, including null and failed searches. `identical` counts signals with equal source, type, time standard, epoch, period, duration, signal-to-noise ratio, depth, number of events and measurement counts. Review decisions, revision numbers and result IDs are excluded.
- `recovered` also counts nearby events of the same type for the same source and time standard. Event centers must agree within half the shorter duration. Periodic transits require periods within 0.1% and the wrapped phase offset plus accumulated drift across the original events must fit that same window. Examine each mismatch in the comparison file. A repeat detection tests reproducibility and provides no independent confirmation of a planet.

## Time series and benchmarks

```sh
python scripts/roman.py run upload --curves observations.csv --search both \
  --min-period-days 0.5 --max-period-days 20 --workers 4 --offline
python scripts/roman.py run upload --curves stars.parquet --search transit \
  --mapping '{"time":"midpoint","error":"sigma"}' \
  --defaults '{"time_system":"BJD_TDB","band":"F146"}' --offline
python scripts/roman.py run benchmark --trials 12 --include-pixels --seed 1420 --offline
python scripts/roman.py run benchmark --curves measurements.parquet --trials 24 --offline
```

Use one measurement per row in UTF-8 CSV or flat Parquet. The minimum header is

```csv
source_id,time,time_system,band,flux,error,exposure_s,quality
```

- Supply the absolute midpoint in days and a consistent time system for each source. Supported labels are `BJD_TDB`, `JD_TDB`, `MJD_TDB`, `JD_UTC` and `MJD_UTC`. A label alone does not convert times.
- Use linear flux and its positive uncertainty in the same units. Supply exposure duration in seconds. A quality mask of 0 marks usable points. Retain quality flags on excluded observations.
- Optional columns include `exposure_id`, `flux_unit`, `flux_kind`, `reference_flux` and the stellar metadata above. Signed difference photometry uses `flux_kind=difference`. Transit depth requires a measured reference flux.
- Map canonical names to external columns with `--mapping`. Set `--defaults` only for known constants absent from the table. Neither option converts units.

Use `show RUN` for the benchmark summary and `export RUN -o output/benchmark.zip` for the trial records. With `--curves`, injected signals use the supplied observing windows and backgrounds. Existing variability can trigger alerts in controls and obscure injected signals. Include quiet, independently screened backgrounds and inspect the control trials. The pixel option exercises a separate synthetic image test. Injection recoveries and control alerts describe the tested scenarios. They do not give the probability that an individual candidate is a planet.

## Reuse settings

`--request` accepts a JSON file or an inline object. Keep the run settings in `config` and local files and advanced search settings in `local`. For example, save this object as `search.json`.

```json
{
  "config": {
    "mode": "upload",
    "search": "both",
    "max_sources": 1000,
    "max_period_days": 20
  },
  "local": {
    "curves": "observations.csv",
    "workers": 4,
    "offline": true,
    "transit": {"max_signals": 3},
    "lensing": {"min_delta_chi2": 100}
  }
}
```

```sh
python scripts/roman.py run --request search.json --progress
```

Relative paths resolve from the working directory at creation. Command options replace the corresponding fields, including entire nested override objects. A positional mode must match `config.mode`. `--mapping`, `--defaults`, `--transit` and `--lensing` also accept JSON files. Advanced parameters correspond to [TransitConfig](../services/worker/app/roman/transit.py) and [LensConfig](../services/worker/app/roman/lensing.py). Keep a copy of your exact request and the original inputs for reproducibility. `--workers` selects 1–32 concurrent source searches, default 1. Numeric library threads default to one unless explicitly set in the environment. Downloads have independent limits.

## Run control and review

Replace `RUN` and `RESULT` below with the returned IDs. `create` accepts the same analysis settings as `run` and stops after queueing. `execute` performs one foreground cycle. No local daemon is installed.

```sh
python scripts/roman.py list
python scripts/roman.py status RUN
python scripts/roman.py action RUN pause
python scripts/roman.py action RUN resume
python scripts/roman.py execute RUN --progress
python scripts/roman.py show RUN --filter all --offset 0 --limit 50
python scripts/roman.py show RUN --filter unreviewed --q star
```

Use `action RUN cancel` to stop the run and retain completed work. `action RUN refresh` queues a fresh check of a complete, waiting or failed archive selection. A run with a saved manifest remains tied to its selected products. Follow either `resume` or `refresh` with `execute RUN`. On a dated program 1420 run, `--watch` records when a rolling archive check is due. Each local `execute` checks at most once when due. `action RUN stop_watch` disables further checks.

`show` defaults to detected signals in the latest available revision. Running or paused searches may have partial ledgers. Check `state`, `counts` and warnings. Use `show RUN --revision 1` to inspect the first revision and `export RUN --revision 1 -o output/first.zip` to save that ledger. Earlier result IDs remain valid after a refresh and already identify a revision. `--filter all` includes null searches and failed sources. Use `transit` or `lensing` for signal families, `rising`, `anomaly`, `counterpart`, `check_field` or `inconclusive` for the automated assessment, and `unreviewed`, `follow_up`, `uncertain` or `rejected` for human decisions. Read the flags, counts, time system, alternatives and diagnostics before acting on a result.

```sh
python scripts/roman.py inspect RUN RESULT --pretty
python scripts/roman.py review RUN RESULT follow_up --note "Check the next predicted event."
python scripts/roman.py catalogs RUN RESULT
python scripts/roman.py historical RUN RESULT
python scripts/roman.py ogle RUN RESULT
python scripts/roman.py plot RUN RESULT --kind history -o output/history.png
python scripts/roman.py plot RUN RESULT --kind field -o output/positions.png
python scripts/roman.py calibrate RUN RESULT --trials 99 --seed 1420 --progress
python scripts/roman.py follow-up RUN RESULT later-observations.csv
python scripts/roman.py fit RUN RESULT --t-e-days 0.6 --u0 0.12
```

- Review decisions are `unreviewed`, `follow_up`, `uncertain` and `rejected`. Omitting `--note` keeps the existing note. An empty string clears it.
- `catalogs` permits public queries at this sky position. `--catalog-checks` at creation opts in for a shortlist. Use `--offline` when creating a run to prevent network queries. Supply local catalogs with repeated `--snapshot PATH`. A missing match cannot establish novelty.
- After `catalogs`, use `historical` for an observed star with coordinates and an unambiguous ESO VIRAC2 counterpart. This permits a query for historical infrared measurements unless the run is offline, in which case only cached responses are available. Inspect `historical.status` and the flags before interpreting a possible period. Check daily and yearly aliases and the half and double periods. Request `--kind history` only if `inspect` includes `history` in `plots`. If a catalog update changes the association, the previous evidence is archived and the current historical check is cleared.
- For a nearby published bulge eclipsing binary, [compare the optical eclipse timing](roman-ogle.md) using `ogle`. Retrieve the OGLE-IV series online or use a saved file on an offline run.
- Use `calibrate` for a periodic transit. This shuffles blocks of residuals within observing stretches and reruns the period scan. Choose 1–10,000 trials. Local defaults are 99 trials and seed 1420. `--block-days` sets a target duration for the blocks. The test uses a data-dependent duration when omitted. Inspect `calibration.status`, coverage, exceedances, confidence interval and flags. With 99 trials the smallest reported p-value is 0.01. It is conditional on the star, filter, period grid, masks and detrending. It excludes the additional trials across stars and revisions and cannot establish planetary origin.
- Use `follow-up` for a periodic transit or fitted lens and a later CSV with the same source ID, time system and detection filter. Supply up to 8 MiB of canonical CSV for one source, with observations beyond the original baseline. This tests the prediction on new measurements. If both positions are present they must agree to within one arcsecond.
- Use `fit` for a lens signal. Optional `--epoch` and `--anomaly-epoch` use absolute days in the original time system, `--t-e-days` uses days and `--u0` uses Einstein radii. Pass `--no-binary` to omit the binary fit.

### Check a catalog signal on images

For a WFI catalog signal with a measured sky position and detector exposure IDs, `check-images` starts a linked, single-target run on the matching calibrated images. Inspect `can_check_images` first. The default limit is 48 exposures and the local maximum is 1,000. A smaller limit samples the event and surrounding baseline. This example uses an existing Level 2 image inventory and cache.

```sh
python scripts/roman.py check-images RUN RESULT --max-exposures 24 \
  --manifest output/commissioning-images.json --cache runtime/roman-cache \
  --ramp-policy strict --offline --progress
python scripts/roman.py inspect RUN RESULT --pretty
```

Omit `--manifest` and `--offline` to permit a MAST query and image downloads. Use `--psf FILE` for an external PSF library. Check the returned image run ID and `paired_photometry` on the original result for coverage and the comparison at the original event time. A weak or missing image detection can reflect limited coverage. These products share exposures, so agreement alone cannot establish planetary origin.

The command line records evidence and decisions locally. It has no command for automatic publication, registration or external alerts.
