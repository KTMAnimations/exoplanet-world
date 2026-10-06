# Plate solving and comparison-star suggestions

Plate solving runs on the server. Browser reloads reconnect to the saved state.
Each reviewed frame retains its own solution. Uploaded FITS files are never
modified by the solver. **Plate solve again** starts a fresh run with the selected
solver; it does not silently return a cached success or reconnect to an old failed
submission. Opening **Select stars** starts **Automatic** solving for an unsolved
frame after checking its saved status. Saved successes and running solves are
restored; failed or stopped runs require an explicit retry. Automatic mode starts
at most once per frame/planet/preview during a visit, including when returning to
the tab. Reloading restores the current saved run without replacing it.

## Solver, catalogs and connection status

A successful sky-coordinate solution and named-star catalog guides have separate
states. Both ASTAP and Astrometry.net supply WCS; neither removes the need for a
catalog lookup. A solution is saved before catalog retrieval. Status requests read
saved progress and queue background catalog work, rather than waiting for remote
catalog HTTP requests.

When AAVSO cannot resolve a host or its service is unavailable, NASA's exact planet
coordinates provide the target position independently. A coordinate-based AAVSO
request supplies comparison guides when available. A partial result explicitly
identifies the NASA target and missing AAVSO comparisons. Empty in-frame results,
unavailable catalogs and hidden guides have different messages. Counts reflect
the guides displayed, and a raw/calibrated preview mismatch explains why its guides
are hidden.

Catalog failures retry automatically up to three attempts, with bounded network
requests and backoff. **Retry catalog lookup** retries identification using the saved
WCS, without another solve or page reload. Browser status failures show their error,
retry up to six times, then offer **Retry status** or a fresh solve with either
solver. A failed calibrated-preview restoration does not block solver polling.

## Solvers

- **Astrometry.net** uses the signed-in account's key from Setup, with the existing
  private server key as a fallback. Uploads contain image pixels without private
  FITS headers. Real solver logs, cancellation and reconnects remain available.
- **ASTAP** uses a server-installed CLI executable and tiled star database.
  Automatic mode tries ASTAP first, then Astrometry.net if a key is available.
  An explicit ASTAP choice does not switch services silently. Small-image warnings,
  malformed WCS and mismatched dimensions do not count as successful solutions.
  Temporary inputs/output are removed after completion, failure or cancellation.

The ASTAP selector appears only when the executable and catalog are installed.
Default paths are `/opt/astap/astap_cli` and `/opt/astap`; override with
`EXORELAY_ASTAP_EXE` and `EXORELAY_ASTAP_CATALOG` in the worker environment.
Use the official ARM64 Linux CLI on the production ARM64 host and install a
compatible D50/D20/D80 database once, outside release directories. The worker
needs read/execute permission; it does not need write permission to the catalog.
Official downloads and CLI specification: https://www.hnsky.org/astap.htm
The one-time installer is `sudo python3 scripts/install-astap.py`, run from the
committed release after CI succeeds. It downloads about 900 MB for D50, requires
4 GiB free for staging, installs under `/opt/astap`, and refuses to overwrite an
existing installation. Catalog storage is shared between releases.

TransitLab's NextAstro adapter requires a `NextAstroPlateSolution` interface that
is absent from the site's pinned EXOTIC 4.3.1 runtime and the upstream main/develop
modules inspected for this port. It is not offered as a working solver. TransitLab's
StarFix integration invokes a packaged desktop engine: the inspected StarFix
release supports Linux x64, not this server's ARM64 architecture, and the engine's
source is not included in its public application repository. It is not installed.

## Suggestions

Clicking **Use solved target** selects its position and automatically requests
comparison suggestions with the selected catalog method (initially **AAVSO + Gaia**).
If the observation filter is missing, the request waits until it is provided.
For a manually selected target, choose **AAVSO**, **Gaia**, or **AAVSO + Gaia**, then
**Suggest comparison stars**. Suggestions are advisory. Add individual
recommendations or add the suggested group; existing
manual selections remain, up to the existing limit of ten comparison stars.
The normal final confirmation is still required before starting EXOTIC.

Plate-solve catalog guides are blue dashed circles and are not recommendations.
Suggested comparisons are purple circles labeled **S1, S2, …**, matching the
ranked list (S1 has the highest score). Use **Add** for individual stars or
**Add suggested stars** to add the group in rank order. Selected comparisons
become yellow circles labeled **C1, C2, …**. Catalog labels at the same location
are hidden while a recommendation or selected comparison is shown.

The port retains catalog queries, Gaia quality/variability checks, observation-date
proper motion, color/brightness ranking, target exclusion, isolation and real-image
validation. It uses our Astropy WCS and zero-based FITS coordinates. Unlike the
source's fallback paths, an empty pool never relaxes image or isolation checks.
SNR is an estimate based on aperture flux and measured local background noise.
Missing detector saturation/variability information is reported explicitly.

Catalog magnitudes retain their actual band. Custom/MObs CV filters are not
silently treated as Johnson V, and Gaia G is never relabeled as the selected filter.
This port does not use TransitLab's APASS/GSPC absolute-magnitude fallback chain:
comparison ranking uses measured image flux and Gaia color, while EXOTIC continues
to receive the confirmed filter and star coordinates through its existing contract.

Suggestions are saved by frame/review, planet, target coordinates, filter,
calibration, catalog method and WCS digest. Reload reconnects to running suggestions
or restores matching results. Changing these inputs cannot apply old results.
Upload deletion cancels processing and removes its saved suggestions. Recommendations
check the selected frame, not variability across the entire observation; inspect
the stars throughout the retained sequence before using them for a reduction.

Attribution and license: [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
