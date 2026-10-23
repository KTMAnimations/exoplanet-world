# Run reliability audit — 23 October 2026

Scope: recent production worker/web journals, retained reduction-attempt logs,
current worker and website job states, and upload → preparation → reduction →
browser checkpoint/result-sync paths. Production investigation was read-only.
Existing unrelated local edits were preserved in the canonical checkout. After
they landed as 00412de, the combined version was rebuilt and tested again.

## Findings and changes

| Finding | Evidence | Change |
| --- | --- | --- |
| Completed observations repeatedly requested FITS cleanup on every dashboard poll | 62,046 `submitted-inputs` POSTs in six hours; 1,392 matching failed requests during worker downtime in the 12-hour web log | Coalesce concurrent requests by observation and receipt; retry failures after one minute and successful durable queue requests after one hour. Bounded process-local cache; no retention-policy change. |
| Discovery recovery delayed every worker endpoint | Seven recorded restarts spent 35–56 seconds between waiting for startup and becoming available | Start Discovery recovery outside the reduction API startup path. Discovery alone returns 503 with Retry-After until recovery completes. Retry startup errors and join recovery before shutdown. |
| Full-file checksums were computed repeatedly inside WASM on large LCO sequences | Active 1,689-frame run spent over 15 minutes in verification | SHA-256 can use Node's native cryptography over the *same open NODEFS descriptor*, with bounded memory and before/after file-identity checks. Every byte remains checked; no numerical computation moves out of the shared engine. Browser/MEMFS use the existing Python hash. |
| Browser startup and scientific HTTP requests could wait indefinitely | No bootstrap/RPC startup deadline or synchronous XHR timeout | Bound initial worker startup at three minutes; release pending operations and retain source/review on startup or message-deserialization failure. Bound scientific HTTP retries to one 65-second deadline, retry only GET, and bound progress/result account requests. Long fits are not subject to the startup deadline. |
| A bad optional download cache could stop science initialization | Cache access errors propagated; corrupt cached source required a manual reload | Treat cache storage as optional; replace a corrupt bundle from the network and verify it before loading. Retry transient asset failures; bound response-body reads. |
| Storage errors could strand browser activity or mislabel a finished fit as a reduction failure | Initial run-state save happened outside recovery; checkpoint/display failures shared the computation-failure catch | Release activity when the pre-run save fails. After computation completes, preserve the successful result and its retryable sync state even if saving/display fails. Preserve in-memory artifacts/checkpoint; do not rerun photometry. |
| Failed preparation lost its traceback | Setup log lived in a deleted temporary directory | Retain `science-preparation.log`, archive it with prior attempts, and report runtime setup stages/timing. |
| New browser attempts could remain unregistered until result upload | Starting a fit clears registration; the heartbeat previously skipped unregistered attempts | Register and publish running status when computation starts, without blocking local work on account connectivity. Retry registration after outages and preserve completed-result save errors when older heartbeats finish. |
| The exact aperture-mask cache was disabled by later initialization | `install_serial_runtime` replaced the intended photometry context with a no-op | Keep the cache enabled at the actual reduction entry point in both hosts; a fresh-interpreter regression exercises that boundary. |
| Large-image alignment could exhaust WASM memory | The active 1,689-frame run failed at 04:19 UTC in `transformation`: a 2048 × 2048 image required a 797 MiB median-partition temporary | Keep the existing exact, chunked alignment median enabled in both hosts with one worker. Disable only its optional thread pool; preserve pixel values and alignment behavior. |

The previously reported public-reference failure was the IERS network request
fixed in f126674/c334ef5. Retained older IndexError traces came from exhausting
frames without a usable target; current guarded target initialization already
rejects this explicitly. Current durable job tables contained 37 successful,
five review-ready and one running observation, with no outstanding error text at
the initial audit. During the investigation that running observation failed in
the large-image alignment fallback described above. Those rows do not preserve
every past browser failure.

## Validation

- The combined version passed 542 web tests; the subsequent handoff-storage
  and registration regressions passed in the complete 61-test browser execution suite. Lint,
  Next type generation and TypeScript checking passed.
- 41 lifecycle, integrity, runner and scientific-protocol tests passed. The
  combined version passed 49 aperture-cache, preparation, lifecycle and transport
  tests; all six scientific-protocol tests passed, including the new retained
  preparation-failure log regression.
- 131 additional inspection, LCO, frame preparation, Discovery and retention
  tests passed on the first run. The disk-exhaustion test was rerun with its
  intended default storage reserve (the first invocation incorrectly overrode
  that reserve to zero); it passed. The complete LCO file plus six browser
  transport tests passed (37 tests).
- Actual Chrome and WebKit dedicated workers both timed out a deliberately
  stalled synchronous XHR and successfully issued the next request.
- Actual pinned Pyodide/NODEFS integration: 32 MiB file, nonzero offset, EOF,
  MEMFS fallback and pathname replacement all returned exact expected hashes.
  First-file check: native host 0.024 s versus WASM 0.116 s on the laptop, roughly
  4.8× faster. This measures checksum work only, not total run speed.
  The verified Linux ARM64 release returned identical hashes in 0.024 s native
  versus 0.174 s WASM, roughly 7.2× faster for that same checksum workload.

- Complete 44-frame reduction: calibrated pixels, PSF arrays, selected
  photometry, final fit inputs, light curve and posterior parameters match
  exactly between the production Node host and Chromium worker, before and after
  integrating 00412de. After correcting cache activation, the full reduction
  again matched across hosts and matched the preceding uncached run exactly.
  All 11 aperture-cache tests passed, including the actual initialization path;
  the cache constructs 20 exact masks for a 380-trial grid without caching pixels.
  The complete alignment/aperture suite passed 19 tests, including serial-runtime
  activation, exact medians across data types/nonfinite values, and restoration.
  The actual Node-hosted WASM runtime and WebKit worker both passed the forced
  2048 × 2048 EXOTIC alignment fallback twice, checking every median against an
  independent analytic fixture and exercising the bounded reference cache.
- WebKit passed the complete browser integration suite: fitting repeatability,
  plate solving, calibration, target checks, review/IndexedDB restoration, source
  reconnection, stopping a run, archive handoff and storage migration.
- An acknowledged server handoff retains server ownership even if the subsequent
  browser-state save fails; its regression test also confirms the worker stops.

Commands: `npm test`; `npm run lint`; `npx next typegen && npx tsc --noEmit`;
`node scripts/test-science-integrity.mjs`; `node scripts/test-science-alignment.mjs`;
`python scripts/test-browser-transport.py`;
`python scripts/test-science-parity.py --output <isolated-fixture-directory>`;
`python scripts/test-browser-runtime.py --browser webkit`.

## Operational limits

The production host has two CPUs. Large nights still require substantial serial
image and fitting work in the shared scientific engine. External archives and
catalogues can still be unavailable; bounded retries preserve clear recovery,
not guaranteed upstream availability. Closing a browser mid-calculation still
interrupts its worker. If browser storage is exhausted, completed in-memory
results must be synced/downloaded before closing the tab.

Deployment follows the normal committed-main native release path and must wait
for active observations; no database recovery, cancellation or observation-data
rewrite is part of this change.
