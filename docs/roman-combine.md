# Combine Roman observing windows

Use `scripts/roman-combine.py` to search a longer baseline from two or more completed WFI runs. It reads the original catalog or calibrated image products, selects fresh comparison stars and recomputes photometry and ensemble corrections across the combined exposures. The worker then runs one new search. A shared exposure contributes once, even if it appears in several runs.

## Choose compatible inputs

Activate the [local worker environment](roman-cli.md#first-offline-search). Download the full run ZIPs from the site or export completed revisions using the [Roman CLI](roman-cli.md). Two distinct revisions of one run are allowed. For example, replace `EARLY_RUN` and `LATE_RUN` with the local run IDs.

```sh
mkdir -p output
python scripts/roman.py export EARLY_RUN --revision 1 -o output/early.zip
python scripts/roman.py export LATE_RUN -o output/late.zip
```

- Choose full archive or commissioning run ZIPs with replay recipes, metadata revisions and SHA-256 receipts. A target evidence bundle, inventory, uploaded light curve or raw ASDF directory cannot serve as a run export. The same [ZIP checks and limits as replay](roman-cli.md#repeat-a-completed-wfi-search) apply. Keep the originals private. The reader uses only bounded JSON records and never extracts files or executes bundled scripts.
- Match the program, WFI detector, filter and product. Combine catalog windows with catalog windows, and calibrated image windows with image windows. For images, use the same ramp policy. If the inputs used an external PSF, pass its original file with `--psf FILE` on each command.
- Match the full target list, including source IDs, coordinates, proper motions and stellar metadata. Row order and the roster file checksum may differ. For future searches, use one fixed roster across windows. Independently detected target lists can differ even on similar pointings.
- Keep the same search family, period limits, signal-to-noise threshold and effective transit and lens settings. The worker must support the recorded settings. Original source and exposure caps can differ. The union supports up to 100,000 unique exposures.
- If an overlapping detector exposure has conflicting metadata or bytes, the command stops before any transfer. Reprocess the affected original windows against a consistent revision. Different exposure IDs with identical bytes are also refused.

## Preview and execute

Preview only reads the ZIPs and checks the cache. It creates no run and makes no network requests. Supply either the structured product cache or a directory containing the original files under their original names. Every product must match the saved SHA-256.

```sh
python scripts/roman-combine.py output/early.zip output/late.zip \
  --cache runtime/roman-cache --pretty
```

Read `combination.unique_products`, `duplicate_products`, `span_days`, `largest_gap_days`, `missing_products` and `transfer_bytes`. The span includes gaps. Exposure seconds measure scheduled integration time across the supplied products. Usable measurements can be fewer for individual stars. The command never queries MAST for additional exposures or fills gaps in the selection.

With all bytes available, start a fresh run offline.

```sh
python scripts/roman-combine.py output/early.zip output/late.zip \
  --cache runtime/roman-cache --execute --workers 2 --progress
```

To permit missing public products to be downloaded, add both `--download` and `--max-bytes N` to that execution command. Set `N` to the approved science payload in bytes. The cap applies to the advertised size of all missing unique products, excluding metadata and transport overhead. A partial file is charged at its full size. If the selection exceeds the cap, no transfer starts. Each missing product gets one attempt before analysis. A transfer failure stops the pass and keeps verified files in the cache. The worker always analyzes the frozen selection offline.

Use `--workspace DIR` for a different local workspace, default `runtime/roman`. The original runs, reviews, catalog associations and fits remain untouched. Once the new run exists, it supports the usual [pause, resume and inspection commands](roman-cli.md#run-control-and-review). Keep the cache, any external PSF and the manifest under `WORKSPACE/.combined/` in place.

## Interpret the result

Inspect the new run with `python scripts/roman.py show NEW_RUN --filter all --pretty`. Check the time standard, sampling, off-event baselines and quality masks. The new reduction selects its own comparison stars. Mixed pipeline versions or calibration reference contexts can introduce offsets. The worker starts from the published calibrated products and does not redo detector calibration.

The returned `combination.manifest_path` and a fresh full run export retain `manifest.json` data under `audit.combination`. Its `inputs` list includes each original run ID and revision, ZIP and provenance hashes, selection and recipe checksums, software information and zero-based `product_indices` into the joint manifest. Keep the original ZIPs for the complete parent provenance. The joint run has its own new ID and independent review history.

A joint refit uses the observations that suggested the signal. It cannot establish an independent detection, predict already fitted observations or demonstrate planetary origin. To test an earlier prediction, use [follow-up](roman-cli.md#run-control-and-review) on the original run with later measurements held out from that fit. Check apparent periodicities across gaps and revisit changes in baseline or calibration before interpreting them.
