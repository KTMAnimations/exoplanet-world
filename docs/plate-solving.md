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

The target overlay is published before the comparison-star lookup. A verified
target position already resolved for the solver is projected when WCS is saved;
otherwise, a separate bounded target lookup runs first in the background. The
target remains visible while comparison guides load or fail. Approximate FITS
pointing and the solved field center are never used as the planet's identity.

When AAVSO cannot resolve a host or its service is unavailable, NASA's planet
catalog provides the target position independently. Finder charts and plate-solve
guides tolerate case, spacing, underscores and hyphens in names such as `HATP-32 b`,
`WASP12 b` and `TRES-3 b`. The lookup requires one matching catalog planet, or one
explicitly recorded NASA planet alias, and preserves planet suffixes, stellar
components and signed coordinate identifiers. Missing or ambiguous names are never
replaced with another planet. Finder-chart name errors return an actionable 422
response instead of a generic gateway error.

In the Liverpool Telescope review, the drawn DSS2 finder chart uses the displayed
frame's pointing, dimensions and pixel scale. A saved reference solution supplies
its fitted optical distortion. A nominal LT header is labelled as approximate
until a plate solution is available. The target and comparison stars retain their
catalog positions, including when the telescope pointed off-center.

Finder-chart failures identify the service whose request failed: AAVSO chart
timeouts, HTTP errors and invalid chart responses are distinguished from NASA
catalog failures. This is a per-request status, not a claim of a global outage.
When AAVSO fails, the site offers **Open Aladin sky atlas** if NASA coordinates
are available. It reuses already verified coordinates or allows up to five seconds
for an independent lookup after the chart request fails. Unresolved or ambiguous
targets never receive a guessed backup link. The link opens CDS's DSS2 survey view
with the same 56.44-arcminute field width. It is an identification aid: it does not
provide AAVSO comparison-star labels, calibrated comparison photometry, or matching
image orientation. AAVSO's comparison catalog and Gaia suggestions remain separate.

The verified canonical host is tried at AAVSO before requesting a new chart by
coordinates. A coordinate-based request supplies comparison guides when the host
is absent from AAVSO. A partial result explicitly
identifies the target separately from missing AAVSO comparisons. Empty in-frame results,
unavailable catalogs and hidden guides have different messages. Counts reflect
the guides displayed, and a raw/calibrated preview mismatch explains why its guides
are hidden.

Catalog failures retry automatically up to three attempts, with bounded network
requests and backoff. **Retry catalog lookup** retries identification using the saved
WCS, without another solve or page reload. Browser status failures show their error,
retry up to six times, then offer **Retry status** or a fresh solve with an available
solver. A failed calibrated-preview restoration does not block solver polling.

## Solvers

- **Automatic** tries ASTAP, then local Astrometry.net, then online Astrometry.net
  when an account or private server API key is available. Uninstalled local
  solvers are skipped. With both local solvers installed, ASTAP gets a bounded
  first attempt so a difficult field can reach the more exhaustive fallback.
  A failed local solve retains its diagnostics when the next solver starts.
  With local Astrometry.net installed, images shorter than 960 pixels go directly
  to it: ASTAP warns about this geometry and the adapter would reject that result.
  This avoids an unproductive first attempt without relaxing validation.
- **ASTAP** uses a server-installed CLI executable and tiled star database.
- **Astrometry.net (local)** runs the open-source `solve-field` executable with
  locally installed indexes. It needs no API key or public-service queue.
- **Astrometry.net (online)** uses the signed-in account's key from Setup, with the
  existing private server key as a fallback. Uploads contain image pixels without
  private FITS headers. Real solver logs, cancellation and reconnects remain
  available. WCS is downloaded as soon as the solve succeeds; optional preview
  and log retrieval cannot delay publication of the solution.

Live online logs and completion diagnostics run asynchronously on a separate
executor from both image solves and catalog lookups. A slow diagnostic request
therefore cannot occupy a solver or catalog worker. A single total solve deadline
covers the local attempts, online upload and online hint retries; each HTTP stage
checks the remaining budget rather than starting a fresh timeout window.

Explicit solver choices do not switch services silently. Local solvers use the
same pointing and pixel-scale hints, including planet coordinates when FITS
pointing metadata is missing. Hints narrow a search; they do not establish that
a star field has solved. Small-image warnings, malformed WCS and mismatched
dimensions do not count as successful solutions. Each local solve uses disposable,
header-stripped FITS pixels; inputs/output are removed after completion, failure
or cancellation. The uploaded FITS files and existing runtime results are retained.

The local choices are available only when their executable and catalog/index files are
installed. A configured executable and a nonempty index directory establish
availability, not that every telescope field is covered. Keep the online fallback
available until the local indexes and representative-frame tests have been reviewed.

### One-time native solver installation

Default paths are `/opt/astap/astap_cli` and `/opt/astap`; override with
`EXOPLANET_WORLD_ASTAP_EXE` and `EXOPLANET_WORLD_ASTAP_CATALOG` in the worker environment.
Use the official ARM64 Linux CLI on the production ARM64 host and install a
compatible D50/D20/D80 database once, outside release directories. The worker
needs read/execute permission; it does not need write permission to the catalog.
Official downloads and CLI specification: [ASTAP](https://www.hnsky.org/astap.htm).
The one-time installer is `sudo python3 scripts/install-astap.py`, run from the
committed release after CI succeeds. It downloads about 900 MB for D50, requires
4 GiB free for staging, installs under `/opt/astap`, and refuses to overwrite an
existing installation. Catalog storage is shared between releases.

Local Astrometry.net defaults to `/usr/bin/solve-field` (or an available executable
on `PATH`) and `/opt/astrometry/data`; override with `EXOPLANET_WORLD_SOLVE_FIELD_EXE` and
`EXOPLANET_WORLD_ASTROMETRY_INDEX`. Use absolute paths in the private worker environment
file under `/etc/exoplanet-world`. The worker requires read access to indexes and
execute access to the native solver, with writes confined to its existing work
directory. These server-only settings must never use a `NEXT_PUBLIC_` prefix.

An operator reviews and runs the following once on the native ARM64 Debian/Ubuntu
host, separately from application deployment. Use the host's configured
distribution repositories; do not add a different Debian/Ubuntu release just to
obtain a newer solver. Debian publishes an ARM64 `astrometry.net` package; verify
the host's package candidate before installing:

```sh
dpkg --print-architecture
apt-cache policy astrometry.net
sudo apt-get update
sudo apt-get install --no-install-recommends astrometry.net
/usr/bin/solve-field --help
```

Indexes require a separate, reviewed storage plan. Determine the angular field
sizes of the supported observations from pixel scale and dimensions:
`field arcminutes = pixels × arcsec/pixel ÷ 60`. The upstream guide recommends
index quads spanning roughly 10–100% of the image's angular size. Include the
smallest and largest supported fields, with margin for uncertain metadata.
Do not use a single convenient test sky tile as the production index set.

The upstream [index catalog](https://data.astrometry.net/) recommends the
[5200 LIGHT series](https://portal.nersc.gov/project/cosmo/temp/dstn/index-5200/LITE/)
(Gaia DR2 plus Tycho-2) for narrower fields, combined with the
[4100 series](https://data.astrometry.net/4100/) for wider scales. The supplied
installer supports 5200–5206, with **all 48 sky tiles at every scale**, and
4107–4119, with one all-sky file each. In particular, 5205 and 5206 also require
48 files; the tile counts differ from the older 4200 series.

For approximately 0.93–0.94 × 0.72-degree telescope frames, an explicitly sized
initial set is **5203–5206 plus 4107–4112**. It contains 198 files covering the
whole sky, with quad sizes approximately 5.6–170 arcminutes. The following sizes
were checked against official directory metadata and HTTP Content-Length headers
on 2026-10-15; recheck before downloading:

| Scales | Files | Bytes | GiB |
| --- | ---: | ---: | ---: |
| 5203 LIGHT | 48 | 2,449,330,560 | 2.281 |
| 5204 LIGHT | 48 | 1,219,829,760 | 1.136 |
| 5205 LIGHT | 48 | 614,891,520 | 0.573 |
| 5206 LIGHT | 48 | 307,722,240 | 0.287 |
| 4107–4112 | 6 | 349,692,480 | 0.326 |
| Total | 198 | 4,941,466,560 | 4.602 |

These are all-sky files at selected angular scales, not a universal telescope
coverage claim. Smaller fields may need 5200–5202; installing all 5200–5206 plus
4107–4112 would instead require about 33.985 GiB. Very small fields need finer
indexes. Keep the online fallback for fields outside the reviewed local scale
coverage and for difficult images. Consult the
[official selection guide](https://astrometry.net/doc/readme.html#getting-index-files)
and directory file sizes before choosing a different set.

Legacy [4200-series indexes](https://data.astrometry.net/4200/) remain supported:
4200–4204 need all 48 sky tiles each, 4205–4207 need all 12, and 4208–4219 need
one all-sky file each. These 2MASS-based indexes remain an option for existing
installations; upstream recommends 5200 LIGHT/4100 for most new installations.

Download every file for the chosen scales from the official HTTPS directory into
a dedicated staging directory outside application releases and runtime data.
Require every expected filename, verify each downloaded length against reviewed
official metadata, and retain a SHA256 manifest of the downloaded files. The 4100
directory publishes `md5sums.txt`; verify those checksums as an additional transfer
corruption check. The 5200 LIGHT directory does not publish a checksum manifest
at the time of review: its HTTPS origin and reviewed metadata establish download
provenance, while locally recorded SHA256 detects subsequent changes. Neither the
local SHA256 manifest nor upstream MD5 is a signed release. For example, from the
staging directory, with the official 4100 `md5sums.txt` present:

```sh
md5sum --check --ignore-missing md5sums.txt
sha256sum index-*.fits > SHA256SUMS
```

Use `scripts/install-local-astrometry.py` from the committed release. First validate
the reviewed manifest and full-sky completeness without privileges. Replace the
example paths and scale list with the reviewed set:

```sh
python3 scripts/install-local-astrometry.py \
  --source /path/to/reviewed-indexes \
  --sha256 /path/to/reviewed-indexes/SHA256SUMS \
  --scales 5203 5204 5205 5206 4107 4108 4109 4110 4111 4112
```

After reviewing the validation and disk space, the same command with `sudo` and
`--install` copies the set to `/opt/astrometry/data`. It requires ARM64 Linux,
refuses an existing destination, checks hashes again after copying, sets read-only
worker permissions, and retains `INSTALLATION.json` with scale IDs and SHA256
hashes. It requires the index size plus 1 GiB free on the destination filesystem;
the staging downloads occupy additional space. It never installs packages,
restarts services, changes the deployment receiver, or removes runtime data.
For the 198-file example, budget 4.602 GiB for the installed set and 4.602 GiB
for retained staging downloads. If both occupy the same filesystem, at least
10.205 GiB must be free before starting the download to retain the installer's
1 GiB headroom during copying; allow further space for ongoing observations and
normal deployment artifacts. Preserve an already installed, verified full ASTAP
catalog rather than reinstalling it as part of this change.
For upgrades, install into a new directory and review it before changing the worker
environment; do not overwrite indexes used by active solves.

Update the private worker environment through the normal operator process and
restart only when active work has finished. Application code still deploys only
from committed `main` through the native release command, as described in
[automatic-deployment.md](automatic-deployment.md). Solver binaries and catalogs
stay outside releases and are not downloaded again during application deployment.

### Speed, reliability and accuracy validation

The checked-in [public-frame benchmark](plate-solving-benchmark.md) records local
measurements, source provenance, unchanged accuracy thresholds and the remaining
validation limits. Re-run `scripts/benchmark-plate-solving.py` against the actual
server and supported observation corpus before making production latency claims.

Packaging checks and mocked tests cannot establish sky coverage or on-sky accuracy.
Before switching off the public fallback, benchmark representative actual uploaded
frames with both installed local solvers and a trusted existing solution. Include
different telescopes/scales, raw and calibrated previews, sparse/crowded fields,
rotations, low SNR and missing or incorrect hints. Keep difficult frames and failed
attempts in the denominator. Compare end-to-end time to saved WCS (including public
queue time), median/p95 latency, solve success rate and false solutions. Report cold
and warm local runs separately because filesystem caches affect index loading.

Compare WCS transforms across the center, edges and a grid of stars using common
pixel coordinates; inspect matched-star residuals against an independent catalog
or trusted WCS. A numerical WCS round trip alone does not establish accuracy.
Record solver versions, index provenance/scales, machine architecture, image
dimensions and hint conditions with results. Retain the existing public fallback
for unsupported fields until a representative corpus demonstrates no regression.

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
proper motion, color/brightness ranking and real-image measurements. It uses our
Astropy WCS and zero-based FITS coordinates. Quality flags lower a candidate's
rank without excluding it. Up to ten distinct in-frame positions are suggested,
including weak or unmeasured catalog stars when stronger options do not fill all
ten slots. Missing measurements are null, with the reason shown beside the star.
Image detections supplement catalogs; isolated hot pixels and noise are not
invented as star positions. The target itself and duplicate positions are excluded.
Across-frame quality checks are advisory; confirmed start-frame geometry guards
remain because EXOTIC cannot initialize outside that frame.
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
