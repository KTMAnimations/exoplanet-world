# Private TESS discovery workspace

`/discover` is a separate screening workflow. It does not alter EXOTIC reductions or submit TESS photometry to AAVSO. The page shell is public, while catalog queries, searches, status, candidate notes, pixel reviews and exports require both a current AAVSO-linked site session and a Discover unlock cookie.

LCO archive browsing, imports and flags use the same password and unlock cookie. Unlocking either section unlocks both; locking either section locks both. MicroObservatory access and previously imported observations keep their existing account access.

## Access configuration

Run `node scripts/discovery-password.mjs` with the desired password on stdin. Save the emitted salted scrypt hash as `EXORELAY_DISCOVERY_PASSWORD_HASH` in the private web environment (`/etc/exoplanet-world/web.env` on production) and the private application environment used by releases. Do not commit passwords or hashes. A blank value disables unlocking. `EXORELAY_SESSION_SECRET` must contain at least 32 characters.

The HttpOnly, SameSite=Strict unlock cookie expires in 12 hours and is signed against the account, current login session, password hash and server secret. Changing the hash invalidates existing unlocks. Eight attempts per account per 15 minutes are persisted under `EXORELAY_DATA_ROOT/discovery-access`; modifications require the configured same origin. All worker discovery routes additionally require the existing worker bearer token, and each job is addressed under its authenticated owner's UUID. The browser cannot supply the owner to the web proxy.

## Data and screening

- The catalog queries actual public MAST light-curve records, with TIC stellar properties, TOI/CTOI status, sector and pipeline filters, exact TIC lookup and pagination. The optional magnitude limit filters the current page. This is not a local copy of the entire TIC.
- SPOC, TESS-SPOC and QLP FITS products are supported, including PDCSAP_FLUX, KSPSAP_FLUX and DET_FLUX schemas. Automatic mode chooses one pipeline per sector, preferring SPOC, then TESS-SPOC, then QLP, with latest published versions preferred within a pipeline. It never combines overlapping pipelines as independent photons. Missing requested sectors fail explicitly.
- FITS TIC identity, sector, TDB time system and BJD reference are verified. Only finite, positive corrected flux and QUALITY == 0 cadences survive. Missing uncertainties use a measured cadence-to-cadence noise estimate. Raw and corrected fluxes are normalized separately per sector.
- Each sector is split at half-day gaps. Hourly medians and a configurable 1.5–5-day median trend remove slow variation. High positive excursions are excluded from search; negative dips are retained. This detrending can distort long or unusual transits; inspect raw curves and rerun with another window.
- Astropy BoxLeastSquares screens 0.3–30-day periods within the user-selected interval, capped at half the observed baseline. It uses weighted five-minute bins, a baseline-dependent frequency grid, 1–6-hour trial durations adjusted for cadence, then refines the strongest period. Up to three passes mask earlier signals. Identified events are masked when estimating the baseline for depth measurement. Ranking follows search order, not a calibrated probability of planethood.
- Review includes folded flux with uncertainty bars, individual event depths, sector depths, odd/even differences, a secondary-eclipse check, TOI/CTOI/confirmed-planet matches and available MAST-indexed SPOC/TESS-SPOC DV XML reports for the selected sectors. Period matching includes half/double-period aliases within 1%. This is not an exhaustive novelty check: inspect TCE archives, nearby stars, literature and independent sectors.
- SNR is fitted depth divided by its formal uncertainty under independent-noise assumptions. It is neither a false-alarm probability nor validation. Red noise, instrumental artifacts, dilution and unresolved binaries remain possible. This implementation does not claim LEO-Vetter, TRICERATOPS, a measured FPP, injection/recovery completeness or planet confirmation.
- On demand, TESScut provides one 9×9-pixel sector cutout. The diagnostic compares in-transit with nearby out-of-transit means, displays the difference and estimates a centroid from positive pixels above 3 sigma. Insufficient coverage or a weak difference image is explicitly reported; no formal centroid uncertainty or blend exclusion is claimed.

A shortlist and notes are private to the account. Evidence ZIPs include all retained light-curve cadences, search settings, algorithm version, source MAST URIs, FITS SHA-256 hashes, catalog timestamps, metrics, notes and pixel diagnostics. Charts are display-sampled; CSV exports preserve native retained cadence timing. Deleting a search requires confirmation in the UI and removes only that search's saved evidence.

## Resource and deployment behavior

One discovery subprocess runs globally, with BLAS/OpenMP limited to one thread and reduced scheduling priority. The parent pauses/resumes its process group whenever reductions, imports, frame preparation or reference-aid tasks are active. There is a 20-minute active wall-clock budget, a 15-minute CPU limit and 3 GiB address-space ceiling on Linux. A search accepts up to three targets, four sectors, 120 days of baseline, 150,000 cadences and 220,000 trial periods. The service rejects larger requests with a concrete way to narrow them.

Each account can have one active search, 12 new searches per hour and 200 saved searches. The global queue holds at most 12 jobs; saved discovery storage is limited to about 2 GiB at admission, and downloads/cache are separately bounded. A disposable 768 MiB discovery cache is shared across accounts, while results remain separate. New work preserves at least 1 GiB free storage; only discovery cache files are evicted. Existing observation files and reduction databases are untouched by Discover.

Jobs live under `EXORELAY_WORK_ROOT/discovery/jobs/<owner>/<job>/`. Queued/running work resumes after deployment; already completed targets are skipped. Shutdown terminates the child process and requeues work, so native release replacement needs no privileged receiver changes. A cancelled search retains any completed targets. No PostgreSQL migration or change to the existing reduction job table is required.

## Verification

`npm test` includes password hashing/signing/rotation/session isolation and input validation tests. `services/worker/tests/test_discovery.py` verifies worker auth, cross-account access rejection, idempotent creation, queue limits, cancellation, restart behavior, FITS identity/time/quality handling, pipeline deduplication, injected-signal recovery and false-positive flags. Live integration has exercised QLP sector 98, SPOC sector 32 and TESS-SPOC sector 6 on TIC 4206066, and a TESScut cutout; it is an integration check, not independent confirmation of that target's reported candidate signals.

Primary references: [MAST TESS](https://archive.stsci.edu/missions-and-data/tess), [QLP TIC search](https://archive.stsci.edu/hlsp/qlp/searchbytic), [TESS-SPOC](https://archive.stsci.edu/hlsp/tess-spoc), [Astropy BLS](https://docs.astropy.org/en/stable/timeseries/bls.html), [TESScut](https://mast.stsci.edu/tesscut/), [ExoFOP](https://exofop.ipac.caltech.edu/tess/), [TESS TCE products](https://archive.stsci.edu/tess/bulk_downloads/bulk_downloads_tce.html).
