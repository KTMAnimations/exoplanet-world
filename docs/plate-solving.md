# Plate solving

Solving runs on the server. Each reviewed frame keeps its own solution, and a reload reconnects to the saved run. Uploaded FITS files are never modified. A solver gets disposable, header-stripped pixels that are removed afterward.

Opening Select stars starts Automatic solving once per frame, planet and preview per visit, unless a saved success or running solve exists. Failed or stopped runs need an explicit retry. Plate solve again always starts a fresh run.

## Solvers

- Automatic: ASTAP, then local Astrometry.net, then online Astrometry.net if an account or server key exists. Uninstalled solvers are skipped.
- With local Astrometry.net installed, images shorter than 960 px skip ASTAP (`MIN_AUTO_HEIGHT` in `services/worker/app/astap.py`), because the adapter would reject that result anyway.
- ASTAP: server CLI plus a tiled star database.
- Astrometry.net (local): `solve-field` with local indexes. No key, no queue.
- Astrometry.net (online): the signed-in account's key from Setup, else `ASTROMETRY_API_KEY`. Uploads carry pixels only, not FITS headers.

An explicit solver choice never falls back to another. One total deadline covers all attempts; each HTTP stage uses the remaining budget. Online logs and diagnostics run on their own executor, so a slow one cannot hold a solver or catalog worker. WCS is saved as soon as a solve succeeds.

Hints (pointing, pixel scale, planet coordinates when FITS pointing is missing) only narrow the search. Small-image warnings, malformed WCS and size mismatches count as failures.

For a NOIRLab reference sent from the browser, Automatic skips the all-sky scan when the image has a valid scale, its original pointing agrees with the saved host position within 0.1°, and the search radius is 1–3°. Local Astrometry.net tries the supplied scale and then searches the same region without a scale constraint. Selecting Astrometry.net (local) explicitly keeps the all-sky fallback.

For SOAR SOI images with 567 columns per amplifier, Auto mode starts with a central retained frame. If the telescope points between detectors, the solver can use a unique Gaia match to the host after correcting for proper motion. It checks both detectors and measures the star before using that position. For faint Tek2K dual-amplifier fields it can locate candidates on a smoothed image and measure their centroids on the original pixels.

## Catalog guides and target

A solution is saved before catalog lookup. Status requests read saved progress and queue catalog work in the background. Catalog failures retry up to three times. Retry catalog lookup reuses the saved WCS. The browser retries status up to six times, then offers Retry status.

The target overlay is published before the comparison lookup, using verified target coordinates only. FITS pointing and the field centre are never used as the planet's identity. When AAVSO cannot resolve the host, NASA coordinates are used (see [planet-name-compatibility.md](planet-name-compatibility.md)).

Finder chart errors name the failing service (AAVSO or NASA). When AAVSO fails and NASA coordinates exist, the site offers an Aladin link to the CDS DSS2 view with the same 56.44 arcminute field. Unresolved or ambiguous targets get no link.

## Configuration

Server-only, in the worker environment file under `/etc/exoplanet-world`. Never use a `NEXT_PUBLIC_` prefix.

    ASTROMETRY_API_KEY=
    EXOPLANET_WORLD_ASTAP_EXE=/opt/astap/astap_cli
    EXOPLANET_WORLD_ASTAP_CATALOG=/opt/astap
    EXOPLANET_WORLD_SOLVE_FIELD_EXE=/usr/bin/solve-field
    EXOPLANET_WORLD_ASTROMETRY_INDEX=/opt/astrometry/data

Separate index folders with `:` to add a set without touching the first install, for example `/opt/astrometry/data:/opt/astrometry/data-5202`. Production uses that pair.

A local solver is available when its executable and a nonempty catalog or index directory exist. That does not mean every field is covered. Keep the online fallback.

## Installing ASTAP

    sudo python3 scripts/install-astap.py

Run from a committed release. It downloads about 900 MB (D50), needs 4 GiB free for staging, installs under `/opt/astap` and refuses to overwrite. The worker needs read and execute access only. Downloads: [ASTAP](https://www.hnsky.org/astap.htm).

## Installing Astrometry.net

Install the solver from the host's own repositories, once, outside deployments:

    apt-cache policy astrometry.net
    sudo apt-get install --no-install-recommends astrometry.net
    /usr/bin/solve-field --help

Indexes need a size plan. Field size in arcminutes is `pixels * arcsec/pixel / 60`. Pick scales whose quads span roughly 10 to 100% of the field, with margin for bad metadata. The installer supports:

- 5200 to 5206 ([LITE](https://portal.nersc.gov/project/cosmo/temp/dstn/index-5200/LITE/)): 48 sky tiles per scale.
- 4107 to 4119 ([4100 series](https://data.astrometry.net/4100/)): one all-sky file each.
- 4200 to 4204 (48 tiles), 4205 to 4207 (12), 4208 to 4219 (one): older [4200 series](https://data.astrometry.net/4200/), still accepted.

For roughly 0.93 x 0.72 degree frames, use 5203 to 5206 plus 4107 to 4112: 198 files, 4.6 GiB. CTIO 0.9 m frames in 1024-pixel mode cover 6.8 arcminutes and also need 5202 (48 files, 4.5 GiB). ASTAP's D50 catalog does not solve fields that small. All of 5200 to 5206 plus 4107 to 4112 is about 34 GiB. Check sizes against the directory listing before downloading.

Download into a staging directory outside releases and runtime data. Check every expected file and its length. The 4100 directory publishes `md5sums.txt`; the 5200 directory has no checksums, so record your own:

    md5sum --check --ignore-missing md5sums.txt
    sha256sum index-*.fits > SHA256SUMS

Validate without privileges, then install with `sudo` and `--install`:

    python3 scripts/install-local-astrometry.py \
      --source /path/to/indexes \
      --sha256 /path/to/indexes/SHA256SUMS \
      --scales 5203 5204 5205 5206 4107 4108 4109 4110 4111 4112

It needs ARM64 Linux and the index size plus 1 GiB free. It refuses an existing destination, rechecks hashes after copying, sets read-only permissions and writes `INSTALLATION.json`. It installs no packages and restarts nothing. For upgrades, install to a new directory and switch the environment variable once idle. Release steps are in [automatic-deployment.md](automatic-deployment.md).

## Benchmarking

    python scripts/benchmark-plate-solving.py frame1.fits frame2.fits --repeats 3 --output out.json

`--manifest` supplies trusted WCS files. The script uploads nothing. It exits nonzero on failed gates or missing evidence; `--allow-no-reference` gates on success and agreement only.

Public-frame run on Apple Silicon (ASTAP 2026.09.01, Astrometry.net 0.97, 5204/5205 indexes): 15 of 15 solves in 1.7 to 4.6 s for local Astrometry.net. ASTAP was 3.4x faster on a 2119 px field. Linux ARM64 latency, all-sky coverage and difficult frames are unmeasured. Before dropping the online fallback, benchmark real uploads across telescopes, scales, sparse and crowded fields, low SNR and bad hints, and count failures.

## Comparison suggestions

Use solved target selects the position and requests suggestions with the chosen method (default AAVSO + Gaia). The request waits for a filter if none is set. Suggestions are advisory and the usual confirmation before EXOTIC still applies. At most ten comparison stars are kept.

Map colours: blue dashed circles are catalog guides, purple S1, S2, ... are ranked suggestions (S1 best), yellow C1, C2, ... are selected comparisons.

Ranking uses catalog queries, Gaia quality and variability flags, proper motion to the observation date, colour, brightness and measured image flux. Flags lower a rank and never exclude a star. Up to ten distinct in-frame positions are suggested, including weak ones. The target and duplicates are excluded. Missing values are null with a reason. SNR is aperture flux over local background noise. Catalog magnitudes keep their band; Gaia G is never relabelled as the filter.

Results are saved per frame, planet, target coordinates, filter, calibration, method and WCS digest. Deleting an upload removes them. Checks use the selected frame only, so inspect the full sequence before using the stars.

Attribution: [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
