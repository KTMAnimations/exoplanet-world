# Browser contributions to the TESS search

Anyone can open `/discover` and choose **Contribute**. No account or
installed helper is needed. Computation starts only after that action, in a web
worker, and stops when the visitor pauses or leaves. The disclosure explains
device processing, memory and data use. Results, reports, assessments, exports
and shared-survey controls retain their existing account/password access.

The page puts contribution above a separate results workspace. Results have
four disjoint signal groups: Ready to inspect, Awaiting evidence, Flagged and
Catalog matches. All searches also includes incomplete executions. A flagged
signal retains its measurements and checks; a flag does not establish that a
transit is false. Detection, numerical flux screening, source attribution and
planet validation remain separate outcomes.

## Execution and verification

1. The worker selects public MAST light curves with the native pipeline
   preference and sector-expansion rules. It checks FITS identity, time system
   and quality and produces a normalized NPZ input, bounded at one million
   cadences and 64 MiB. Product URIs, input hashes, selected/omitted coverage,
   stellar metadata and search options travel with the input. Private reduction
   inputs are never offered to public contributors.
2. The browser loads pinned Pyodide, NumPy, SciPy, Astropy and Lightkurve. A
   separate Discovery source ZIP avoids downloading the full EXOTIC source
   archive. Scientific wheels are additional downloads; the source ZIP size is
   not the total runtime transfer. Source and input SHA-256 checks precede use.
3. The original supplemental search performs detrending, period-grid BLS and
   sequential signal masking. It sends a bounded trace of period, epoch,
   duration and power proposals. It does not submit authoritative fluxes,
   classifications or report files. The server runs the independent reference
   search, so the browser does not duplicate that lane.
4. Two distinct contributor capabilities normally supply matching traces.
   The server reconstructs the photometry and checks the proposed peaks with
   native BLS, reproduces local grid refinement and challenges sampled grid
   points. If native rounding changes residual masks, it searches the remaining
   grids natively. Missing/disagreeing traces and a random 5% audit receive full
   native searches. A lone contribution falls back to native work after the
   bounded replica wait.
5. Native code calculates the candidate measurements, LEO-Vetter metrics,
   catalog checks and follow-up eligibility. The resulting cadence evidence,
   product/coverage provenance and scientific-source bundle use the existing
   result/export machinery. Verification provenance records full or partial
   fallback and does not label a planet validated.

Agreement between anonymous capabilities plus sampled challenges is not a
proof of full-grid exhaustiveness or independent human/device identity. The
result records that scope explicitly. An absent signal is not evidence that a
star has no planets. Accuracy must come from the independently evaluated
recovery/control experiment, not browser agreement alone.

## Scheduling and recovery

Missing light curves needed by investigations take priority over other detail
rebuilds and new targets, for both browser contributors and paired helpers.
These contributions use the same search/verification protocol; they do not run
the full investigation. Native verification of these inputs shares the server's
priority investigation turns. Image and archive checks remain native work.

The existing shared ledger owns search jobs. Anonymous capabilities have one
active tab instance, 180-second fenced leases and ten-second heartbeats. Moving
contribution to a second tab requires an explicit action. Expired work can be
reassigned; an old attempt cannot publish over its replacement. Publication is
journalled and idempotent across retries/restarts.

Interrupted downloads retry without discarding a successfully initialized
interpreter. A buffered upload keeps heartbeating and observes the shared pause.
The public Pause button releases only that visitor's work. Locking private
results does not unmount or stop their contribution.

Preparation uses two bounded native threads. Admission is capped at 64 online
capabilities and 16 concurrent browser slots, further constrained by the existing
evidence/storage budget. Canonical inputs are accounted for and space is reserved
for native verification. Browser presence can advance bounded target inventory
while observation reductions occupy native compute; it does not start competing
native scientific workers. These initial limits are not a measured million-star
throughput guarantee.

## Checks

Unit tests cover capability separation, tab ownership, leases, replay,
publication recovery, storage reservations, native scientific fallback and
canonical cadence equality. The Chromium driver exercises independent browser
contexts, duplicate tabs, interrupted input, offline expiry, reassignment, late
upload rejection, global pause/resume, mobile layout and locked results.

Run the driver only against isolated loopback fixtures and a production web
build, never against production data:

```sh
PYTHONPATH=services/worker \
EXOPLANET_WORLD_WORK_ROOT=/tmp/exoplanet-discovery-fixture-test \
python -m uvicorn discovery-contribution-api:app --app-dir scripts/fixtures \
  --host 127.0.0.1 --port 8107

EXOPLANET_WORLD_SESSION_SECRET=discovery-local-fixture-secret-32-characters \
EXOPLANET_WORLD_WORKER_TOKEN=discovery-fixture-token \
EXOPLANET_WORLD_WORKER_URL=http://127.0.0.1:8107 \
npm start -- --port 3107

python scripts/test-discovery-contribution-browser.py --output /tmp/discovery-ui-evidence
```

`scripts/test-discovery-browser-parity.py` additionally selects development hosts
from a frozen public inventory without consulting outcomes, spanning SPOC,
TESS-SPOC and QLP and one/two-sector inputs. It compares contributed results with
independent full native searches, including exact candidate measurements and
cadence arrays. Fallback frequency is part of the report. Numerical parity is
separate from population detection accuracy.

For the same inputs in two real Chromium contexts, configure the isolated fixture
with `DISCOVERY_FIXTURE_REAL_CASES=/tmp/exoplanet-discovery-benchmark-<run>/browser-real-parity/cases.json`,
run the browser driver with `--mode real`, then grade its saved jobs with
`scripts/test-discovery-contribution-science.py`. This checks the actual uploads
from both contexts, including any selected native audit, against full native
searches. A sampled verification period chart uses points and identifies its
limited sampling; connecting sparse checks would suggest unsupported coverage.

The native LEO SES/MES optimization retains the upstream summation order and
weights. Its upstream method fingerprint and input guard fall back to LEO's
original code when unsupported. Synthetic and real-data parity tests compare
metrics and flags; speed measurements must report their limited case scope.

## Current browser regression check (27 October 2026)

The [recorded Chromium check](discovery-contribution-browser-checks.json) passed
all initial, recovery and workspace UI scenarios against a fresh local production
build. It uses synthetic inputs and mocked private display data; it does not
measure detection accuracy. Two independent signed-out contexts agreed on a
search, duplicate tabs were fenced, interrupted downloads resumed, expired work
was reassigned and late uploads returned HTTP 409. Shared pause/resume and locking
results while contribution remained active also passed, with no page errors.

The fixture now invokes production's remote-maintenance function when forcing a
lease expiry; it has no supervisor of its own. Recovery uses a separate job so
leftover work from an earlier scenario cannot determine the expected assignment.
The driver targets the current Contribute and Lock labels and explicitly selects
Survey for survey-group tests. Completed scenario receipts survive later test
failures rather than being discarded.
