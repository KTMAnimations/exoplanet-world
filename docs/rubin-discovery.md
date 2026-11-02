# Private Rubin discovery and benchmarking

The Rubin workspace is under **Discover → Rubin**. The same Python experiment
runner powers the local CLI and private server jobs. No Rubin measurement or
credential is sent to the public TESS/volunteer compute system.

The implementation can run synthetic regression checks without a token. Real
Rubin retrieval, measured discovery performance, population-calibrated thresholds
and visit-image attribution require further evidence. A passing software test is
not a measurement of Rubin accuracy or a claim that a candidate is a planet.

## What data the experiment uses

The initial release adapter targets **DP2**, through
`https://data.lsst.cloud/api/tap`, with an RSP user token carrying `read:tap`.
It follows Rubin's [external API tutorial](https://dp2.lsst.io/tutorials/api/api-102-1.html)
using Requests, PyVO, ADQL and asynchronous TAP/UWS jobs. Token creation is
documented in the [RSP guide](https://rsp.lsst.io/guides/auth/creating-user-tokens.html).
The asteroid Rubin tiles also need `read:image` for visit-image cutouts.

Each source is resolved in `dp2.Object` using its exact decimal `objectId`, or a
unique two-arcsecond cone match on `coord_ra`, `coord_dec`. IDs are strings in JSON
and JavaScript because they exceed JavaScript's exact integer range. An ambiguous
or missing match remains an explicit failure. The current cone matcher does not
propagate catalogue proper motions: inspect high-proper-motion references and
provide a verified Rubin object ID before using them as scientific ground truth.

The light curve comes from direct-image `ForcedSource.psfFlux`, its uncertainty,
band, visit and detector, joined to `Visit` for `expMidptMJD` and `expTime`.
Difference flux is retained in the raw snapshot when available; it is not treated
as a positive stellar baseline. Signed direct flux measurements are preserved.
The adapter discovers columns, quality flags, units and timestamp descriptions
through `TAP_SCHEMA` and fails explicitly when required meanings change.

The [ForcedSource tutorial](https://dp2.lsst.io/tutorials/notebook/201/notebook-201-03.html)
provides the smoke-test object, `743582465276261182`, an **RR Lyrae variable**.
It is an API/timing/plot check, not a known-planet recovery test. Its row count is
not hardcoded. [Visit metadata](https://dp2.lsst.io/tutorials/notebook/201/notebook-201-10.html)
defines the native timestamp as MJD TAI and exposure lengths in seconds.

As documented on the [DP2 release site](https://dp2.lsst.io/), early DP2 provides
catalogues and deep-coadd images; visit/difference image availability is a
separate release milestone. This pipeline performs catalogue photometry analysis.
It does not claim image-based source attribution or planetary validation.

## Local setup and first commands

Use Python 3.11 or 3.12 in a virtual environment. Scientific versions match the
native worker; the batman pin differs by platform because Linux ARM64 uses 2.5.2.

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r services/worker/requirements-rubin.txt
.venv/bin/python scripts/rubin.py demo
```

All local runtime files default to the ignored `runtime/rubin-local/` directory.
The synthetic run exercises irregular timestamps, independent filter baselines,
measured exposure integration, both detrending variants, injections, controls,
plots, case checkpoints and statistical reporting. It is labelled synthetic in
the report and plots. It is a local developer check only: the website neither
offers nor lists synthetic runs.

When the token arrives, save it outside source control in a file readable only by
you (`chmod 600 /path/to/rsp-token`). Do not paste it into an experiment JSON file
or a shell command that will be saved to history. `RSP_TOKEN` is also supported
when supplied by your existing secret-management setup.

```sh
.venv/bin/python scripts/rubin.py --token-file /path/to/rsp-token smoke
```

That checks authentication and the live schema, retrieves the official example,
converts timestamps, runs the search and writes evidence/plots. A clean response
is the first authenticated integration test; it is not a planet benchmark.

Prepare a bounded field pilot, then run it:

```sh
.venv/bin/python scripts/rubin.py --token-file /path/to/rsp-token prepare \
  --ra 225 --dec -39.5 --radius 0.2 --background-stars 30 --injections 2 \
  --output runtime/rubin-pilot.json
.venv/bin/python scripts/rubin.py --token-file /path/to/rsp-token run runtime/rubin-pilot.json
```

The coordinates are an example field, not an empirically optimized transit
discovery field. Background selection uses point-like reference-band morphology,
`16 <= r_psfMag <= 21`, and a deterministic ordered, bounded Object query. It does
not inspect flux curves to choose stars and is not a representative all-sky sample.
The preparation command also searches public reference catalogues in that cone.
A small field can contain **no** usable known planets or false positives.

The public-catalogue part can be prepared before your RSP token arrives:

```sh
.venv/bin/python scripts/rubin.py catalog --ra 225 --dec -39.5 --radius 2 \
  --output runtime/rubin-references.json
```

This uses NASA Exoplanet Archive **PS default-reference rows**, avoiding mixed
composite ephemerides, plus TOI false positives and unresolved candidates.
The `.sources.json` sidecar freezes the queries, returned rows, retrieval date and
hashes. Only explicitly **BJD TDB** reference epochs are imported automatically.
Other epochs stay absent until their publication/time standard is checked; they
are scored as period-only matches, never strict period-and-epoch recoveries.
The TOI table documents BJD without a time scale, so its epochs are deliberately
not silently relabelled as TDB. Preserve the sidecar with the experiment archive.

The pilot measures retrieval coverage and actual throughput. Use those results
to set the full roster and runtime budget. A possible later design is 500 stars
and eight injections per star, but two full searches per case on a long sparse
baseline can be expensive. Do not assume the full test completes in a day.

## Experiment configuration and resumption

The CLI prints an experiment UUID and evidence directory. Relevant commands:

```sh
.venv/bin/python scripts/rubin.py status
.venv/bin/python scripts/rubin.py --token-file /path/to/rsp-token resume EXPERIMENT_UUID
.venv/bin/python scripts/rubin.py --token-file /path/to/rsp-token resume EXPERIMENT_UUID --retry-failed
.venv/bin/python scripts/rubin.py export EXPERIMENT_UUID runtime/rubin-evidence.zip
```

Use `--root /private/path` before the subcommand to choose another workspace.
Completed cases are immutable checkpoints. Changed source code, package versions,
roster, seed or scientific policy require a new experiment. A failed catalogue
resolution remains in that frozen roster; repair the roster and start a new run
instead of changing the meaning of an existing benchmark denominator.

`run` accepts an `ExperimentConfig` JSON document, produced by `prepare` or written
explicitly. A minimal search configuration is:

```json
{
  "mode": "search",
  "targets": [{"object_id": "743582465276261182", "host": "Official DP2 example"}],
  "search": {
    "min_period": 0.75,
    "max_period": 15,
    "durations_hours": [1, 2, 4],
    "snr_threshold": 7
  }
}
```

All defaults and validated bounds live in
[`models.py`](../services/worker/app/rubin/models.py). The default grid is bounded
at five million trial periods; exceeding it is an explicit incomplete case, not
a silently coarsened search. A maximum period longer than half the measured
baseline is shortened to that limit and recorded. Default screening requires at
least five in-transit points, three transit epochs and two observing nights, with
at most 80% of formal in-transit weight from one event. These are declared initial
screening policies, **not thresholds validated on Rubin**.

Queries are cached by endpoint, ADQL and row limit, with raw ECSV hashes. Repeating
an experiment reuses the snapshot. Only a running UWS job is polled (every two
seconds); the entire archive is not repeatedly checked for each submission.
Interrupted queries reconnect to their saved UWS URL. Truncation is rejected.
An expired remote job is cleared explicitly and resubmitted on the next resume.
Never manually merge caches belonging to different users/data authorizations.

## Scientific pipeline and precedent

1. Reject invalid uncertainties/timestamps/exposures and declared bad quality
   flags, recording counts. Retain at most one band/visit measurement, selecting
   the smallest formal error when detector records overlap. Do not symmetric-clip
   negative flux or impose a TESS-style minimum of 200 measurements.
2. Convert MJD TAI to BJD TDB with Astropy, an explicit Cerro Pachón location and
   the built-in ephemeris. Save the native times, site, package versions and IERS
   warnings. Bundled IERS data are used without a hidden network update.
3. Normalize filters independently. Compare a median baseline with a robust
   linear baseline per filter. No dense-cadence moving window is applied.
4. Search irregular timestamps with published
   [Astropy BoxLeastSquares](https://docs.astropy.org/en/stable/timeseries/bls.html).
   The frequency spacing scales with minimum duration and baseline squared.
   Bounded chunks allow progress reporting and interruption. Keep multiple peaks
   and explicit half/double/day alias periods.
5. Record transit sampling, event concentration, per-filter depths, odd/even and
   secondary diagnostics. Missing evidence is `not_evaluated`. Applicable
   [LEO-Vetter](https://github.com/mkunimoto/LEO-Vetter) noise/odd-even metrics run
   only with enough local temporal neighbours and remain diagnostic-only. TESS
   gap tests, stellar priors, pixel routines and published TESS thresholds are not
   imported as though they were calibrated on Rubin.
6. Use [batman](https://lkreidberg.github.io/batman/) for injected circular transit
   shapes, integrating **each row's actual exposure duration**. Gaps between sparse
   observations are never used as exposure times. Add the model deficit to measured
   flux before normalization, preserving measured noise and uncertainties.
   For sufficiently sampled reference curves, a bounded conditional batman shape
   fit refines period, epoch, duration and nominal depth for inspection. It fixes
   illustrative impact/limb-darkening assumptions, reports convergence/bounds,
   and does not claim measured stellar geometry or calibrated uncertainties.

The common fractional-depth search is an approximation across filters. Limb
darkening and dilution can change depths. Injections use an explicit illustrative
quadratic limb-darkening assumption, not a measured stellar-population model.
The independent Gaussian formal-error statistic is not a posterior probability.
No physical planet-radius inference is made from invented stellar parameters.

Sparse transit work has precedent in
[Panahi & Zucker's sparse BLS study](https://arxiv.org/abs/2103.06193),
[Gaia transit discoveries](https://arxiv.org/abs/2205.10197), and
[DEATHSTAR's ground-survey vetting](https://arxiv.org/abs/2312.08373).
These support the search/vetting approach, not a forecast of Rubin discovery yield.
The SparseBLS Java repository had no verified reuse license during the audit, so
its implementation is not copied. The implementation uses established packages
and original orchestration/scoring code. Astropy and PyVO use BSD licenses;
batman is GPL-3.0 and LEO-Vetter GPL-3.0-or-later. Their code is used as dependencies,
not relabelled as project-owned source.

## How accuracy is benchmarked

The frozen roster is resolved to canonical Rubin objects before splitting.
Known labelled hosts are removed from the unlabelled background lane; exact
object/period duplicates count once, preferring the reference with timing and
shape information. Excluded aliases remain in the exported plan. Conflicting
labels for the same object and period must be reconciled before running, while
unresolved matches remain failures in the report.
All signals and injections of an object remain together in deterministic
**60% development / 20% tuning / 20% sealed** host splits. Existing private-workspace
exposure history prevents inspected objects from later becoming unseen test data.
Deleting a result does not erase that history. This protects this workspace;
prior analysis performed elsewhere still needs to be disclosed in the study.

The experiment contains separate lanes:

| Lane | Endpoint | What it does not establish |
| --- | --- | --- |
| Confirmed reference planets | Blind period-and-epoch recovery; period-only and aliases separately | Universal recall across all planet populations |
| Unresolved published candidates | Exploratory recovery | Confirmed-planet accuracy |
| Injections into measured flux | Recovery across periods, depths, magnitudes and sampled coverage | Stellar occurrence rates or real-candidate precision |
| Labelled false positives | Survival of the labelled period/epoch or its half/double alias | Truth labels for unrelated peaks on that star |
| Unlabelled stars | Fraction needing human review | Field false-positive rate |
| Gaussian controls | False-alarm rate conditional on measured-error Gaussian noise | Correlated Rubin-noise reliability |
| Inverted / per-night sign-flip controls | Sensitivity to structured transformations | A guaranteed transit-free null population |

Published periods and epochs enter **scoring after the blind search**, never the
search grid. Strict recovery requires the declared period tolerance plus epoch
agreement and bounded drift over the observing span. Top-peak, any retained peak,
half/double alias and period-only matches are retained separately.

All attempted positive cases, including retrieval and processing failures, remain
in the all-roster recovery denominator. A predeclared coverage-qualified denominator
is reported separately. Failed noise controls are excluded from the conditional
noise pass-rate denominator and are reported as failures; they cannot count as
successful non-detections. Known-FP survival includes period-only matches when
epoch provenance is absent and is labelled as signal screening, not validation.

Reports include host-bootstrap 95% intervals, failure/coverage counts, period,
depth, brightness and sampling strata, runtime and process peak RSS. Bootstrap
intervals from very small cohorts or zero/all successes do not prove zero or
perfect population error. The current strata use r-band magnitude where available,
otherwise i; the original band measurements are retained.

Both detrending variants use identical sources, injection draws and controls.
Matched-false-alarm comparisons use the same successfully processed control hosts,
a one-sided 95% binomial bound under the Gaussian independent-host assumption,
and paired host-bootstrap recovery differences. Shared field systematics can
violate that null assumption; field-level external validation remains necessary.

To calibrate thresholds on a completed development or tuning run:

```sh
.venv/bin/python scripts/rubin.py calibrate TUNING_EXPERIMENT_UUID \
  --false-alarm 0.05 --output runtime/rubin-calibrated.json
.venv/bin/python scripts/rubin.py --token-file /path/to/rsp-token run runtime/rubin-calibrated.json
.venv/bin/python scripts/rubin.py freeze CALIBRATED_EXPERIMENT_UUID
.venv/bin/python scripts/rubin.py --token-file /path/to/rsp-token heldout CALIBRATED_EXPERIMENT_UUID
```

Calibration refuses insufficient controls or a threshold range that cannot meet
the declared bound. It produces a configuration with separate per-variant S/N
thresholds. Rerun that configuration on the same development/tuning split and
freeze its exact policy before opening sealed stars. Threshold curves on a sealed
report are descriptive; the CLI refuses to calibrate from sealed results.

A simple first experiment can freeze the preregistered initial policy without
calibrating it. Use `heldout UUID --split tuning` for a tuning cohort and the
default `heldout UUID` for sealed testing. Never choose thresholds from the final
sealed results and report those same results as independent validation.

## Server execution and credentials

The web workspace requires both the normal account session and the existing
private-workspace unlock. Every route derives the owner from the session. Jobs,
curves, figures, exports, caches and exposure histories are isolated by owner.
Responses are private and uncached. Browsers never receive the RSP token.

Real-data server execution additionally requires the operator to configure:

```text
EXOPLANET_WORLD_RUBIN_OWNER=<authorized account UUID>
RSP_TOKEN=<that account's authorized RSP token>
```

The shared workspace password alone does not authorize use of another person's
Rubin credential. Until these settings are configured, the live site can only
inspect saved results. On the production host the owner is set in the worker's
`rubin.conf` drop-in, and the token in the root-only
`/etc/exoplanet-world/rubin-token.env`; neither is repository source. Configuring the private production
environment is an operator action; this feature does not change it automatically.

The server runs one low-priority subprocess with numerical libraries limited to
one thread. It pauses for observation reductions. Defaults cap a job at 50 roster
entries, eight injections per host, five million periods per search, 20,000 query
rows and two hours of active runtime per attempt. It limits an owner's data to
5 GiB, requires free disk headroom, monitors Linux process RSS and bounds the
queue. Completed cases survive cancellation/restart; resume grants another bounded
attempt. Large studies should initially run locally, then be sized using measured
pilot throughput. This is not browser compute and does not require keeping a tab open.

ZIP exports contain raw retrieved source tables, accepted native-flux curves,
time-conversion metadata, source hashes, policy/roster, software versions, figures,
per-case JSON and summary CSV. Catalogue source sidecars prepared locally should
be archived alongside them. Exports contain restricted scientific data; their
private routes do not publish them to the gallery. Caches are reusable snapshots,
not automatically refreshed science data.

## Checks

```sh
python -m pytest services/worker/tests/test_rubin_*.py -q
node --experimental-strip-types --test scripts/test-discovery.mjs
npx tsc --noEmit
```

The Python checks cover sparse planted-signal recovery, actual-exposure integration,
TAI/barycentric conversion, signed flux, exact IDs, schema drift, query resumption,
hash failures, ambiguous matches, owner isolation, partial-run continuation,
held-out identity/policy controls and finite-sample calibration limits.
Run the authenticated smoke command after the token arrives before interpreting
any real-data benchmark result.
