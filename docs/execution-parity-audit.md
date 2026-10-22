# Observation execution audit

Audited 21 October 2026. Server and browser observations now render the same
review, running, stopped, failure and result components at `/observations/<id>`.
The execution choice selects the transport and computing host. Existing server
controls and layouts are retained. Factual copy differs where needed: browser
reductions require the tab to remain open; server reductions continue after leaving.

## Corrections

- Active execution ownership overrides a saved preference or URL parameter.
  Browser records without cloud execution metadata are not classified as server jobs.
- Stop cancels the browser worker directly, retaining its source and checkpoint.
  An account-scoped acknowledged channel can reach the workspace in another tab.
  Server Stop continues to use the existing cancellation endpoint.
- Follow-up on 22 October: workspace ownership is per observation, with separate
  workers for concurrent local runs. Opening another observation cannot mark a
  running one interrupted or cancel its worker. Duplicate tabs for the same
  observation remain excluded; older account-wide locks are respected until
  their tab finishes and reloads. Saved status changes propagate across tabs.
- Remove upload, deletion confirmation, restore/edit, result plots, downloads,
  saved transit parameters and submission entry use the common interface.
- Handoffs preserve frame exclusions, selected frame/list, reference, stars,
  settings and checked WCS. Older drafts acquire the optional image-scale field
  without discarding the rest of their review.
- Reference calibration/solving cannot silently swallow review navigation clicks.
- Image scale is shared and explicit; local execution honors a manually entered
  value. No angular scale is invented when the header has none.
- Plate-solve labels describe the action. Automatic local solving first attempts
  an independently validated Gaia pattern match; the approved one-frame installed
  server solver remains the fallback. The toggle reflects active assistance.

## Science

All final nested fits use EXOTIC 4.3.1, compiled UltraNest 3.6.5, the same
Pyodide numerical libraries, seed 20261021, 200,000-call budget and upstream
convergence defaults. Native Python invokes that same bundle in a Node child;
browser execution invokes it in its worker. Native image processing remains in
its existing shared Python implementation. Missing or mismatched sampler assets
fail explicitly. Dynesty is not an alternative fit path.

For identical inputs, real Node/WASM and Chromium/WASM two- and four-parameter
regressions produced exactly equal fitted parameters, uncertainties and posterior
sample arrays. Independent random activity did not change repeat fits. These
checks control their inputs; they do not establish universal bit identity for
all image measurements on different CPUs. Each fit records its input hash,
parameter order, sampler and fitting runtime in `sampling-protocol.json`.

The completed live-data browser EXOTIC reduction produced reports/plots accepted
by the native result importer; its protocol recorded a successful UltraNest fit.
The integration test's obsolete success-message assertion was updated to the
current result-screen text.

## Validation

- 435 JavaScript checks passed; TypeScript and ESLint passed.
- 174 scoped native checks passed: inspection, settings, fitting, cancellation,
  result import, workspace transfer, installed solver fallback and helper assets.
- Real Chromium/WASM checks passed for calibration, 45-frame comparison tracking,
  source recovery, storage, cancellation, WCS transfer and exact fit comparisons.
- Real page clicks passed for server and local frame/star/back navigation,
  exclusion saves, remove-upload confirmation, reload, arrow/Space navigation,
  row visibility and Server → Local → Server → Local handoff without page errors.
- The deployed site passed the same clicks, including starting EXOTIC locally,
  the active Local toggle, accurate keep-open copy, Stop/edit and input retention.
- Desktop runtime downloads identify the application to the CDN; the public
  runtime request was checked successfully with that application user agent.
- The concurrency follow-up passed 440 JavaScript checks, TypeScript and ESLint.
  Real Chromium locks/storage tests covered simultaneous opens, duplicate opens,
  per-observation Stop, tab closure, old-runtime compatibility and navigation
  between active workers. Two actual observation pages started EXOTIC in parallel;
  stopping the second left the first running.

`python scripts/test-observation-workbench.py --fixture /path/to/inspector-fixture
--origin http://127.0.0.1:3000` repeats the page audit with synthetic account/API
responses and the real browser runtime. The fixture directory contains
`fixture.zip`, `review.json` and `frame.json`. It does not modify production users
or observations. `scripts/test-browser-runtime.py --live` exercises the full
browser EXOTIC workflow and native result validation against public reference data.


## Result parity and synchronization follow-up, 22 October 2026

The browser and desktop helper execute the shared observation inspection,
calibration, frame preparation, EXOTIC selection/fitting, output validation and
result-packaging code. The website imports completed local results; it does not
run a second reduction to save them. Public account metrics use one shared
serializer for the browser and server, including older browser records.

The audit found and corrected these transport/output problems:

- Incoming result ZIPs were created with mode 0600 by `exo-web`, preventing
  `exo-worker` from reading them. Verified uploads now receive mode 0640 in the
  existing private shared service group, including under a restrictive umask.
  Observation ownership, attempt and checksum checks remain
  enforced, and temporary uploads are removed after import.
- Browser fit metrics used Python field names while the result view expected
  JavaScript field names. Completion and saved-record restoration now normalize
  every metric, including radius-ratio uncertainty, SNR inputs and residual
  scatter. A failed account sync does not remove the completed browser results.
- Gallery cards now expose residual scatter beside SNR, using saved values or
  the original target fit for older records. Unavailable values remain missing.
- The broad native checks also caught a Discovery CSV export precision problem:
  NumPy's inherited legacy display settings could round scalar text. The writer
  now converts to Python floats before CSV serialization, retaining float64
  round-trip precision. Stored measurements and fitting algorithms are unchanged.

Validation on the committed fix and isolated audit source:

- All 443 frontend checks, 906 native worker checks, ESLint and generated
  Next.js/TypeScript checks passed. The built desktop distribution also passed
  its source-completeness and packaging checks.
- Real Chromium and native Node/WASM two- and four-parameter fits produced exactly
  equal fitted parameters, uncertainties and posterior sample arrays. Repeat
  fits remained equal after independent random activity.
- Calibration, native/WASM aperture agreement, 45-frame comparison tracking,
  rotated/mirrored plate solving, exclusions and checked-WCS handoffs passed.
- A complete browser EXOTIC reduction using public reference downloads completed
  on the synthetic 45-frame observation with one retained exclusion (44 frames).
  Its result bundle passed native validation and actual native publication. All
  six quality fields matched, and all 28 exported scientific files, including
  the sampling protocol, survived import byte for byte.
- The desktop API and account-publication tests require the same six metric
  fields and numerical values as browser completion. Result-upload checks require
  private group-readable permissions before invoking the importer.
- Real IndexedDB and Chromium lock tests recovered all metrics from an older
  completed record without a new reduction, while retaining observation/account
  isolation, independent workers and cancellation behavior.

The exact fitting comparisons control their measurement inputs. Independent
full reductions can still reflect upstream LDTk profile sampling and numerical
roundoff in native versus WebAssembly image-processing libraries. This audit does
not claim bit-identical independent reductions for every dataset or CPU. It
verifies shared scientific methods/settings, exact fits for identical tested
inputs, consistent displayed metrics and lossless publication of completed
scientific outputs. No scientific approximation or reduced fitting budget was
introduced by these fixes.
