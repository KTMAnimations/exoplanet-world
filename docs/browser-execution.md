# Browser execution

**Local** is the default on New reduction. The original file is saved in browser storage and the review opens at `/observations/<id>`. Python, Node and the desktop helper are not needed.

Inspection, previews, frame exclusion, star measurement, comparison suggestions, field tracking, CCDProc calibration, EXOTIC photometry, limb darkening, fitting and plots all run in a dedicated Web Worker on WebAssembly. Original FITS stay in browser storage. Job metadata and validated results sync to the account. AAVSO submission stays on the website.

## Local and Server

- The Local / Server choice applies to the next computation. Switch when no transfer, solve, save, submission or reduction is running. Exclusions, stars, settings and plate solutions follow the observation.
- Choosing Server for a browser-only upload sends the original file, checks size and SHA-256, and inspects it under the same ID. WCS transfers validate frame identity, dimensions and projection, and catalog identifications are regenerated. No new solve is needed.
- Choosing Local on a server observation (including archive imports once ready) downloads the originals and syncs under the same ID. Transfers are owner-scoped and checksum-bound, and cannot claim running, submitted or deleted observations.
- File size never changes the location. Failed transfers and browser reductions keep their inputs and never start a server reduction.
- A local copy can reclaim its owner-bound identity without downloading again, even if the server copy expired. A metadata refresh needs identical ordered FITS hashes.
- Native LCO imports transfer their files one by one with manifest, sizes and per-frame SHA-256 checked. Interrupted downloads resume.

## Plate solving

Same **Plate solve** control on both hosts. Local first tries a catalog-guided match against public Gaia positions. A solution needs at least 12 distinct stars, wide coverage and held-out astrometric residuals, and both image orientations are tried. If it fails, one reference frame (up to 16 MP, headers removed) goes to the server's ASTAP/Astrometry.net. The toggle shows Server meanwhile. Saved transforms are checked against frame, dimensions, calibration and revision before use.

## Runtime and storage

- The science runtime downloads on first use. The Python interpreter and wheels are hash-pinned and precompressed in CI. Workspace, worker and manifest use content-versioned filenames, resolved through an uncached bootstrap manifest, so an old worker never pairs with a new page.
- Public catalogs, PHOENIX spectra and ephemerides come through an authenticated relay that carries public bytes only. No images go through it.
- Originals stream into OPFS. IndexedDB holds file references and review/result snapshots. Committed disk state wins over older snapshots.
- The filesystem is pinned SQLite WASM 3.54.1 on the OPFS SyncAccessHandle pool: 64 KiB blocks, 8 MiB page cache. Each science command commits before it returns, and SQLite recovers to the last commit. Storage errors become Python I/O errors and stop the worker. No cross-origin isolation or SharedArrayBuffer is needed.
- ZIPs (including ZIP64, up to 10,000 entries) are read from file slices and mounted read-only. Images up to 16.8 MP work. Arrays, masters and the fit still need RAM.
- Storage estimates are advisory (Chromium may report `usage + 10 GiB`). A failed write keeps the last checkpoint. Private sessions may have much lower limits.
- The tab must stay open and the computer awake (a screen wake lock is requested). A reload, crash or memory pressure interrupts the run, and fits do not resume. **Restore observation and edit** starts a fresh worker from the saved review. **Reconnect original file** replaces an unreadable file, and must match the checksum when one is known.
- Browser storage can be cleared. Download important results. Deleting browser files keeps synced results. Deleting a website run stops the browser recreating it.
- Each observation has its own worker and an exclusive Web Lock, so several can run in separate tabs. The same observation cannot open in two tabs. **Stop** reaches the active executor, including one in another tab.
- Frame review uses two interpreters when there are at least four logical cores per observation, 4 GiB or no memory estimate, at least twelve remaining frames totalling 16 MP, and calibration inputs under 128 MiB. The owner worker commits results. Foreground work cancels optional preparation. The timeline caches previews in memory and in session-scoped IndexedDB records that expire after a day.
- Comparison analysis is checkpointed first. A plate solve, catalog retry or EXOTIC run stops it.

## Engine

The browser runs upstream EXOTIC 4.3.1. Pyodide 0.26.4 supplies Python 3.12.1 and NumPy 1.26.4. Photutils 2.0.2, SEP 1.4.1 and UltraNest 3.6.5 are compiled to WASM. Versions of LDTk 1.8.6, LMFit 1.3.4 and Uncertainties 3.2.3 match native. Native thread and process accelerators are off, LDTk runs without Numba, and PHOENIX uses the observatory's HTTPS mirror. A missing UltraNest extension is a setup error. There is no Dynesty fallback.

Candidate counts, frames and the fit are never reduced in the browser. Server and desktop Python run the same bundle in a Node process, so numerical calibration, registration, photometry and fitting use one pinned runtime everywhere. See scientific-review.md for seeds and parity checks.

`sampling-protocol.json` accompanies each new reduction and syncs with it. It records the sampler, budget, library versions, parameter order, and SHA-256 of each fit's inputs, priors, bounds and starting random state.

## Build

`npm run build:browser` writes `public/browser`, and normal builds include it. The Python bundle holds selected application source and hash-pinned public dependencies with licenses, minus test fixtures, notebooks and docs. Runtime observations and private settings are never packaged. `services/browser_runner/wheels/manifest.json` has wheel and source hashes. `scripts/build-browser-wheels.py` rebuilds them.

Account sync uses `EXOPLANET_WORLD_LOCAL_EXECUTION_ENABLED=true` and the local-execution schema. Browser sessions use the HttpOnly login cookie and same-origin checks, with results bound to account, device and attempt. No pairing code is needed.

## Tests

- `python scripts/test-browser-runtime.py`: real Chromium/WASM tests of Photutils, CCDProc, UltraNest, tracking, storage, cancellation and restore. `--browser webkit` runs Safari's engine. `--live` runs the full CLI with live NASA/PHOENIX downloads and the native importer (needs worker dependencies and `PYTHONPATH=services/worker`). Test requirements: `services/browser_runner/requirements-test.txt`.
- `python scripts/test-browser-workspace-locks.py`: Web Locks, IndexedDB, cross-tab Stop and older-tab compatibility, with stubbed science.
- `python scripts/test-observation-workbench.py --parallel --fixture <dir>`: clicks through review and Start/Stop with two real workers.
- `node --test scripts/test-browser-disk-store.mjs scripts/test-browser-disk-filesystem.mjs`: binary I/O, sparse offsets past 15 GiB, ZIP extraction, mmap, recovery from write failure.
- `python scripts/test-browser-disk.py --browser chromium|webkit`: OPFS reads and writes and worker recovery over 1 GiB.
- `python scripts/test-browser-large-input.py --input PATH --output PATH`: download and resume, verification, inspection and pixel comparison against the server WASM host on a private archive copy. `--selection PATH` adds centroid and aperture comparison. `--handoff` adds server/local transfer, refill, refresh and changed-original rejection. Keep private inputs out of Git.
- `python scripts/test-auto-queue-browser.py --origin http://localhost:<port> --fixture <dir>`: auto mode in Chromium against `next dev`. `--lanes 4 --nights 4` checks four run at once and never more. `--lanes 0` leaves the count to the computer. `--filter ''` keeps the unlisted filter so both stop at "Needs review". `--account` starts from an import still downloading. `--reload` checks recovery after a reload.

## Auto mode

Off by default in each browser. The switch is at the top of Observations and New reduction, and turning it on retries stopped observations. Every observation with data that has not run joins a queue (`src/lib/auto-queue.ts`), as does each ZIP added. Rows in Observations show place, progress or the reason it stopped. Downloaded observations go before ones still downloading. The queue never submits.

Lanes (`AutoQueueRunner`, `AutoLane` in `src/components/auto-queue.tsx`):

- `autoCapacity` is logical cores minus two, at most six, and one on three cores or fewer.
- `autoWeight` estimates peak memory from bytes per frame: 0.6 up to about 1.5 MP, 1.2 up to 6, 2.5 above. Unopened archive nights use 0.6 for MicroObservatory, 2.5 for LCO, 1.2 otherwise.
- `currentAutoItems` takes observations oldest first while the weight sum stays within 4 (8 GiB or more), 2 (4 GiB or unknown) or 0.75 (less). The first is always taken. One that does not fit holds back the ones behind it. Started work is never displaced.
- The last try of a browser run, and a run interrupted twice, runs alone (`autoAlone`). `AutoWatchdog` does not count the wait.
- One server run is sent at a time and takes no browser lane.
- `localStorage["exoplanet-world:auto-lanes"]` set to a digit overrides the lane count.
- `coresPerObservation` in `src/lib/local-compute-budget.ts` gives each run its share of cores. The second frame-check interpreter, plate-match worker and two-worker solve start only when the share is big enough.

Steps: flagged frames are excluded, the plate solution is awaited, the located target and suggested comparisons are kept, confirmations are ticked and EXOTIC starts. With the page open, the page does this in view (with a "Review it myself" button). Otherwise the queue mounts the review hidden (`headless`). `AutoHost` lets only one copy act. Where a person is needed (unlisted filter, no plate solution) the row says "Needs review" and the queue moves on.

Hidden tabs round timers up to a second, so short waits use `backgroundTimeout`. The hidden review skips playback images (`x-frame-playback: none`, `playback: false`).

Archive lists: "Add to queue" stores a pick in the browser (`AutoImport`, up to 2,000) and sends nothing. The queue imports one at a time, keeping at most three unrun observations ahead. The server accepts five waiting imports on the worker and ten unopened per account. A refusal for lack of room retries after 30 seconds. A pick shows as a "queued" row with a remove button. One the server refuses shows "not imported" with the reason. A dataset waiting or running reads "In the queue". One in the workspace reads "Import again" and asks first. The queue waits for the account record to say "ready" before asking for an import's files.

Failures (`autoFailure`):

- Data problems (target unmeasurable or saturated, no transit, too few frames or measurements, bad frame times) are not rerun and read "bad data" with the reason.
- Missing fit parameters and similar read "Needs review".
- Anything else reruns up to two more times (imports after a one-minute pause). The first try after a failure keeps its place, since one outage fails every run at once.
- **Try failed again** requeues failed observations and unimported picks with a fresh count. A requeued observation reads "ready".
- A page running replaced program files reads "Reload this page to continue".

The queue, picks and saved copies survive reloads. The observation in progress reopens, and a run cut off mid-EXOTIC restarts, up to eight times. The queue waits until the saved-copy list has loaded. The pop-out window shows one "Auto queue" entry while there is work, opened by a click.
