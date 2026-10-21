# LCO import, display, reduction and package audit

Audited 2026-10-21 UTC from committed main `9206130`, including the earlier
QHY camera-family correction. This audit follows public archive metadata through
FITS import, review, EXOTIC input preparation, result exports, local/browser
transfer and AAVSO equipment preparation. Production inspection was read-only;
regressions and package rebuilds use private temporary fixtures. No observation
is submitted to AAVSO by the audit.

## Findings addressed

| Finding | Change | Evidence |
| --- | --- | --- |
| Sinistro still used a fixed camera list. The current `fa11` camera was missing, as `sq45` had been for QHY. | Use LCO's documented `faXX` identity on a `1m0` telescope, retaining geometry, scale, binning and numerical checks. | Real `fa11` FITS header; public status and archive convention; detector-profile regressions. |
| Equipment support was checked only during submission, after a potentially long reduction. | A shared equipment resolver supplies an equipment-support check during frame inspection and when reopening old reviews. Unsupported hardware is identified before EXOTIC starts. | Supported, unknown, malformed and missing-metadata cases; saved settings and files remain unchanged. |
| Hardware checks could drift between review, export and submission. | The worker and submission service package identical equipment/filter definitions; the inventory audit fails if they differ. | Byte comparisons and public FITS cases. |
| A missing BANZAI BPM extension could be interpreted as an image with no bad pixels. | Require SCI and an integer BPM of matching shape. Reject an ERR extension with mismatched geometry. Check this before import publication and again when reading pixels. | Missing/invalid masks and misaligned uncertainty maps fail both entry points. Valid pixels remain unchanged. |
| The uploaded-view reader could expose unmasked BANZAI pixels during early star selection. | Both display modes honor the existing BPM for already-calibrated BANZAI data. Header inspection checks the same structure before review. Ordinary non-LCO uploads retain their calibration choices. | Uploaded/calibrated LCO read parity and original-file hash checks. |
| Background screening labelled every value ADU. Processed LCO files in the sample omit BUNIT. A separate background-reading entry point could bypass BPM masking. | Read the common masked science array. Use recorded BUNIT or the neutral label “image units”; compare backgrounds only within the same unit group. | Masked-reader parity, explicit-unit/missing-unit checks and sequence tests. |
| The download package contained just a report and two PNGs. Its manual-submission fallback lacked site, camera and provenance details. | Add portable observing setup, equipment specifications, source provenance, selection/timing details and README. Include the retained native fit JSON, curve CSV/PDF and triangle PNG. | Complete ZIP inventory and per-file SHA-256/byte checks; private-path/token exclusion tests. |
| Completed packages would otherwise retain the old three-file format. | Refresh the derived package on download, using retained metadata and outputs. Require a completed, inactive run. | Package regeneration without original FITS, unchanged report bytes, and rejection of running jobs. |
| Portable local/browser result bundles did not explicitly carry LCO provenance. Their worker identity omitted JSON profile changes. | Transfer sanitized provenance without originals; include instrument and passband catalogs in the worker digest. | Portable result round trip and profile-only digest change tests. |
| PDF artifacts were served as text. A file replacement between stat and stream-open could mix generations. | Serve PDF content correctly and obtain size/stream from the same opened file. | Download test replaces the pathname after open; the response still contains one complete generation. Ownership is checked before package refresh. |
| Marker labels near image edges could wrap or be clipped on a narrow display. | Keep labels on one line and place right/top-edge labels inward. Marker coordinates remain unchanged. | Real CPT pixels in the production viewer at desktop/mobile sizes; pixel picking recovers the exact original coordinate. |
| The browser test command depended on an undeclared native import path. | Set its worker source path explicitly. | Standalone Chromium/WASM regression command below. |

## Real data inspected

The metadata-only snapshot, exact original SHA-256 hashes and independent physical
detector expectations are in
`services/worker/tests/fixtures/lco-equipment-inventory.json`. No FITS images,
account credentials or private runtime paths are checked in.

| Camera | Original file | SCI shape | Masked pixels | Role |
| --- | --- | --- | --- | --- |
| CPT QHY `sq45` | `cpt0m410-sq45-20260824-0134-e91.fits.fz` | 2400 × 2400 | 165 | Current cropped transit data and equipment profile. |
| Historical OGG QHY `sq30` | `ogg0m404-sq30-20221214-0191-e91.fits.fz` | 2377 × 1600 | 6,558 | Historical crop, aspect ratio, mask and timing behavior. |
| ELP Sinistro `fa11` | `elp1m006-fa11-20260901-0052-e91.fits.fz` | 4096 × 4096 | 205,639 | Full detector format and omitted camera identity. This is an autofocus image, not a transit-quality test. |
| OGG MuSCAT `ep02` | `ogg2m001-ep02-20261020-1274-e91.fits.fz` | 2048 × 2048 | 52 | Current multichannel instrument format. Its target is not a transit-quality test. |

All four originals have SCI, BPM, ERR and CAT extensions. Every unmasked science
value compares exactly with the value read from the original SCI array after
float64 conversion. Nonzero BPM locations become NaN in derived arrays. The
original file hashes do not change. Physical detector geometry remains separate
from crop dimensions: QHY equipment describes a 9576 × 6388 sensor with 3.76 μm
pixels and 350 mm aperture, rather than the 2400 × 2400 crop or nominal `0m4` ID.

The public inventory check classifies 47 camera identities from the status page
and documented MuSCAT channels, plus all three currently advertised public LCO
imaging types for the 0.4/1/2 m network. This includes explicit review states for
legacy cameras, guiders, spectrographs and Sophia commissioning; it does not claim
47 automatic hardware profiles. New unreviewed camera identities or public
imaging types fail the live audit. The offline snapshot check runs before native
release builds without requiring an external service or scientific dependencies.

## Data path checked

- Archive listings require public level-91 EXPOSE products and exact normalized
  host identity. Grouping retains request, site, telescope, camera, filter,
  observing night and nominal exposure. Scoped completeness checks prevent a
  partial page from becoming an importable full sequence.
- Metadata-page counts remain distinct from complete sequence counts. DAY_OBS
  represents the archive observing night; review and report dates use exposure
  timestamps. “Observed night” does not claim a recent sampled entry is the latest
  observation anywhere in the archive.
- Imports validate the selected frame set, public URL policy, original FITS
  identity and calibration provenance. Downloads retry transient transport
  failures, retain received files during retries and publish only a complete
  verified directory. Disk/RAM admission and cancellation checks remain active.
- Originals retain SCI/BPM/ERR/CAT and checksummed frame IDs. Review and EXOTIC use
  the same BPM-masked science values. BANZAI bias/dark/flat calibration is not
  repeated. Compact previews are display-only block means; selecting scientific
  pixels uses full precision and original dimensions.
- Star coordinates, retained/excluded frames, reference registration, binning,
  filter and reviewed site are preserved through EXOTIC staging. Lazy LCO input
  placeholders are resolved only by the dedicated child adapter; a missing or
  altered original fails rather than silently becoming a different image.
- Report and plot validation precede completion. Packages select the target's
  canonical files and exclude comparison diagnostics and prior attempts. Package
  publication is atomic. Browser/local bundles validate observer, planet,
  revision, worker identity, file hashes and supported file types before promotion.
- AAVSO setup uses reviewed site coordinates and original hardware identity.
  Existing matching site/equipment records are reused. Portal limits and integer
  altitude are respected. Fitted narrowbands are checked before upload.
  Duplicate/receipt checks retain exact-report matching; an ambiguous upload is
  reconciled before retrying. Audit tests intercept every AAVSO request.

## Download contents

The original AAVSO report, light-curve PNG and retained field PNG stay unchanged.
For LCO runs the package additionally contains:

- `README.txt`: upload instructions, file roles and scientific limitations.
- `observing-setup.json`: original instrument header subset and reviewed setup.
- `equipment.json`: derived site/detector specifications and source references,
  or an explicit manual-review reason and original setup for unsupported hardware.
- `lco-provenance.json`, when retained: public archive IDs, original filenames,
  timestamps, checksums and byte counts. Expiring signed URLs are omitted.
- `selection.json`, when retained: selected/excluded frames, zero-based reference
  coordinates and per-frame timing-source/midpoint records.
- Retained native `FinalParams_*.json`, `FinalLightCurve_*.csv`, final light-curve
  PDF and `Triangle_*.png`. These are supporting outputs, not extra AAVSO reports.
- `manifest.json`: package format version, all member sizes/hashes and missing
  optional or legacy metadata. Its own hash is not recursively included.

Raw FITS, initialization files, logs, account settings and machine-specific
calibration paths are not included in this download. Submitted-input cleanup
continues to retain scientific results and source provenance. Rebuilding a ZIP
does not remeasure images, refit a transit or submit anything externally.

## Limits that remain explicit

- A supported image format does not establish useful transit coverage, correct
  star selection or a successful posterior fit. The real detector-format checks
  above do not independently recertify every previously reduced observation.
- Original images remain limited to 4096² pixels. Uncropped QHY images can exceed
  this limit; admitting a larger detector would require separate resource testing.
- After confirmed submission, the requested raw-FITS cleanup policy still relies
  on LCO retaining the public originals. Archive IDs and hashes identify the exact
  sources; they do not guarantee the provider will keep those files indefinitely.
- EXOTIC's native photometry/noise model remains in use. BANZAI ERR maps are
  retained, but are not used as replacement per-pixel fitting weights. Correlated
  noise and calibration uncertainty are not newly modelled by this audit.
- Timestamp normalization uses recorded exposure conventions and exposure
  midpoints before EXOTIC's BJD_TDB conversion. It applies no target-row
  rolling-shutter correction. LCO documents unreliable historical QHY
  UTSTART/UTSTOP and ambiguous early sub-0.1-second exposures; those unsafe short
  requests remain rejected. Precision timing work requires further review.
- Hardware without a documented profile remains available for reduction and
  package download, with its automatic-equipment limitation shown before EXOTIC.
  New Sophia replacements must receive a documented detector profile before
  automatic equipment registration; no Sinistro specifications are assigned to them.
- External archive/AAVSO outages and renewed interactive account verification can
  still prevent an operation. Read failures and ambiguous uploads retain recovery
  states rather than being reported as successful absence or completion.

## Reproduce

Recorded verification: 162 targeted worker tests; 157 web/submission route and
viewer tests; 13 LCO setup tests, eight intercepted-browser portal tests and
54 receipt/selection/submission/setup tests; the native helper distribution
check; standalone Chromium/WASM science, review, recovery and handoff checks;
manual-release checks and web lint. Real completed `sq45`, `ep02` and `sq31`
outputs each rebuilt a 13-member package of roughly 0.5 MB, with all seven copied
scientific output files byte-identical and every manifest hash verified. The
three reports also passed the current fitted-passband submission checks.

```sh
lco_audit_root="$(mktemp -d)"
export EXORELAY_WORK_ROOT="$lco_audit_root/work"
export EXORELAY_DATA_ROOT="$lco_audit_root/data"
export EXORELAY_WORKER_TOKEN="audit-only"
python3 scripts/audit-lco-instruments.py --offline
python3 scripts/audit-lco-instruments.py
python3 scripts/audit-lco-filters.py
PYTHONPATH=services/worker:services/worker/tests:services python3 -m unittest \
  test_lco_audit test_lco test_lco_inputs test_lco_filters test_lco_resources \
  test_lco_recent test_observing_setup test_runner test_local_results \
  test_sequence_screening test_frame_preparation test_frame_checks \
  test_image_preview_cache test_exposure_timing test_filter_refit \
  test_report_refit test_exotic_fit_boundaries
PYTHONPATH=services/submission python3 -m unittest discover -s services/submission/tests -p test_lco_setup.py
PYTHONPATH=services/submission python3 -m unittest discover -s services/submission/tests -p test_setup_portal.py
npm run build:local
python3 scripts/test-local-package.py
npm run build:browser
python3 scripts/test-browser-runtime.py
python3 scripts/test-manual-release.py
npm test
npm run lint
```

Use disposable `EXORELAY_WORK_ROOT` and `EXORELAY_DATA_ROOT` directories and a
test-only worker token for tests that import the worker API. The audit browser
uses public pixels in the production viewer component and a separate synthetic
WASM workflow; it does not sign in to or modify a real AAVSO account.

## Primary references

- [LCO archive format, identifiers and public access](https://lco.global/documentation/archive-documentation/)
- [BANZAI products and calibration](https://lco.global/documentation/data/BANZAIpipeline/)
- [BANZAI pixel uncertainties](https://lco.global/documentation/data/pixel-uncertainties/)
- [Sinistro specifications and planned replacements](https://lco.global/observatory/instruments/sinistro/)
- [QHY600 / DeltaRho 350 specifications](https://lco.global/observatory/instruments/qhy600-delta-rho-350/)
- [QHY timing/exposure issue log](https://lco.global/observatory/instruments/qhy600-delta-rho-350/lco-qhy600-log-of-past-issues/)
- [MuSCAT specifications](https://lco.global/observatory/instruments/muscat/)
- [Current observatory status](https://lco.global/observatory/status/)
- [Public instrument/filter inventory](https://observe.lco.global/api/instruments/)

The prior [pipeline audit](lco-pipeline-audit.md) and
[filter audit](lco-filter-audit.md) retain the numerical photometry/filter checks
that this audit builds on.
